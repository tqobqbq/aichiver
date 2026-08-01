from __future__ import annotations

import hashlib
import json
import math
import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Iterator, Mapping, Sequence

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from webarchiver.db.identifiers import safe_sql_identifier
from webarchiver.db.session import (
    SavepointSettlementError,
    current_trial_schema,
    fail_closed_savepoint,
)
from webarchiver.script_runtime.helpers import can_enable_real_ddl


# Allowlisted logical column types -> Postgres types. Scripts declare logical
# names so generated DDL can never inject arbitrary type text.
ALLOWED_COLUMN_TYPES: dict[str, str] = {
    "text": "TEXT",
    "int": "BIGINT",
    "integer": "BIGINT",
    "bigint": "BIGINT",
    "float": "DOUBLE PRECISION",
    "double": "DOUBLE PRECISION",
    "bool": "BOOLEAN",
    "boolean": "BOOLEAN",
    "json": "JSONB",
    "jsonb": "JSONB",
    "timestamp": "TIMESTAMPTZ",
    "timestamptz": "TIMESTAMPTZ",
}

DDL_ENV_FLAG = "WEBARCHIVER_SITE_AI_APPLY_SCRIPT_DDL"
SQLITE_EVALUATION_ENV_FLAG = (
    "WEBARCHIVER_SITE_AI_SQLITE_EVALUATION_CUSTOM_TABLES"
)
_CUSTOM_TABLE_READ_OBSERVER: ContextVar[Callable[[str], None] | None] = ContextVar(
    "webarchiver_custom_table_read_observer",
    default=None,
)
_CUSTOM_TABLE_PREFIX = "wa_custom_"
_POSTGRES_IDENTIFIER_MAX_BYTES = 63
_MAX_SCRIPT_ID = 2**63 - 1
_MAX_CUSTOM_VALUE_DEPTH = 64
_CATALOG_TYPES = {
    "TEXT": "text",
    "BIGINT": "bigint",
    "DOUBLE PRECISION": "double precision",
    "BOOLEAN": "boolean",
    "JSONB": "jsonb",
    "TIMESTAMPTZ": "timestamp with time zone",
}
_SQLITE_COLUMN_TYPES = {
    "TEXT": "TEXT",
    "BIGINT": "INTEGER",
    "DOUBLE PRECISION": "REAL",
    "BOOLEAN": "BOOLEAN",
    "JSONB": "JSON",
    "TIMESTAMPTZ": "TIMESTAMP",
}
_CUSTOM_TABLE_SCHEMA_SQL = text(
    """
    SELECT
        c.relkind AS relation_kind,
        c.relpersistence AS relation_persistence,
        a.attname AS column_name,
        pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
        a.attnotnull AS not_null,
        a.attidentity AS identity_kind,
        a.attgenerated AS generated_kind,
        pg_catalog.pg_get_expr(d.adbin, d.adrelid) AS default_expression,
        EXISTS (
            SELECT 1
            FROM pg_catalog.pg_index AS i
            WHERE i.indrelid = c.oid
              AND i.indisprimary
              AND a.attnum = ANY (i.indkey::smallint[])
        ) AS primary_key
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_attribute AS a
      ON a.attrelid = c.oid
    LEFT JOIN pg_catalog.pg_attrdef AS d
      ON d.adrelid = c.oid
     AND d.adnum = a.attnum
    WHERE c.oid = pg_catalog.to_regclass(pg_catalog.quote_ident(:table_name))
      AND a.attnum > 0
      AND NOT a.attisdropped
    ORDER BY a.attnum
    """
)


@dataclass(frozen=True, slots=True)
class CustomTableLimits:
    write_batch_rows: int = 256
    write_batch_bytes: int = 1024 * 1024
    write_total_rows: int = 4096
    write_total_bytes: int = 16 * 1024 * 1024
    read_rows: int = 4096
    read_total_bytes: int = 16 * 1024 * 1024
    mutation_rows: int = 4096
    max_columns_per_row: int = 256
    max_bind_parameters: int = 32_768

    def __post_init__(self) -> None:
        for field, value in (
            ("write_batch_rows", self.write_batch_rows),
            ("write_batch_bytes", self.write_batch_bytes),
            ("write_total_rows", self.write_total_rows),
            ("write_total_bytes", self.write_total_bytes),
            ("read_rows", self.read_rows),
            ("read_total_bytes", self.read_total_bytes),
            ("mutation_rows", self.mutation_rows),
            ("max_columns_per_row", self.max_columns_per_row),
            ("max_bind_parameters", self.max_bind_parameters),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"custom table {field} must be a positive integer")
        if self.write_total_rows < self.write_batch_rows:
            raise ValueError("custom table write_total_rows must cover one batch")
        if self.write_total_bytes < self.write_batch_bytes:
            raise ValueError("custom table write_total_bytes must cover one batch")
        if self.mutation_rows > self.max_bind_parameters:
            raise ValueError(
                "custom table mutation_rows cannot exceed max_bind_parameters"
            )


DEFAULT_CUSTOM_TABLE_LIMITS = CustomTableLimits()


class CustomTableError(ValueError):
    pass


class CustomTableLimitError(CustomTableError):
    pass


class CustomTablePersistenceError(RuntimeError):
    pass


@contextmanager
def bind_custom_table_read_observer(
    observer: Callable[[str], None] | None,
) -> Iterator[None]:
    """Observe successful authored reads by physical table name."""

    token = _CUSTOM_TABLE_READ_OBSERVER.set(observer)
    try:
        yield
    finally:
        _CUSTOM_TABLE_READ_OBSERVER.reset(token)


def _report_custom_table_read(table: str) -> None:
    observer = _CUSTOM_TABLE_READ_OBSERVER.get()
    if observer is not None:
        observer(table)


def _require_limits(limits: CustomTableLimits) -> None:
    if not isinstance(limits, CustomTableLimits):
        raise TypeError("limits must be a CustomTableLimits instance")


def _require_non_negative_usage(value: int, *, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"custom table {name} must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class CustomTableUsage:
    write_rows: int = 0
    write_bytes: int = 0
    mutation_rows: int = 0
    _owner: object | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        _require_non_negative_usage(self.write_rows, name="write rows")
        _require_non_negative_usage(self.write_bytes, name="write bytes")
        _require_non_negative_usage(self.mutation_rows, name="mutation rows")


class CustomTableUnitOfWork:
    """Root-shared custom-table budget with nested-frame checkpoints."""

    __slots__ = (
        "_limits",
        "_write_rows",
        "_write_bytes",
        "_mutation_rows",
        "_checkpoint_owner",
    )

    def __init__(
        self,
        limits: CustomTableLimits = DEFAULT_CUSTOM_TABLE_LIMITS,
    ) -> None:
        _require_limits(limits)
        self._limits = limits
        self._write_rows = 0
        self._write_bytes = 0
        self._mutation_rows = 0
        self._checkpoint_owner = object()

    @property
    def limits(self) -> CustomTableLimits:
        return self._limits

    @property
    def write_rows(self) -> int:
        return self._write_rows

    @property
    def write_bytes(self) -> int:
        return self._write_bytes

    @property
    def mutation_rows(self) -> int:
        return self._mutation_rows

    def checkpoint(self) -> CustomTableUsage:
        return CustomTableUsage(
            write_rows=self._write_rows,
            write_bytes=self._write_bytes,
            mutation_rows=self._mutation_rows,
            _owner=self._checkpoint_owner,
        )

    def restore(self, checkpoint: CustomTableUsage) -> None:
        if not isinstance(checkpoint, CustomTableUsage):
            raise TypeError("custom table checkpoint must be a CustomTableUsage")
        if checkpoint._owner is not self._checkpoint_owner:
            raise ValueError("custom table checkpoint belongs to another transaction")
        if (
            checkpoint.write_rows > self._write_rows
            or checkpoint.write_bytes > self._write_bytes
            or checkpoint.mutation_rows > self._mutation_rows
        ):
            raise ValueError("custom table checkpoint is ahead of current usage")
        self._write_rows = checkpoint.write_rows
        self._write_bytes = checkpoint.write_bytes
        self._mutation_rows = checkpoint.mutation_rows

    def require_limits(self, limits: CustomTableLimits) -> None:
        _require_limits(limits)
        if limits != self._limits:
            raise CustomTableError(
                "custom table calls in one root transaction must share one limit set"
            )

    def reserve_write(self, *, rows: int, bytes_: int) -> None:
        _require_non_negative_usage(rows, name="write rows")
        _require_non_negative_usage(bytes_, name="write bytes")
        if rows > self._limits.write_total_rows - self._write_rows:
            raise CustomTableLimitError(
                "custom table write exceeds its root transaction row limit"
            )
        if bytes_ > self._limits.write_total_bytes - self._write_bytes:
            raise CustomTableLimitError(
                "custom table write exceeds its root transaction byte limit"
            )
        self._write_rows += rows
        self._write_bytes += bytes_

    def reserve_mutation(self, rows: int) -> None:
        _require_non_negative_usage(rows, name="mutation rows")
        if rows > self.remaining_mutation_rows:
            raise CustomTableLimitError(
                "custom table mutation exceeds its root transaction row limit"
            )
        self._mutation_rows += rows

    @property
    def remaining_mutation_rows(self) -> int:
        return self._limits.mutation_rows - self._mutation_rows

    def settle_root_transaction(self) -> None:
        self._write_rows = 0
        self._write_bytes = 0
        self._mutation_rows = 0
        self._checkpoint_owner = object()


@dataclass(frozen=True, slots=True)
class _PreparedCustomRow:
    columns: tuple[str, ...]
    values: tuple[Any, ...]
    estimated_bytes: int


def ensure_custom_table(
    db: Session,
    *,
    script_id: int,
    name: str,
    columns: Mapping[str, str] | Sequence[tuple[str, str]],
) -> dict[str, object]:
    """Create a script-declared table (CREATE TABLE IF NOT EXISTS).

    ``name`` is a script-local logical name. Every DDL and CRUD operation maps
    it to the collision-free physical name
    ``wa_custom_<script_id>_<name>``. There is no unowned global-table fallback.

    Authorization has two boundaries (see docs/g3 plan):
      - inside a trial sandbox (search_path bound to an isolated trial schema)
        the create is allowed unconditionally — the sandbox is the safety
        boundary and public-schema writes are already blocked;
      - in production it requires the post-review DDL gate (can_enable_real_ddl)
        plus an explicit env flag, mirroring apply_autonomy_resources.

    Production DDL runs only on PostgreSQL. The isolated live-evaluation
    harness may explicitly enable a SQLite-compatible implementation; it is
    off by default and never changes production authorization.
    """
    plan, column_defs = _custom_table_plan(
        script_id=script_id,
        name=name,
        columns=columns,
    )
    payload: dict[str, object] = {
        "profile": "site-ai-script-custom-table-ddl-v1",
        "table": plan["table"],
        "physical_table": plan["physical_table"],
        "columns": plan["columns"],
        "migration_id": plan["migration_id"],
        "sql_preview": plan["sql_preview"],
    }
    backend = _custom_table_backend(db)
    if backend is None:
        return {**payload, "status": "skipped", "reason": "postgresql_required"}
    if backend == "sqlite_evaluation":
        ddl = _sqlite_custom_table_ddl(
            table=str(plan["physical_table"]),
            columns=column_defs,
        )
        with fail_closed_savepoint(db):
            db.execute(text(ddl))
            _assert_sqlite_custom_table_schema(
                db,
                table=str(plan["physical_table"]),
                columns=column_defs,
            )
        return {
            **payload,
            "status": "applied",
            "mode": "sqlite_evaluation",
            "ddl": ddl,
        }
    auth = _authorize_ddl(db, script_id)
    if not auth["allowed"]:
        return {**payload, "status": "skipped", "reason": auth["reason"]}
    ddl = str(plan["sql_preview"])
    with fail_closed_savepoint(db):
        db.execute(text(ddl))
        _assert_custom_table_schema(
            db,
            table=str(plan["physical_table"]),
            columns=column_defs,
        )
    return {**payload, "status": "applied", "mode": auth["mode"], "ddl": ddl}


def preview_custom_table_ddl(
    *,
    script_id: int,
    name: str,
    columns: Mapping[str, str] | Sequence[tuple[str, str]],
) -> dict[str, object]:
    return _custom_table_plan(
        script_id=script_id,
        name=name,
        columns=columns,
    )[0]


def _custom_table_plan(
    *,
    script_id: int,
    name: str,
    columns: Mapping[str, str] | Sequence[tuple[str, str]],
) -> tuple[dict[str, object], list[tuple[str, str]]]:
    logical_table, physical_table = _custom_table_names(
        script_id=script_id,
        name=name,
    )
    column_defs = _validate_columns(
        columns,
        max_columns=DEFAULT_CUSTOM_TABLE_LIMITS.max_columns_per_row,
    )
    column_sql = ", ".join(
        f'{_quote(column)} {sql_type}' for column, sql_type in column_defs
    )
    ddl = (
        f"CREATE TABLE IF NOT EXISTS {_quote(physical_table)} "
        f"(id BIGSERIAL PRIMARY KEY, {column_sql})"
    )
    canonical = {
        "profile": "site-ai-script-custom-table-ddl-plan-v1",
        "script_id": script_id,
        "table": logical_table,
        "physical_table": physical_table,
        "columns": column_defs,
        "sql": ddl,
    }
    digest = hashlib.sha256(
        json.dumps(
            canonical,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {
        "profile": "site-ai-script-custom-table-ddl-plan-v1",
        "migration_id": f"custom-table:{digest[:24]}",
        "table": logical_table,
        "physical_table": physical_table,
        "columns": [column for column, _type in column_defs],
        "sql_preview": ddl,
        "hash": f"sha256:{digest}",
    }, column_defs


def _assert_custom_table_schema(
    db: Session,
    *,
    table: str,
    columns: list[tuple[str, str]],
) -> None:
    rows = list(
        db.execute(
            _CUSTOM_TABLE_SCHEMA_SQL,
            {"table_name": table},
        ).mappings()
    )
    expected_count = len(columns) + 1
    if len(rows) != expected_count:
        raise CustomTablePersistenceError(
            f"custom table {table!r} has an incompatible column count: "
            f"expected={expected_count}, actual={len(rows)}"
        )
    if any(
        row["relation_kind"] != "r"
        or row["relation_persistence"] != "p"
        for row in rows
    ):
        raise CustomTablePersistenceError(
            f"custom table {table!r} is not an ordinary persistent table"
        )

    identifier = rows[0]
    default_expression = identifier["default_expression"]
    auto_generated = bool(identifier["identity_kind"]) or (
        isinstance(default_expression, str)
        and default_expression.startswith("nextval(")
    )
    if (
        identifier["column_name"] != "id"
        or identifier["data_type"] != "bigint"
        or identifier["not_null"] is not True
        or identifier["primary_key"] is not True
        or bool(identifier["generated_kind"])
        or not auto_generated
    ):
        raise CustomTablePersistenceError(
            f"custom table {table!r} has an incompatible id column"
        )

    for position, ((name, sql_type), actual) in enumerate(
        zip(columns, rows[1:], strict=True),
        start=2,
    ):
        expected_type = _CATALOG_TYPES[sql_type]
        if (
            actual["column_name"] != name
            or actual["data_type"] != expected_type
            or actual["not_null"] is not False
            or actual["primary_key"] is not False
            or bool(actual["identity_kind"])
            or bool(actual["generated_kind"])
            or actual["default_expression"] is not None
        ):
            raise CustomTablePersistenceError(
                f"custom table {table!r} has an incompatible column at "
                f"position {position}: expected={name}:{expected_type}"
            )


def _sqlite_custom_table_ddl(
    *,
    table: str,
    columns: list[tuple[str, str]],
) -> str:
    column_sql = ", ".join(
        f'{_quote(name)} {_SQLITE_COLUMN_TYPES[sql_type]}'
        for name, sql_type in columns
    )
    return (
        f"CREATE TABLE IF NOT EXISTS {_quote(table)} "
        f"(id INTEGER PRIMARY KEY AUTOINCREMENT, {column_sql})"
    )


def _sqlite_schema_rows(db: Session, *, table: str) -> list[dict[str, object]]:
    rows = db.execute(
        text(f"PRAGMA table_info({_quote(table)})")
    ).mappings()
    return [dict(row) for row in rows]


def _assert_sqlite_custom_table_schema(
    db: Session,
    *,
    table: str,
    columns: list[tuple[str, str]],
) -> None:
    rows = _sqlite_schema_rows(db, table=table)
    expected_count = len(columns) + 1
    if len(rows) != expected_count:
        raise CustomTablePersistenceError(
            f"custom table {table!r} has an incompatible column count: "
            f"expected={expected_count}, actual={len(rows)}"
        )
    identifier = rows[0]
    if (
        identifier.get("name") != "id"
        or str(identifier.get("type") or "").upper() != "INTEGER"
        or int(identifier.get("pk") or 0) != 1
    ):
        raise CustomTablePersistenceError(
            f"custom table {table!r} has an incompatible id column"
        )
    for position, ((name, sql_type), actual) in enumerate(
        zip(columns, rows[1:], strict=True),
        start=2,
    ):
        expected_type = _SQLITE_COLUMN_TYPES[sql_type]
        if (
            actual.get("name") != name
            or str(actual.get("type") or "").upper() != expected_type
            or int(actual.get("pk") or 0) != 0
            or actual.get("dflt_value") is not None
        ):
            raise CustomTablePersistenceError(
                f"custom table {table!r} has an incompatible column at "
                f"position {position}: expected={name}:{expected_type}"
            )


def _sqlite_custom_column_types(
    db: Session,
    *,
    table: str,
) -> dict[str, str]:
    rows = _sqlite_schema_rows(db, table=table)
    if not rows:
        raise CustomTablePersistenceError(
            f"custom table {table!r} does not exist"
        )
    columns: dict[str, str] = {}
    for row in rows:
        name = str(row.get("name") or "")
        column_type = str(row.get("type") or "").upper()
        if not name or column_type not in {
            "INTEGER",
            "REAL",
            "TEXT",
            "BOOLEAN",
            "JSON",
            "TIMESTAMP",
        }:
            raise CustomTablePersistenceError(
                f"custom table {table!r} has an unsupported SQLite schema"
            )
        columns[name] = column_type
    if columns.get("id") != "INTEGER":
        raise CustomTablePersistenceError(
            f"custom table {table!r} has an incompatible id column"
        )
    return columns


def _sqlite_encode_custom_value(value: Any, *, column_type: str) -> Any:
    if column_type == "JSON":
        try:
            return json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise CustomTableError(
                "custom table JSON values must be JSON-serializable"
            ) from exc
    if column_type == "TIMESTAMP" and isinstance(value, (datetime, date)):
        return value.isoformat()
    if column_type == "REAL" and isinstance(value, Decimal):
        return float(value)
    if column_type == "BOOLEAN" and isinstance(value, bool):
        return int(value)
    if isinstance(value, memoryview):
        return bytes(value)
    if isinstance(value, (Mapping, list, tuple)):
        raise CustomTableError(
            "structured custom table values require a JSON column"
        )
    return value


def _sqlite_decode_custom_value(value: Any, *, column_type: str) -> Any:
    if value is None:
        return None
    if column_type == "JSON":
        if not isinstance(value, str):
            raise CustomTablePersistenceError(
                "custom table SQLite JSON value has an invalid storage type"
            )
        try:
            return json.loads(value)
        except ValueError as exc:
            raise CustomTablePersistenceError(
                "custom table SQLite JSON value is invalid"
            ) from exc
    if column_type == "BOOLEAN":
        if value not in (0, 1, False, True):
            raise CustomTablePersistenceError(
                "custom table SQLite boolean value is invalid"
            )
        return bool(value)
    if column_type == "TIMESTAMP" and isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError as exc:
            raise CustomTablePersistenceError(
                "custom table SQLite timestamp value is invalid"
            ) from exc
    return value


def _sqlite_normalize_named_params(
    params: Mapping[str, Any],
    *,
    column_types: Mapping[str, str],
) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for name, value in params.items():
        if name.startswith("set_"):
            column = name[4:]
        elif name.startswith("w_"):
            column = name[2:]
        else:
            column = None
        normalized[name] = (
            _sqlite_encode_custom_value(
                value,
                column_type=column_types[column],
            )
            if column is not None and column in column_types
            else value
        )
    return normalized


def write_custom_rows(
    db: Session,
    *,
    script_id: int,
    name: str,
    rows: Sequence[Mapping[str, Any]],
    limits: CustomTableLimits = DEFAULT_CUSTOM_TABLE_LIMITS,
    uow: CustomTableUnitOfWork | None = None,
) -> dict[str, object]:
    logical_table, physical_table = _custom_table_names(
        script_id=script_id,
        name=name,
    )
    _require_limits(limits)
    if uow is not None:
        uow.require_limits(limits)
    prepared = _prepare_custom_rows(rows, limits=limits)
    payload: dict[str, object] = {
        "profile": "site-ai-script-custom-table-write-v1",
        "table": logical_table,
        "physical_table": physical_table,
        "row_count": len(prepared),
    }
    backend = _custom_table_backend(db)
    if backend is None:
        return {**payload, "status": "skipped", "reason": "postgresql_required"}
    if not prepared:
        return {**payload, "status": "written", "written": 0}

    written = 0
    sqlite_column_types = (
        _sqlite_custom_column_types(db, table=physical_table)
        if backend == "sqlite_evaluation"
        else None
    )
    with _custom_table_budget_guard(uow), fail_closed_savepoint(db):
        if uow is not None:
            uow.reserve_write(
                rows=len(prepared),
                bytes_=sum(row.estimated_bytes for row in prepared),
            )
        for chunk in _custom_write_chunks(prepared, limits=limits):
            written += _insert_custom_chunk(
                db,
                table=physical_table,
                rows=chunk,
                sqlite_column_types=sqlite_column_types,
            )
        if written != len(prepared):  # pragma: no cover - chunk proof is exact
            raise CustomTablePersistenceError(
                "custom table write did not return every input row"
            )
    return {**payload, "status": "written", "written": written}


# Comparison operators scripts may use in `where` conditions. Values are always
# bound parameters; only the operator token itself reaches the SQL text.
ALLOWED_WHERE_OPS = {"=", "!=", "<", "<=", ">", ">=", "like"}


def select_custom_rows(
    db: Session,
    *,
    script_id: int,
    name: str,
    where: Mapping[str, Any] | None = None,
    order_by: str | None = None,
    descending: bool = False,
    limit: int | None = None,
    limits: CustomTableLimits = DEFAULT_CUSTOM_TABLE_LIMITS,
) -> list[dict[str, Any]]:
    _logical_table, physical_table = _custom_table_names(
        script_id=script_id,
        name=name,
    )
    _require_limits(limits)
    requested_limit = _select_limit(limit, hard_limit=limits.read_rows)
    if not isinstance(descending, bool):
        raise CustomTableError("custom table descending must be a boolean")
    backend = _custom_table_backend(db)
    if backend is None:
        return []
    condition, params = _where_clause(
        where,
        max_columns=limits.max_columns_per_row,
    )
    _assert_custom_parameter_bytes(params, limit=limits.write_batch_bytes)
    if len(params) + 1 > limits.max_bind_parameters:
        raise CustomTableLimitError(
            "custom table select exceeds its bind parameter limit"
        )
    sql = f'SELECT * FROM {_quote(physical_table)}{condition}'
    if order_by is not None:
        direction = " DESC" if descending else ""
        sql += f' ORDER BY {_quote(_validate_column_name(order_by))}{direction}'
    if requested_limit == 0:
        return []
    sqlite_column_types = (
        _sqlite_custom_column_types(db, table=physical_table)
        if backend == "sqlite_evaluation"
        else None
    )
    if sqlite_column_types is not None:
        params = _sqlite_normalize_named_params(
            params,
            column_types=sqlite_column_types,
        )
    params["_limit"] = (
        requested_limit if limit is not None else limits.read_rows + 1
    )
    sql += " LIMIT :_limit"
    statement = _custom_text(sql, params).execution_options(
        stream_results=True,
        max_row_buffer=min(requested_limit + int(limit is None), 256),
    )
    result = db.execute(statement, params)
    rows = _bounded_custom_result_rows(
        result,
        requested_limit=requested_limit,
        implicit_limit=limit is None,
        limits=limits,
        sqlite_column_types=sqlite_column_types,
    )
    _report_custom_table_read(physical_table)
    return rows


def update_custom_rows(
    db: Session,
    *,
    script_id: int,
    name: str,
    values: Mapping[str, Any],
    where: Mapping[str, Any],
    limits: CustomTableLimits = DEFAULT_CUSTOM_TABLE_LIMITS,
    uow: CustomTableUnitOfWork | None = None,
) -> dict[str, object]:
    logical_table, physical_table = _custom_table_names(
        script_id=script_id,
        name=name,
    )
    _require_limits(limits)
    if uow is not None:
        uow.require_limits(limits)
    if not isinstance(values, Mapping) or not values:
        raise CustomTableError("update requires at least one column value")
    if len(values) > limits.max_columns_per_row:
        raise CustomTableLimitError("custom table update exceeds its column limit")
    assignments: list[str] = []
    params: dict[str, Any] = {}
    update_columns: set[str] = set()
    for key, value in values.items():
        column = _validate_column_name(key)
        if column == "id":
            raise CustomTableError("column 'id' cannot be updated")
        if column in update_columns:
            raise CustomTableError("custom table update contains duplicate columns")
        update_columns.add(column)
        params[f"set_{column}"] = value
        assignments.append(f'{_quote(column)} = :set_{column}')
    condition, where_params = _where_clause(
        where,
        required=True,
        max_columns=limits.max_columns_per_row,
    )
    params.update(where_params)
    payload: dict[str, object] = {
        "profile": "site-ai-script-custom-table-update-v1",
        "table": logical_table,
        "physical_table": physical_table,
    }
    backend = _custom_table_backend(db)
    if backend is None:
        return {**payload, "status": "skipped", "reason": "postgresql_required"}
    _assert_custom_parameter_bytes(
        params,
        limit=limits.write_batch_bytes,
    )
    target_limit, overflow_limit = _custom_mutation_budget(
        limits,
        fixed_parameters=len(params),
        operation="update",
        uow=uow,
    )
    if backend == "sqlite_evaluation":
        sqlite_column_types = _sqlite_custom_column_types(
            db,
            table=physical_table,
        )
        params = _sqlite_normalize_named_params(
            params,
            column_types=sqlite_column_types,
        )
        where_params = _sqlite_normalize_named_params(
            where_params,
            column_types=sqlite_column_types,
        )
    with _custom_table_budget_guard(uow), fail_closed_savepoint(db):
        target_ids = _locked_custom_row_ids(
            db,
            table=physical_table,
            condition=condition,
            params=where_params,
            max_rows=target_limit,
            overflow_limit=overflow_limit,
            lock_rows=backend == "postgresql",
        )
        if uow is not None:
            uow.reserve_mutation(len(target_ids))
        updated = _mutate_custom_rows(
            db,
            sql=(
                f'UPDATE {_quote(physical_table)} SET {", ".join(assignments)} '
                'WHERE "id" IN :_target_ids RETURNING "id"'
            ),
            params={**params, "_target_ids": target_ids},
            target_ids=target_ids,
            operation="update",
            max_bind_parameters=limits.max_bind_parameters,
        )
    return {**payload, "status": "updated", "updated": updated}


def delete_custom_rows(
    db: Session,
    *,
    script_id: int,
    name: str,
    where: Mapping[str, Any],
    limits: CustomTableLimits = DEFAULT_CUSTOM_TABLE_LIMITS,
    uow: CustomTableUnitOfWork | None = None,
) -> dict[str, object]:
    logical_table, physical_table = _custom_table_names(
        script_id=script_id,
        name=name,
    )
    _require_limits(limits)
    if uow is not None:
        uow.require_limits(limits)
    condition, params = _where_clause(
        where,
        required=True,
        max_columns=limits.max_columns_per_row,
    )
    payload: dict[str, object] = {
        "profile": "site-ai-script-custom-table-delete-v1",
        "table": logical_table,
        "physical_table": physical_table,
    }
    backend = _custom_table_backend(db)
    if backend is None:
        return {**payload, "status": "skipped", "reason": "postgresql_required"}
    _assert_custom_parameter_bytes(
        params,
        limit=limits.write_batch_bytes,
    )
    target_limit, overflow_limit = _custom_mutation_budget(
        limits,
        fixed_parameters=len(params),
        operation="delete",
        uow=uow,
    )
    if backend == "sqlite_evaluation":
        params = _sqlite_normalize_named_params(
            params,
            column_types=_sqlite_custom_column_types(
                db,
                table=physical_table,
            ),
        )
    with _custom_table_budget_guard(uow), fail_closed_savepoint(db):
        target_ids = _locked_custom_row_ids(
            db,
            table=physical_table,
            condition=condition,
            params=params,
            max_rows=target_limit,
            overflow_limit=overflow_limit,
            lock_rows=backend == "postgresql",
        )
        if uow is not None:
            uow.reserve_mutation(len(target_ids))
        deleted = _mutate_custom_rows(
            db,
            sql=(
                f'DELETE FROM {_quote(physical_table)} '
                'WHERE "id" IN :_target_ids RETURNING "id"'
            ),
            params={"_target_ids": target_ids},
            target_ids=target_ids,
            operation="delete",
            max_bind_parameters=limits.max_bind_parameters,
        )
    return {**payload, "status": "deleted", "deleted": deleted}


@contextmanager
def _custom_table_budget_guard(
    uow: CustomTableUnitOfWork | None,
) -> Iterator[None]:
    if uow is None:
        yield
        return
    checkpoint = uow.checkpoint()
    try:
        yield
    except SavepointSettlementError:
        uow.settle_root_transaction()
        raise
    except BaseException:
        uow.restore(checkpoint)
        raise


def _prepare_custom_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    limits: CustomTableLimits,
) -> list[_PreparedCustomRow]:
    if isinstance(rows, (str, bytes, bytearray, memoryview)) or not isinstance(
        rows, Sequence
    ):
        raise TypeError("custom table rows must be a sequence of mappings")
    if len(rows) > limits.write_total_rows:
        raise CustomTableLimitError(
            "custom table write exceeds its root row limit"
        )

    prepared: list[_PreparedCustomRow] = []
    total_bytes = 0
    for row in rows:
        if not isinstance(row, Mapping) or not row:
            raise CustomTableError("custom table write rows must be non-empty mappings")
        if len(row) > limits.max_columns_per_row:
            raise CustomTableLimitError(
                "custom table write row exceeds its column limit"
            )
        items = tuple(row.items())
        columns = tuple(_validate_column_name(key) for key, _value in items)
        if "id" in columns:
            raise CustomTableError("column 'id' is reserved for the primary key")
        if len(set(columns)) != len(columns):
            raise CustomTableError("custom table write contains duplicate columns")
        if len(columns) > limits.max_bind_parameters:
            raise CustomTableLimitError(
                "custom table write row exceeds its bind parameter limit"
            )
        values = tuple(value for _key, value in items)
        remaining_total = limits.write_total_bytes - total_bytes
        estimate_limit = min(limits.write_batch_bytes, max(0, remaining_total))
        estimated_bytes = _estimate_custom_row(
            columns,
            values,
            limit=estimate_limit,
        )
        if (
            estimated_bytes > remaining_total
            and remaining_total < limits.write_batch_bytes
        ):
            raise CustomTableLimitError(
                "custom table write exceeds its root byte limit"
            )
        if estimated_bytes > limits.write_batch_bytes:
            raise CustomTableLimitError(
                "custom table row exceeds its batch byte limit"
            )
        total_bytes += estimated_bytes
        if total_bytes > limits.write_total_bytes:
            raise CustomTableLimitError(
                "custom table write exceeds its root byte limit"
            )
        prepared.append(_PreparedCustomRow(columns, values, estimated_bytes))
    return prepared


def _estimate_custom_row(
    columns: tuple[str, ...],
    values: tuple[Any, ...],
    *,
    limit: int,
) -> int:
    total = 128
    for column, value in zip(columns, values, strict=True):
        total = _bounded_add(total, len(column.encode("utf-8")) + 8, limit=limit)
        total = _bounded_add(
            total,
            _bounded_custom_value_bytes(value, limit=max(0, limit - total)),
            limit=limit,
        )
        if total > limit:
            return limit + 1
    return total


def _assert_custom_parameter_bytes(value: object, *, limit: int) -> None:
    if _bounded_custom_value_bytes(value, limit=limit) > limit:
        raise CustomTableLimitError("custom table parameters exceed their byte limit")


def _bounded_custom_value_bytes(value: object, *, limit: int) -> int:
    def walk(item: object, ancestors: set[int], depth: int, budget: int) -> int:
        if depth > _MAX_CUSTOM_VALUE_DEPTH:
            raise CustomTableLimitError(
                f"custom table value exceeds the nesting limit of {_MAX_CUSTOM_VALUE_DEPTH}"
            )
        if item is None:
            return 4
        if isinstance(item, bool):
            return 1
        if isinstance(item, int):
            digits = max(
                1,
                (item.bit_length() * 30103 + 99_999) // 100_000,
            ) + int(item < 0)
            return budget + 1 if digits > budget else digits
        if isinstance(item, float):
            if not math.isfinite(item):
                raise CustomTableError("custom table numeric values must be finite")
            return min(budget + 1, 32)
        if isinstance(item, Decimal):
            if not item.is_finite():
                raise CustomTableError("custom table numeric values must be finite")
            sign, digits, exponent = item.as_tuple()
            size = len(digits) + int(bool(sign)) + max(1, abs(int(exponent)))
            return budget + 1 if size > budget else size
        if isinstance(item, str):
            total = 0
            try:
                for offset in range(0, len(item), 4096):
                    total = _bounded_add(
                        total,
                        len(item[offset : offset + 4096].encode("utf-8")),
                        limit=budget,
                    )
                    if total > budget:
                        break
            except UnicodeEncodeError as exc:
                raise CustomTableError("custom table strings must be valid UTF-8") from exc
            return total
        if isinstance(item, (bytes, bytearray, memoryview)):
            size = len(item)
            return budget + 1 if size > budget else size
        if isinstance(item, (datetime, date)):
            return min(budget + 1, len(item.isoformat().encode("utf-8")))
        if not isinstance(item, (Mapping, list, tuple)):
            raise CustomTableError(
                f"unsupported custom table parameter type: {type(item).__name__}"
            )

        identity = id(item)
        if identity in ancestors:
            raise CustomTableError("custom table values must not be recursive")
        ancestors.add(identity)
        try:
            total = 2
            if isinstance(item, Mapping):
                entries = item.items()
                for key, child in entries:
                    if not isinstance(key, str):
                        raise CustomTableError("custom table JSON object keys must be strings")
                    total = _bounded_add(
                        total,
                        walk(key, ancestors, depth + 1, max(0, budget - total)),
                        limit=budget,
                    )
                    total = _bounded_add(total, 2, limit=budget)
                    total = _bounded_add(
                        total,
                        walk(child, ancestors, depth + 1, max(0, budget - total)),
                        limit=budget,
                    )
                    if total > budget:
                        break
                return total
            for child in item:
                total = _bounded_add(
                    total,
                    walk(child, ancestors, depth + 1, max(0, budget - total)),
                    limit=budget,
                )
                total = _bounded_add(total, 1, limit=budget)
                if total > budget:
                    break
            return total
        finally:
            ancestors.remove(identity)

    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise ValueError("custom table byte limit must be a non-negative integer")
    return walk(value, set(), 0, limit)


def _bounded_add(total: int, amount: int, *, limit: int) -> int:
    return limit + 1 if total > limit - amount else total + amount


def _custom_write_chunks(
    rows: list[_PreparedCustomRow],
    *,
    limits: CustomTableLimits,
):
    chunk: list[_PreparedCustomRow] = []
    chunk_bytes = 0
    chunk_parameters = 0
    for row in rows:
        row_parameters = len(row.values)
        if chunk and (
            row.columns != chunk[0].columns
            or len(chunk) >= limits.write_batch_rows
            or chunk_bytes + row.estimated_bytes > limits.write_batch_bytes
            or chunk_parameters + row_parameters > limits.max_bind_parameters
        ):
            yield chunk
            chunk = []
            chunk_bytes = 0
            chunk_parameters = 0
        chunk.append(row)
        chunk_bytes += row.estimated_bytes
        chunk_parameters += row_parameters
    if chunk:
        yield chunk


def _insert_custom_chunk(
    db: Session,
    *,
    table: str,
    rows: list[_PreparedCustomRow],
    sqlite_column_types: Mapping[str, str] | None = None,
) -> int:
    if not rows:
        return 0
    columns = rows[0].columns
    params: dict[str, object] = {}
    value_groups: list[str] = []
    for row_index, row in enumerate(rows):
        if row.columns != columns:
            raise CustomTablePersistenceError(
                "custom table batch mixed incompatible column sets"
            )
        placeholders: list[str] = []
        for column_index, (column, value) in enumerate(
            zip(row.columns, row.values, strict=True)
        ):
            parameter = f"v_{row_index}_{column_index}"
            params[parameter] = (
                _sqlite_encode_custom_value(
                    value,
                    column_type=sqlite_column_types[column],
                )
                if sqlite_column_types is not None
                else value
            )
            placeholders.append(f":{parameter}")
        value_groups.append(f"({', '.join(placeholders)})")
    column_sql = ", ".join(_quote(column) for column in columns)
    statement = _custom_text(
        f'INSERT INTO {_quote(table)} ({column_sql}) VALUES '
        f'{", ".join(value_groups)} RETURNING "id"',
        params,
    )
    returned = db.execute(statement, params).scalars().all()
    if (
        len(returned) != len(rows)
        or any(
            isinstance(value, bool)
            or not isinstance(value, int)
            or value <= 0
            for value in returned
        )
        or len(set(returned)) != len(returned)
    ):
        raise CustomTablePersistenceError(
            "custom table insert did not return one distinct id per row"
        )
    return len(returned)


def _select_limit(limit: int | None, *, hard_limit: int) -> int:
    if limit is None:
        return hard_limit
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise CustomTableError("custom table select limit must be a non-negative integer")
    if limit > hard_limit:
        raise CustomTableLimitError("custom table select limit exceeds the hard row limit")
    return limit


def _bounded_custom_result_rows(
    result: Any,
    *,
    requested_limit: int,
    implicit_limit: bool,
    limits: CustomTableLimits,
    sqlite_column_types: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    total_bytes = 0
    try:
        for mapping in result.mappings():
            if len(rows) >= requested_limit:
                if implicit_limit:
                    raise CustomTableLimitError(
                        "custom table select exceeds its hard row limit; "
                        "use an explicit page limit"
                    )
                raise CustomTablePersistenceError(
                    "custom table select returned more rows than its SQL limit"
                )
            # ``id`` is platform-owned and is returned in addition to the
            # script-declared columns governed by max_columns_per_row.
            if len(mapping) > limits.max_columns_per_row + 1:
                raise CustomTableLimitError(
                    "custom table select row exceeds its column limit"
                )
            row = dict(mapping)
            if sqlite_column_types is not None:
                row = {
                    key: _sqlite_decode_custom_value(
                        value,
                        column_type=sqlite_column_types.get(key, ""),
                    )
                    for key, value in row.items()
                }
            remaining = limits.read_total_bytes - total_bytes
            estimated_bytes = _bounded_custom_value_bytes(
                row,
                limit=max(0, remaining),
            )
            if estimated_bytes > remaining:
                raise CustomTableLimitError(
                    "custom table select exceeds its hard byte limit"
                )
            total_bytes += estimated_bytes
            rows.append(row)
    finally:
        close = getattr(result, "close", None)
        if callable(close):
            close()
    return rows


def _custom_mutation_target_limit(
    limits: CustomTableLimits,
    *,
    fixed_parameters: int,
    operation: str,
) -> int:
    available = limits.max_bind_parameters - fixed_parameters
    if available <= 0:
        raise CustomTableLimitError(
            f"custom table {operation} exceeds its bind parameter limit"
        )
    return min(limits.mutation_rows, available)


def _custom_mutation_budget(
    limits: CustomTableLimits,
    *,
    fixed_parameters: int,
    operation: str,
    uow: CustomTableUnitOfWork | None,
) -> tuple[int, str]:
    target_limit = _custom_mutation_target_limit(
        limits,
        fixed_parameters=fixed_parameters,
        operation=operation,
    )
    overflow_limit = (
        "bind parameter limit"
        if target_limit < limits.mutation_rows
        else "hard row limit"
    )
    if uow is not None and uow.remaining_mutation_rows < target_limit:
        return uow.remaining_mutation_rows, "root transaction row limit"
    return target_limit, overflow_limit


def _locked_custom_row_ids(
    db: Session,
    *,
    table: str,
    condition: str,
    params: dict[str, Any],
    max_rows: int,
    overflow_limit: str = "hard row limit",
    lock_rows: bool = True,
) -> list[int]:
    selection_params = {**params, "_mutation_limit": max_rows + 1}
    statement = _custom_text(
        f'SELECT "id" FROM {_quote(table)}{condition} '
        'ORDER BY "id" LIMIT :_mutation_limit'
        + (" FOR UPDATE" if lock_rows else ""),
        selection_params,
    )
    values = db.execute(statement, selection_params).scalars().all()
    if len(values) > max_rows:
        raise CustomTableLimitError(
            f"custom table mutation exceeds its {overflow_limit}"
        )
    if (
        any(
            isinstance(value, bool)
            or not isinstance(value, int)
            or value <= 0
            for value in values
        )
        or len(set(values)) != len(values)
    ):
        raise CustomTablePersistenceError(
            "custom table mutation preflight returned invalid row identities"
        )
    return list(values)


def _mutate_custom_rows(
    db: Session,
    *,
    sql: str,
    params: dict[str, Any],
    target_ids: list[int],
    operation: str,
    max_bind_parameters: int,
) -> int:
    if not target_ids:
        return 0
    if len(params) - 1 + len(target_ids) > max_bind_parameters:
        raise CustomTableLimitError(
            f"custom table {operation} exceeds its bind parameter limit"
        )
    statement = _custom_text(
        sql,
        params,
        expanding=frozenset({"_target_ids"}),
    )
    returned = db.execute(statement, params).scalars().all()
    if (
        len(returned) != len(target_ids)
        or any(
            isinstance(value, bool)
            or not isinstance(value, int)
            or value <= 0
            for value in returned
        )
        or set(returned) != set(target_ids)
    ):
        raise CustomTablePersistenceError(
            f"custom table {operation} did not match its locked row set"
        )
    return len(returned)


def _where_clause(
    where: Mapping[str, Any] | None,
    *,
    required: bool = False,
    max_columns: int = DEFAULT_CUSTOM_TABLE_LIMITS.max_columns_per_row,
) -> tuple[str, dict[str, Any]]:
    """Build a parameterized AND conjunction from {column: value | (op, value)}.

    Update/delete require a non-empty condition so a script cannot touch a
    whole table by omission.
    """
    if not where:
        if required:
            raise CustomTableError("update/delete require a non-empty where condition")
        return "", {}
    if not isinstance(where, Mapping):
        raise TypeError("custom table where must be a mapping")
    if len(where) > max_columns:
        raise CustomTableLimitError("custom table where exceeds its column limit")
    parts: list[str] = []
    params: dict[str, Any] = {}
    seen: set[str] = set()
    for key, condition in where.items():
        column = _validate_column_name(key)
        if column in seen:
            raise CustomTableError("custom table where contains duplicate columns")
        seen.add(column)
        if isinstance(condition, (tuple, list)) and len(condition) == 2:
            op, value = condition
        else:
            op, value = "=", condition
        op = str(op).strip().lower()
        if op not in ALLOWED_WHERE_OPS:
            raise CustomTableError(f"unsupported where operator: {op!r}")
        if value is None:
            if op == "=":
                parts.append(f'{_quote(column)} IS NULL')
                continue
            if op == "!=":
                parts.append(f'{_quote(column)} IS NOT NULL')
                continue
            raise CustomTableError("NULL only supports '=' and '!=' where operators")
        params[f"w_{column}"] = value
        parts.append(f'{_quote(column)} {op.upper()} :w_{column}')
    return " WHERE " + " AND ".join(parts), params


def _authorize_ddl(db: Session, script_id: int) -> dict[str, object]:
    if current_trial_schema() is not None:
        return {"allowed": True, "mode": "trial_sandbox", "reason": "trial_sandbox"}
    enabled = os.environ.get(DDL_ENV_FLAG, "").strip().lower() in {"1", "true", "yes"}
    if not enabled:
        return {"allowed": False, "reason": "ddl_apply_disabled"}
    if not can_enable_real_ddl(db, script_id):
        return {"allowed": False, "reason": "ddl_gate_not_met"}
    return {"allowed": True, "mode": "production_gated", "reason": "production_gated"}


def _validate_table_name(name: str) -> str:
    table = safe_sql_identifier(str(name or "").strip())
    if len(table.encode("ascii")) > _POSTGRES_IDENTIFIER_MAX_BYTES:
        raise CustomTableError(f"custom table name too long: {table!r}")
    return table


def _custom_table_names(*, script_id: int, name: str) -> tuple[str, str]:
    if (
        isinstance(script_id, bool)
        or not isinstance(script_id, int)
        or script_id < 0
        or script_id > _MAX_SCRIPT_ID
    ):
        raise CustomTableError(
            "custom table script_id must be an integer between 0 and 2^63-1"
        )
    logical = _validate_table_name(name)
    physical = f"{_CUSTOM_TABLE_PREFIX}{script_id}_{logical}"
    physical_bytes = len(physical.encode("ascii"))
    if physical_bytes > _POSTGRES_IDENTIFIER_MAX_BYTES:
        available = (
            _POSTGRES_IDENTIFIER_MAX_BYTES
            - len(f"{_CUSTOM_TABLE_PREFIX}{script_id}_".encode("ascii"))
        )
        raise CustomTableError(
            f"custom table name too long for script {script_id}: {logical!r}; "
            f"maximum is {available} bytes"
        )
    return logical, physical


def _validate_columns(
    columns: Mapping[str, str] | Sequence[tuple[str, str]],
    *,
    max_columns: int,
) -> list[tuple[str, str]]:
    if isinstance(columns, (str, bytes, bytearray, memoryview)) or not isinstance(
        columns, (Mapping, Sequence)
    ):
        raise TypeError("custom table columns must be a mapping or sequence")
    if len(columns) > max_columns:
        raise CustomTableLimitError("custom table schema exceeds its column limit")
    items = columns.items() if isinstance(columns, Mapping) else columns
    defs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in items:
        column, logical_type = entry
        safe_column = _validate_column_name(column)
        if safe_column == "id":
            raise CustomTableError("column name 'id' is reserved for the primary key")
        if safe_column in seen:
            raise CustomTableError("custom table schema contains duplicate columns")
        sql_type = ALLOWED_COLUMN_TYPES.get(str(logical_type).strip().lower())
        if sql_type is None:
            allowed = ", ".join(sorted(ALLOWED_COLUMN_TYPES))
            raise CustomTableError(
                f"unsupported custom column type: {logical_type!r}; "
                f"use one of: {allowed}"
            )
        seen.add(safe_column)
        defs.append((safe_column, sql_type))
    if not defs:
        raise CustomTableError("custom table requires at least one column")
    return defs


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _custom_text(
    sql: str,
    params: Mapping[str, Any],
    *,
    expanding: frozenset[str] = frozenset(),
):
    statement = text(sql)
    typed = []
    for name, value in params.items():
        if name in expanding:
            typed.append(bindparam(name, expanding=True))
        elif isinstance(value, (Mapping, list, tuple)):
            typed.append(bindparam(name, type_=JSONB))
    return statement.bindparams(*typed) if typed else statement


def _validate_column_name(value: object) -> str:
    column = safe_sql_identifier(str(value).strip())
    if len(column) > 63:
        raise CustomTableError(f"custom table column name too long: {column!r}")
    return column


def _is_postgres(db: Session) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


def sqlite_evaluation_custom_tables_enabled() -> bool:
    """Return the explicit host-only SQLite evaluation compatibility switch."""

    return os.environ.get(SQLITE_EVALUATION_ENV_FLAG, "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _custom_table_backend(db: Session) -> str | None:
    bind = db.get_bind()
    dialect = str(getattr(getattr(bind, "dialect", None), "name", ""))
    if dialect == "postgresql":
        return "postgresql"
    if dialect == "sqlite" and sqlite_evaluation_custom_tables_enabled():
        return "sqlite_evaluation"
    return None
