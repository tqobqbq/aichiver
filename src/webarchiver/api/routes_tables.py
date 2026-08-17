from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.failures import raise_http_failure
from webarchiver.api.keyset import (
    CursorError,
    cursor_datetime,
    datetime_cursor_value,
    decode_cursor,
    encode_cursor,
)
from webarchiver.artifact_locator import artifact_id_wire, parse_artifact_id_wire
from webarchiver.capture_identity import capture_id_wire, parse_capture_id_wire
from webarchiver.db.enums import HumanSubjectKind
from webarchiver.db.models import Base
from webarchiver.replay.capture_lookup import ReplayGraphError, capture_selections
from webarchiver.time import unix_seconds


router = APIRouter(prefix="/api/tables", tags=["tables"])
_SENSITIVE_PARTS = ("password", "secret", "credential", "token", "cookie", "username_enc", "extra_fields")
_CAPTURE_TABLE_KINDS = {
    "get_captures": "get",
    "post_captures": "post",
}


def _models() -> dict[str, type]:
    return {
        mapper.local_table.name: mapper.class_
        for mapper in Base.registry.mappers
        if mapper.local_table.name in Base.metadata.tables
    }


@router.get("")
def list_tables(db: Session = Depends(db_session)) -> dict[str, object]:
    actual = set(sa.inspect(db.connection()).get_table_names())
    return {
        "items": [
            {"name": name, "label": name.replace("_", " ").title(), "exists": name in actual}
            for name in sorted(_models())
        ]
    }


@router.get("/stats")
def table_stats(db: Session = Depends(db_session)) -> dict[str, object]:
    inspector = sa.inspect(db.connection())
    actual_tables = set(inspector.get_table_names())
    items: list[dict[str, object]] = []
    for table in sorted(Base.metadata.tables.values(), key=lambda item: item.name):
        exists = table.name in actual_tables
        stats = _table_statistics(db, table.name) if exists else _empty_stats()
        items.append(
            {
                "name": table.name,
                "exists": exists,
                "column_count": len(table.columns),
                "index_count": len(table.indexes),
                **stats,
            }
        )
    extra = sorted(name for name in actual_tables - set(Base.metadata.tables) if name != "alembic_version")
    return {"items": items, "extra_tables": extra, "count_strategy": "planner-estimate-first"}


@router.get("/{table_name}/schema")
def table_schema(table_name: str, db: Session = Depends(db_session)) -> dict[str, object]:
    model = _model_or_404(table_name)
    actual = set(sa.inspect(db.connection()).get_table_names())
    if table_name not in actual:
        raise HTTPException(status_code=404, detail="table does not exist")
    columns = sa.inspect(model).columns
    return {
        "table": table_name,
        "columns": [
            {
                "name": column.key,
                "type": str(column.type),
                "nullable": column.nullable,
                "primary_key": column.primary_key,
                "masked": _is_sensitive(column.key),
                "sortable": not _is_binary_type(column.type),
                "filterable": not _is_binary_type(column.type) and not _is_sensitive(column.key),
            }
            for column in columns
        ],
    }


@router.get("/{table_name}")
def list_table_rows(
    table_name: str,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
    sort_by: str | None = None,
    sort_dir: str = "desc",
    filter_column: str | None = None,
    filter_op: str = "contains",
    filter_value: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    model = _model_or_404(table_name)
    mapper = sa.inspect(model)
    columns = {column.key: column for column in mapper.columns}
    primary_key = tuple(mapper.primary_key)
    if not primary_key or any(_is_binary_type(column.type) for column in primary_key):
        raise HTTPException(status_code=409, detail="table has no stable primary key")
    sort_by = sort_by or ("id" if "id" in columns else primary_key[0].key)
    if sort_by not in columns or _is_binary_type(columns[sort_by].type):
        raise HTTPException(status_code=400, detail="invalid sort column")
    if sort_dir not in {"asc", "desc"}:
        raise HTTPException(status_code=400, detail="sort_dir must be asc or desc")
    query = db.query(model)
    if filter_column is not None or filter_value is not None:
        if filter_column not in columns or filter_value is None or _is_sensitive(str(filter_column)):
            raise HTTPException(status_code=400, detail="invalid table filter")
        query = query.filter(
            _filter_expression(
                columns[str(filter_column)],
                filter_op,
                filter_value,
                table_name=table_name,
            )
        )

    sort_column = getattr(model, sort_by)
    tie_breakers = tuple(
        getattr(model, column.key)
        for column in primary_key
        if column.key != sort_by
    )
    cursor_filters = {
        "sort_by": sort_by,
        "sort_dir": sort_dir,
        "filter_column": filter_column,
        "filter_op": filter_op,
        "filter_value": filter_value,
    }
    try:
        cursor_payload = (
            decode_cursor(cursor, f"table:{table_name}", filters=cursor_filters)
            if cursor
            else None
        )
    except CursorError as exc:
        raise HTTPException(status_code=400, detail="invalid cursor") from exc
    if cursor_payload is not None:
        if set(cursor_payload) != {"value", "primary_key"}:
            raise HTTPException(status_code=400, detail="invalid cursor")
        primary_key_values = _cursor_primary_key_values(
            primary_key,
            cursor_payload.get("primary_key"),
        )
        if sort_by in primary_key_values:
            raw_sort_value = cursor_payload.get("value")
            if raw_sort_value is None or _coerce_cursor(
                columns[sort_by], raw_sort_value
            ) != primary_key_values[sort_by]:
                raise HTTPException(status_code=400, detail="invalid cursor")
        query = query.filter(
            _cursor_expression(
                sort_column,
                columns[sort_by],
                cursor_payload.get("value"),
                tie_breakers,
                tuple(
                    primary_key_values[column.key]
                    for column in primary_key
                    if column.key != sort_by
                ),
                descending=sort_dir == "desc",
            )
        )
    order = (
        sort_column.desc().nullslast()
        if sort_dir == "desc"
        else sort_column.asc().nullslast()
    )
    order_by = [order]
    order_by.extend(
        column.desc() if sort_dir == "desc" else column.asc()
        for column in tie_breakers
    )
    rows = query.order_by(*order_by).limit(limit + 1).all()
    rows = _verified_capture_table_rows(db, table_name=table_name, rows=rows)
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit and page:
        last = page[-1]
        next_cursor = encode_cursor(
            f"table:{table_name}",
            {
                "value": _cursor_value(getattr(last, sort_by)),
                "primary_key": [
                    {
                        "name": column.key,
                        "value": _cursor_value(getattr(last, column.key)),
                    }
                    for column in primary_key
                ],
            },
            filters=cursor_filters,
        )
    return {
        "table": table_name,
        "items": [_serialize_model(row, columns, table_name=table_name) for row in page],
        "columns": list(columns),
        "ordering": {"sort_by": sort_by, "sort_dir": sort_dir},
        "has_more": len(rows) > limit,
        "next_cursor": next_cursor,
    }


def _verified_capture_table_rows(
    db: Session,
    *,
    table_name: str,
    rows: list[Any],
) -> list[Any]:
    capture_kind = _CAPTURE_TABLE_KINDS.get(table_name)
    if capture_kind is None or not rows:
        return rows
    try:
        selections = capture_selections(
            db,
            capture_kind=capture_kind,
            capture_ids=[row.id for row in rows],
        )
        if len(selections) != len(rows) or any(
            selection.kind != capture_kind
            or int(selection.capture.id) != int(candidate.id)
            for candidate, selection in zip(rows, selections, strict=True)
        ):
            raise ReplayGraphError(
                "Capture table verifier returned an inconsistent page"
            )
    except (ReplayGraphError, TypeError, ValueError, OverflowError) as exc:
        raise_http_failure(
            503,
            error_kind="storage_error",
            reason="capture_graph_invalid",
            next_action="inspect_logs",
            exc=exc,
        )
    return [selection.capture for selection in selections]


def _table_statistics(db: Session, table_name: str) -> dict[str, object]:
    row = db.execute(
        sa.text(
            """
            SELECT GREATEST(c.reltuples::bigint, 0) AS row_count,
                   pg_relation_size(c.oid) AS table_bytes,
                   pg_indexes_size(c.oid) AS index_bytes,
                   pg_total_relation_size(c.oid) AS total_bytes,
                   EXTRACT(EPOCH FROM GREATEST(s.last_analyze, s.last_autoanalyze))::bigint AS analyzed_at
              FROM pg_class c
         LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
             WHERE c.oid = to_regclass(:name)
            """
        ),
        {"name": table_name},
    ).mappings().one_or_none()
    if row is None:
        return _empty_stats()
    return {
        "row_count": int(row["row_count"]),
        "estimated": True,
        "table_bytes": int(row["table_bytes"]),
        "index_bytes": int(row["index_bytes"]),
        "total_bytes": int(row["total_bytes"]),
        "analyzed_at": int(row["analyzed_at"]) if row["analyzed_at"] is not None else None,
    }


def _empty_stats() -> dict[str, object]:
    return {
        "row_count": None,
        "estimated": True,
        "table_bytes": None,
        "index_bytes": None,
        "total_bytes": None,
        "analyzed_at": None,
    }


def _filter_expression(
    column,
    operation: str,
    raw_value: str,
    *,
    table_name: str,
):
    if operation == "contains":
        if not isinstance(column.type, (sa.String, sa.Text)):
            raise HTTPException(status_code=400, detail="contains is only valid for text columns")
        return column.ilike(f"%{raw_value}%")
    if operation not in {"eq", "gte", "lte"}:
        raise HTTPException(status_code=400, detail="filter_op must be contains, eq, gte, or lte")
    if _is_capture_identity_column(table_name, column.key):
        try:
            value = parse_capture_id_wire(raw_value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise HTTPException(
                status_code=400,
                detail=f"invalid value for {column.key}",
            ) from exc
    elif _is_artifact_identity_column(table_name, column.key):
        try:
            value = parse_artifact_id_wire(raw_value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise HTTPException(
                status_code=400,
                detail=f"invalid value for {column.key}",
            ) from exc
    else:
        value = _coerce(column, raw_value)
    return {"eq": column == value, "gte": column >= value, "lte": column <= value}[operation]


def _cursor_expression(
    column,
    column_meta,
    raw_value,
    tie_breakers,
    tie_breaker_values,
    *,
    descending: bool,
):
    identifier_compare = _lexicographic_compare(
        tie_breakers,
        tie_breaker_values,
        descending=descending,
    )
    if raw_value is None:
        return sa.and_(column.is_(None), identifier_compare)
    value = _coerce_cursor(column_meta, raw_value)
    compare = column < value if descending else column > value
    tie = sa.and_(column == value, identifier_compare)
    return sa.or_(compare, tie, column.is_(None))


def _lexicographic_compare(columns, values, *, descending: bool):
    if len(columns) != len(values):
        raise HTTPException(status_code=400, detail="invalid cursor")
    if not columns:
        return sa.false()
    left = columns[0] if len(columns) == 1 else sa.tuple_(*columns)
    right = values[0] if len(values) == 1 else sa.tuple_(*values)
    return left < right if descending else left > right


def _cursor_primary_key_values(primary_key, raw: object) -> dict[str, object]:
    if not isinstance(raw, list) or len(raw) != len(primary_key):
        raise HTTPException(status_code=400, detail="invalid cursor")
    values: dict[str, object] = {}
    for column, item in zip(primary_key, raw, strict=True):
        if (
            not isinstance(item, dict)
            or set(item) != {"name", "value"}
            or item.get("name") != column.key
            or item.get("value") is None
        ):
            raise HTTPException(status_code=400, detail="invalid cursor")
        values[column.key] = _coerce_cursor(column, item["value"])
    return values


def _coerce_cursor(column, value: Any) -> Any:
    try:
        is_datetime = column.type.python_type is datetime
    except (AttributeError, NotImplementedError):
        is_datetime = False
    if not is_datetime:
        try:
            python_type = column.type.python_type
        except (AttributeError, NotImplementedError):
            python_type = None
        if (
            (python_type is str and not isinstance(value, str))
            or (python_type is int and (isinstance(value, bool) or not isinstance(value, int)))
            or (python_type is bool and not isinstance(value, bool))
            or (python_type is UUID and not isinstance(value, str))
        ):
            raise HTTPException(status_code=400, detail="invalid cursor")
        return _coerce(column, value)
    try:
        return cursor_datetime({"value": value}, "value")
    except CursorError as exc:
        raise HTTPException(status_code=400, detail="invalid cursor") from exc


def _coerce(column, value: Any) -> Any:
    if value is None:
        return None
    try:
        python_type = column.type.python_type
    except (AttributeError, NotImplementedError):
        return value
    try:
        if python_type is datetime:
            return datetime.fromtimestamp(int(value), tz=timezone.utc)
        if python_type is bool:
            if str(value).lower() not in {"true", "false", "1", "0"}:
                raise ValueError
            return str(value).lower() in {"true", "1"}
        if isinstance(python_type, type) and issubclass(python_type, Enum):
            return python_type(str(value))
        return python_type(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"invalid value for {column.key}") from exc


def _serialize_model(
    row: object,
    columns: dict[str, object],
    *,
    table_name: str,
) -> dict[str, object]:
    return {
        name: (
            "[REDACTED]"
            if _is_sensitive(name)
            else _table_json_value(
                table_name,
                name,
                getattr(row, name),
                row=row,
            )
        )
        for name in columns
    }


def _table_json_value(
    table_name: str,
    column_name: str,
    value: object,
    *,
    row: object,
) -> object:
    is_capture_identity = _is_capture_identity_column(
        table_name,
        column_name,
    ) and not (
        table_name == "human_labels"
        and column_name == "subject_id"
        and getattr(row, "subject_kind", None)
        not in {HumanSubjectKind.GET_CAPTURE, HumanSubjectKind.POST_CAPTURE}
    )
    if is_capture_identity and value is not None:
        return capture_id_wire(int(value))
    if _is_artifact_identity_column(table_name, column_name) and value is not None:
        return artifact_id_wire(int(value))
    return _json_value(value)


def _is_capture_identity_column(table_name: str, column_name: str) -> bool:
    return (
        table_name in {"get_captures", "post_captures"}
        and column_name == "id"
    ) or (
        table_name == "get_url_states"
        and column_name == "last_capture_id"
    ) or (
        table_name == "human_labels"
        and column_name == "subject_id"
    )


def _is_artifact_identity_column(table_name: str, column_name: str) -> bool:
    return (table_name == "artifacts" and column_name == "id") or (
        table_name == "get_captures" and column_name == "artifact_id"
    ) or (
        table_name == "post_captures"
        and column_name in {"request_artifact_id", "response_artifact_id"}
    )


def _json_value(value: object) -> object:
    if isinstance(value, datetime):
        return unix_seconds(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, bytes):
        return f"[BINARY {len(value)} bytes]"
    if isinstance(value, UUID):
        return str(value)
    return value


def _cursor_value(value: object) -> object:
    return datetime_cursor_value(value) if isinstance(value, datetime) else _json_value(value)


def _is_sensitive(name: str) -> bool:
    lowered = name.lower()
    return any(part in lowered for part in _SENSITIVE_PARTS)


def _is_binary_type(column_type: object) -> bool:
    return isinstance(column_type, (sa.LargeBinary, sa.BINARY, sa.VARBINARY))


def _model_or_404(table_name: str):
    model = _models().get(table_name)
    if model is None:
        raise HTTPException(status_code=404, detail="table is not available")
    return model
