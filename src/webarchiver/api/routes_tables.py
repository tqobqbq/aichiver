from __future__ import annotations

import base64
from datetime import datetime, timezone
from enum import Enum
import json
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.keyset import CursorError, cursor_datetime, datetime_cursor_value
from webarchiver.db.models import Base
from webarchiver.time import unix_seconds


router = APIRouter(prefix="/api/tables", tags=["tables"])
_EXACT_COUNT_DIALECTS = {"sqlite"}
_SENSITIVE_PARTS = ("password", "secret", "credential", "token", "cookie", "username_enc", "extra_fields")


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
    sort_by: str = "id",
    sort_dir: str = "desc",
    filter_column: str | None = None,
    filter_op: str = "contains",
    filter_value: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    model = _model_or_404(table_name)
    columns = {column.key: column for column in sa.inspect(model).columns}
    if sort_by not in columns or _is_binary_type(columns[sort_by].type):
        raise HTTPException(status_code=400, detail="invalid sort column")
    if sort_dir not in {"asc", "desc"}:
        raise HTTPException(status_code=400, detail="sort_dir must be asc or desc")
    query = db.query(model)
    if filter_column is not None or filter_value is not None:
        if filter_column not in columns or filter_value is None or _is_sensitive(str(filter_column)):
            raise HTTPException(status_code=400, detail="invalid table filter")
        query = query.filter(_filter_expression(columns[str(filter_column)], filter_op, filter_value))

    sort_column = getattr(model, sort_by)
    id_column = getattr(model, "id", None)
    cursor_payload = _decode_cursor(cursor) if cursor else None
    if cursor_payload is not None:
        if cursor_payload.get("sort_by") != sort_by or cursor_payload.get("sort_dir") != sort_dir:
            raise HTTPException(status_code=400, detail="cursor does not match the requested ordering")
        query = query.filter(
            _cursor_expression(
                sort_column,
                id_column,
                columns[sort_by],
                cursor_payload.get("value"),
                cursor_payload.get("id"),
                descending=sort_dir == "desc",
            )
        )
    order = sort_column.desc().nullslast() if sort_dir == "desc" else sort_column.asc().nullslast()
    order_by = [order]
    if id_column is not None and sort_by != "id":
        order_by.append(id_column.desc() if sort_dir == "desc" else id_column.asc())
    rows = query.order_by(*order_by).limit(limit + 1).all()
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit and page:
        last = page[-1]
        next_cursor = _encode_cursor(
            {
                "sort_by": sort_by,
                "sort_dir": sort_dir,
                "value": _cursor_value(getattr(last, sort_by)),
                "id": getattr(last, "id", None),
            }
        )
    return {
        "table": table_name,
        "items": [_serialize_model(row, columns) for row in page],
        "columns": list(columns),
        "ordering": {"sort_by": sort_by, "sort_dir": sort_dir},
        "has_more": len(rows) > limit,
        "next_cursor": next_cursor,
    }


def _table_statistics(db: Session, table_name: str) -> dict[str, object]:
    bind = db.get_bind()
    if bind.dialect.name == "postgresql":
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
    if bind.dialect.name in _EXACT_COUNT_DIALECTS:
        quoted = bind.dialect.identifier_preparer.quote(table_name)
        count = db.execute(sa.text(f"SELECT COUNT(*) FROM {quoted}")).scalar()
        return {**_empty_stats(), "row_count": int(count or 0), "estimated": False}
    return _empty_stats()


def _empty_stats() -> dict[str, object]:
    return {
        "row_count": None,
        "estimated": True,
        "table_bytes": None,
        "index_bytes": None,
        "total_bytes": None,
        "analyzed_at": None,
    }


def _filter_expression(column, operation: str, raw_value: str):
    if operation == "contains":
        if not isinstance(column.type, (sa.String, sa.Text)):
            raise HTTPException(status_code=400, detail="contains is only valid for text columns")
        return column.ilike(f"%{raw_value}%")
    if operation not in {"eq", "gte", "lte"}:
        raise HTTPException(status_code=400, detail="filter_op must be contains, eq, gte, or lte")
    value = _coerce(column, raw_value)
    return {"eq": column == value, "gte": column >= value, "lte": column <= value}[operation]


def _cursor_expression(column, id_column, column_meta, raw_value, raw_id, *, descending: bool):
    identifier_compare = (
        (id_column < raw_id if descending else id_column > raw_id)
        if id_column is not None
        else sa.false()
    )
    if raw_value is None:
        return sa.and_(column.is_(None), identifier_compare) if id_column is not None else column.is_(None)
    value = _coerce_cursor(column_meta, raw_value)
    compare = column < value if descending else column > value
    tie = sa.and_(column == value, identifier_compare) if id_column is not None else sa.false()
    return sa.or_(compare, tie, column.is_(None))


def _coerce_cursor(column, value: Any) -> Any:
    try:
        is_datetime = column.type.python_type is datetime
    except (AttributeError, NotImplementedError):
        is_datetime = False
    if not is_datetime:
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


def _serialize_model(row: object, columns: dict[str, object]) -> dict[str, object]:
    return {
        name: "[REDACTED]" if _is_sensitive(name) else _json_value(getattr(row, name))
        for name in columns
    }


def _json_value(value: object) -> object:
    if isinstance(value, datetime):
        return unix_seconds(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, bytes):
        return f"[BINARY {len(value)} bytes]"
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


def _encode_cursor(payload: dict[str, object]) -> str:
    encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(encoded).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> dict[str, object]:
    try:
        padding = "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(cursor + padding))
    except Exception as exc:
        raise HTTPException(status_code=400, detail="invalid cursor") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="invalid cursor")
    return payload
