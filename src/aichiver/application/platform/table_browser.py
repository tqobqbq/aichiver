"""Database-owned table browser queries for the operator console."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from aichiver.artifact_locator import parse_artifact_id_wire
from aichiver.capture_identity import parse_capture_id_wire
from aichiver.db.models import Base
from aichiver.replay.capture_lookup import (
    ReplayGraphError,
    capture_selections,
)
from aichiver.time import datetime_from_unix_microseconds


_SENSITIVE_PARTS = (
    "password",
    "secret",
    "credential",
    "token",
    "cookie",
    "username_enc",
    "extra_fields",
)
_CAPTURE_TABLE_KINDS = {
    "get_captures": "get",
    "post_captures": "post",
}


class TableBrowserError(ValueError):
    """A table browse request is invalid or unavailable."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class CaptureGraphUnavailable(RuntimeError):
    """The selected capture page failed graph verification."""


@dataclass(frozen=True, slots=True)
class TableRows:
    table_name: str
    rows: list[Any]
    columns: dict[str, object]
    primary_key: tuple[object, ...]
    sort_by: str
    sort_dir: str
    has_more: bool


@dataclass(frozen=True, slots=True)
class TableQuery:
    table_name: str
    model: type
    columns: dict[str, object]
    primary_key: tuple[object, ...]
    sort_by: str
    sort_dir: str
    where_clause: object | None


def models() -> dict[str, type]:
    """Return the explicitly mapped operational table models."""

    return {
        mapper.local_table.name: mapper.class_
        for mapper in Base.registry.mappers
        if mapper.local_table.name in Base.metadata.tables
    }


def list_tables(db: Session) -> dict[str, object]:
    actual = set(sa.inspect(db.connection()).get_table_names())
    return {
        "items": [
            {
                "name": name,
                "label": name.replace("_", " ").title(),
                "exists": name in actual,
            }
            for name in sorted(models())
        ]
    }


def table_stats(db: Session) -> dict[str, object]:
    inspector = sa.inspect(db.connection())
    actual_tables = set(inspector.get_table_names())
    items: list[dict[str, object]] = []
    for table in sorted(Base.metadata.tables.values(), key=lambda item: item.name):
        exists = table.name in actual_tables
        stats = table_statistics(db, table.name) if exists else empty_stats()
        items.append(
            {
                "name": table.name,
                "exists": exists,
                "column_count": len(table.columns),
                "index_count": len(table.indexes),
                **stats,
            }
        )
    extra = sorted(
        name
        for name in actual_tables - set(Base.metadata.tables)
        if name != "alembic_version"
    )
    return {
        "items": items,
        "extra_tables": extra,
        "count_strategy": "planner-estimate-first",
    }


def table_schema(db: Session, table_name: str) -> dict[str, object]:
    model = model_or_error(table_name)
    actual = set(sa.inspect(db.connection()).get_table_names())
    if table_name not in actual:
        raise TableBrowserError(404, "table does not exist")
    columns = sa.inspect(model).columns
    return {
        "table": table_name,
        "columns": [
            {
                "name": column.key,
                "type": str(column.type),
                "nullable": column.nullable,
                "primary_key": column.primary_key,
                "masked": is_sensitive(column.key),
                "sortable": not is_binary_type(column.type),
                "filterable": (
                    not is_binary_type(column.type)
                    and not is_sensitive(column.key)
                ),
            }
            for column in columns
        ],
    }


def prepare_table_query(
    *,
    table_name: str,
    sort_by: str | None,
    sort_dir: str,
    filter_column: str | None,
    filter_op: str,
    filter_value: str | None,
) -> TableQuery:
    """Validate inputs and prepare the stable query before cursor decoding."""

    model = model_or_error(table_name)
    mapper = sa.inspect(model)
    columns = {column.key: column for column in mapper.columns}
    primary_key = tuple(mapper.primary_key)
    if not primary_key or any(is_binary_type(column.type) for column in primary_key):
        raise TableBrowserError(409, "table has no stable primary key")
    selected_sort = sort_by or (
        "id" if "id" in columns else primary_key[0].key
    )
    if selected_sort not in columns or is_binary_type(columns[selected_sort].type):
        raise TableBrowserError(400, "invalid sort column")
    if sort_dir not in {"asc", "desc"}:
        raise TableBrowserError(400, "sort_dir must be asc or desc")

    where_clause = None
    if filter_column is not None or filter_value is not None:
        if (
            filter_column not in columns
            or filter_value is None
            or is_sensitive(str(filter_column))
        ):
            raise TableBrowserError(400, "invalid table filter")
        where_clause = filter_expression(
            columns[str(filter_column)],
            filter_op,
            filter_value,
            table_name=table_name,
        )
    return TableQuery(
        table_name=table_name,
        model=model,
        columns=columns,
        primary_key=primary_key,
        sort_by=selected_sort,
        sort_dir=sort_dir,
        where_clause=where_clause,
    )


def browse_table(
    db: Session,
    *,
    query_plan: TableQuery,
    limit: int,
    cursor_payload: dict[str, object] | None,
) -> TableRows:
    """Run one bounded, stable table page query from a decoded cursor."""

    table_name = query_plan.table_name
    model = query_plan.model
    columns = query_plan.columns
    primary_key = query_plan.primary_key
    selected_sort = query_plan.sort_by
    sort_dir = query_plan.sort_dir
    query = db.query(model)
    if query_plan.where_clause is not None:
        query = query.filter(query_plan.where_clause)

    sort_column = getattr(model, selected_sort)
    tie_breakers = tuple(
        getattr(model, column.key)
        for column in primary_key
        if column.key != selected_sort
    )
    if cursor_payload is not None:
        if set(cursor_payload) != {"value", "primary_key"}:
            raise TableBrowserError(400, "invalid cursor")
        primary_key_values = cursor_primary_key_values(
            primary_key,
            cursor_payload.get("primary_key"),
        )
        if selected_sort in primary_key_values:
            raw_sort_value = cursor_payload.get("value")
            if raw_sort_value is None or coerce_cursor(
                columns[selected_sort],
                raw_sort_value,
            ) != primary_key_values[selected_sort]:
                raise TableBrowserError(400, "invalid cursor")
        query = query.filter(
            cursor_expression(
                sort_column,
                columns[selected_sort],
                cursor_payload.get("value"),
                tie_breakers,
                tuple(
                    primary_key_values[column.key]
                    for column in primary_key
                    if column.key != selected_sort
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
    rows = verified_capture_table_rows(db, table_name=table_name, rows=rows)
    return TableRows(
        table_name=table_name,
        rows=rows[:limit],
        columns=columns,
        primary_key=primary_key,
        sort_by=selected_sort,
        sort_dir=sort_dir,
        has_more=len(rows) > limit,
    )


def verified_capture_table_rows(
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
        raise CaptureGraphUnavailable(
            "Capture table graph verification failed"
        ) from exc
    return [selection.capture for selection in selections]


def table_statistics(db: Session, table_name: str) -> dict[str, object]:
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
        return empty_stats()
    return {
        "row_count": int(row["row_count"]),
        "estimated": True,
        "table_bytes": int(row["table_bytes"]),
        "index_bytes": int(row["index_bytes"]),
        "total_bytes": int(row["total_bytes"]),
        "analyzed_at": (
            int(row["analyzed_at"])
            if row["analyzed_at"] is not None
            else None
        ),
    }


def empty_stats() -> dict[str, object]:
    return {
        "row_count": None,
        "estimated": True,
        "table_bytes": None,
        "index_bytes": None,
        "total_bytes": None,
        "analyzed_at": None,
    }


def filter_expression(
    column,
    operation: str,
    raw_value: str,
    *,
    table_name: str,
):
    if operation == "contains":
        if not isinstance(column.type, (sa.String, sa.Text)):
            raise TableBrowserError(400, "contains is only valid for text columns")
        return column.ilike(f"%{raw_value}%")
    if operation not in {"eq", "gte", "lte"}:
        raise TableBrowserError(
            400,
            "filter_op must be contains, eq, gte, or lte",
        )
    if is_capture_identity_column(table_name, column.key):
        try:
            value = parse_capture_id_wire(raw_value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise TableBrowserError(
                400,
                f"invalid value for {column.key}",
            ) from exc
    elif is_artifact_identity_column(table_name, column.key):
        try:
            value = parse_artifact_id_wire(raw_value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise TableBrowserError(
                400,
                f"invalid value for {column.key}",
            ) from exc
    else:
        value = coerce(column, raw_value)
    return {
        "eq": column == value,
        "gte": column >= value,
        "lte": column <= value,
    }[operation]


def cursor_expression(
    column,
    column_meta,
    raw_value,
    tie_breakers,
    tie_breaker_values,
    *,
    descending: bool,
):
    identifier_compare = lexicographic_compare(
        tie_breakers,
        tie_breaker_values,
        descending=descending,
    )
    if raw_value is None:
        return sa.and_(column.is_(None), identifier_compare)
    value = coerce_cursor(column_meta, raw_value)
    compare = column < value if descending else column > value
    tie = sa.and_(column == value, identifier_compare)
    return sa.or_(compare, tie, column.is_(None))


def lexicographic_compare(columns, values, *, descending: bool):
    if len(columns) != len(values):
        raise TableBrowserError(400, "invalid cursor")
    if not columns:
        return sa.false()
    left = columns[0] if len(columns) == 1 else sa.tuple_(*columns)
    right = values[0] if len(values) == 1 else sa.tuple_(*values)
    return left < right if descending else left > right


def cursor_primary_key_values(
    primary_key,
    raw: object,
) -> dict[str, object]:
    if not isinstance(raw, list) or len(raw) != len(primary_key):
        raise TableBrowserError(400, "invalid cursor")
    values: dict[str, object] = {}
    for column, item in zip(primary_key, raw, strict=True):
        if (
            not isinstance(item, dict)
            or set(item) != {"name", "value"}
            or item.get("name") != column.key
            or item.get("value") is None
        ):
            raise TableBrowserError(400, "invalid cursor")
        values[column.key] = coerce_cursor(column, item["value"])
    return values


def coerce_cursor(column, value: Any) -> Any:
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
            or (
                python_type is int
                and (isinstance(value, bool) or not isinstance(value, int))
            )
            or (python_type is bool and not isinstance(value, bool))
            or (python_type is UUID and not isinstance(value, str))
        ):
            raise TableBrowserError(400, "invalid cursor")
        return coerce(column, value)
    if isinstance(value, bool) or not isinstance(value, int):
        raise TableBrowserError(400, "invalid cursor")
    try:
        return datetime_from_unix_microseconds(value)
    except (OverflowError, OSError, ValueError) as exc:
        raise TableBrowserError(400, "invalid cursor") from exc


def coerce(column, value: Any) -> Any:
    if value is None:
        return None
    try:
        python_type = column.type.python_type
    except (AttributeError, NotImplementedError):
        return value
    try:
        if python_type is datetime:
            return datetime.fromtimestamp(int(value), tz=UTC)
        if python_type is bool:
            if str(value).lower() not in {"true", "false", "1", "0"}:
                raise ValueError
            return str(value).lower() in {"true", "1"}
        if isinstance(python_type, type) and issubclass(python_type, Enum):
            return python_type(str(value))
        return python_type(value)
    except (TypeError, ValueError) as exc:
        raise TableBrowserError(
            400,
            f"invalid value for {column.key}",
        ) from exc


def is_sensitive(name: str) -> bool:
    lowered = name.lower()
    return any(part in lowered for part in _SENSITIVE_PARTS)


def is_binary_type(column_type: object) -> bool:
    return isinstance(column_type, (sa.LargeBinary, sa.BINARY, sa.VARBINARY))


def is_capture_identity_column(table_name: str, column_name: str) -> bool:
    return (
        table_name in {"get_captures", "post_captures"}
        and column_name == "id"
    ) or (
        table_name == "get_url_states"
        and column_name == "last_complete_get_capture_id"
    ) or (
        table_name == "human_labels"
        and column_name == "subject_id"
    )


def is_artifact_identity_column(table_name: str, column_name: str) -> bool:
    return (table_name == "artifacts" and column_name == "id") or (
        table_name == "get_captures" and column_name == "artifact_id"
    ) or (
        table_name == "post_captures"
        and column_name in {"request_artifact_id", "response_artifact_id"}
    )


def model_or_error(table_name: str):
    model = models().get(table_name)
    if model is None:
        raise TableBrowserError(404, "table is not available")
    return model


__all__ = [
    "CaptureGraphUnavailable",
    "TableBrowserError",
    "TableQuery",
    "TableRows",
    "browse_table",
    "filter_expression",
    "is_artifact_identity_column",
    "is_binary_type",
    "is_capture_identity_column",
    "is_sensitive",
    "list_tables",
    "models",
    "prepare_table_query",
    "table_schema",
    "table_stats",
]
