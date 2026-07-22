from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Mapping, Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session

from webarchiver.db.identifiers import safe_sql_identifier
from webarchiver.db.session import current_trial_schema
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


class CustomTableError(ValueError):
    pass


def ensure_custom_table(
    db: Session,
    *,
    script_id: int,
    name: str,
    columns: Mapping[str, str] | Sequence[tuple[str, str]],
) -> dict[str, object]:
    """Create a script-declared table (CREATE TABLE IF NOT EXISTS).

    Table names currently live in one global database namespace. ``script_id``
    gates production DDL but is not an ownership or isolation boundary for
    subsequent CRUD. Scripts may intentionally share a table (for example,
    when several domains use the same state schema); the table schema must
    then provide an appropriate domain/plan discriminator. Accidental
    name/schema collisions are not resolved by the platform.

    Authorization has two boundaries (see docs/g3 plan):
      - inside a trial sandbox (search_path bound to an isolated trial schema)
        the create is allowed unconditionally — the sandbox is the safety
        boundary and public-schema writes are already blocked;
      - in production it requires the post-review DDL gate (can_enable_real_ddl)
        plus an explicit env flag, mirroring apply_autonomy_resources.

    DDL only runs on PostgreSQL; on any other dialect (e.g. the sqlite unit
    suite) it is a no-op that reports status "skipped".
    """
    plan = preview_custom_table_ddl(name=name, columns=columns)
    payload: dict[str, object] = {
        "profile": "site-ai-script-custom-table-ddl-v1",
        "table": plan["table"],
        "columns": plan["columns"],
        "migration_id": plan["migration_id"],
        "sql_preview": plan["sql_preview"],
    }
    if not _is_postgres(db):
        return {**payload, "status": "skipped", "reason": "postgresql_required"}
    auth = _authorize_ddl(db, script_id)
    if not auth["allowed"]:
        return {**payload, "status": "skipped", "reason": auth["reason"]}
    ddl = str(plan["sql_preview"])
    db.execute(text(ddl))
    return {**payload, "status": "applied", "mode": auth["mode"], "ddl": ddl}


def preview_custom_table_ddl(
    *,
    name: str,
    columns: Mapping[str, str] | Sequence[tuple[str, str]],
) -> dict[str, object]:
    table = _validate_table_name(name)
    column_defs = _validate_columns(columns)
    column_sql = ", ".join(f'{_quote(column)} {sql_type}' for column, sql_type in column_defs)
    ddl = f'CREATE TABLE IF NOT EXISTS {_quote(table)} (id BIGSERIAL PRIMARY KEY, {column_sql})'
    canonical = {
        "profile": "site-ai-script-custom-table-ddl-plan-v1",
        "table": table,
        "columns": column_defs,
        "sql": ddl,
    }
    digest = hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return {
        "profile": "site-ai-script-custom-table-ddl-plan-v1",
        "migration_id": f"custom-table:{digest[:24]}",
        "table": table,
        "columns": [column for column, _type in column_defs],
        "sql_preview": ddl,
        "hash": f"sha256:{digest}",
    }


def write_custom_rows(
    db: Session,
    *,
    script_id: int,
    name: str,
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, object]:
    table = _validate_table_name(name)
    payload: dict[str, object] = {
        "profile": "site-ai-script-custom-table-write-v1",
        "table": table,
        "row_count": len(rows),
    }
    if not _is_postgres(db):
        return {**payload, "status": "skipped", "reason": "postgresql_required"}
    written = 0
    for row in rows:
        if not isinstance(row, Mapping) or not row:
            continue
        columns = [safe_sql_identifier(str(key)) for key in row.keys()]
        column_sql = ", ".join(_quote(column) for column in columns)
        placeholders = ", ".join(f":{column}" for column in columns)
        params = {column: value for column, value in zip(columns, row.values())}
        db.execute(text(f'INSERT INTO {_quote(table)} ({column_sql}) VALUES ({placeholders})'), params)
        written += 1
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
) -> list[dict[str, Any]]:
    table = _validate_table_name(name)
    if not _is_postgres(db):
        return []
    condition, params = _where_clause(where)
    sql = f'SELECT * FROM {_quote(table)}{condition}'
    if order_by is not None:
        direction = " DESC" if descending else ""
        sql += f' ORDER BY {_quote(safe_sql_identifier(str(order_by)))}{direction}'
    if limit is not None:
        params["_limit"] = max(0, int(limit))
        sql += " LIMIT :_limit"
    result = db.execute(text(sql), params)
    return [dict(row) for row in result.mappings()]


def update_custom_rows(
    db: Session,
    *,
    script_id: int,
    name: str,
    values: Mapping[str, Any],
    where: Mapping[str, Any],
) -> dict[str, object]:
    table = _validate_table_name(name)
    if not isinstance(values, Mapping) or not values:
        raise CustomTableError("update requires at least one column value")
    assignments: list[str] = []
    params: dict[str, Any] = {}
    for key, value in values.items():
        column = safe_sql_identifier(str(key))
        if column == "id":
            raise CustomTableError("column 'id' cannot be updated")
        params[f"set_{column}"] = value
        assignments.append(f'{_quote(column)} = :set_{column}')
    condition, where_params = _where_clause(where, required=True)
    params.update(where_params)
    payload: dict[str, object] = {
        "profile": "site-ai-script-custom-table-update-v1",
        "table": table,
    }
    if not _is_postgres(db):
        return {**payload, "status": "skipped", "reason": "postgresql_required"}
    result = db.execute(
        text(f'UPDATE {_quote(table)} SET {", ".join(assignments)}{condition}'), params
    )
    return {**payload, "status": "updated", "updated": result.rowcount}


def delete_custom_rows(
    db: Session,
    *,
    script_id: int,
    name: str,
    where: Mapping[str, Any],
) -> dict[str, object]:
    table = _validate_table_name(name)
    condition, params = _where_clause(where, required=True)
    payload: dict[str, object] = {
        "profile": "site-ai-script-custom-table-delete-v1",
        "table": table,
    }
    if not _is_postgres(db):
        return {**payload, "status": "skipped", "reason": "postgresql_required"}
    result = db.execute(text(f'DELETE FROM {_quote(table)}{condition}'), params)
    return {**payload, "status": "deleted", "deleted": result.rowcount}


def _where_clause(
    where: Mapping[str, Any] | None,
    *,
    required: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Build a parameterized AND conjunction from {column: value | (op, value)}.

    Update/delete require a non-empty condition so a script cannot touch a
    whole table by omission.
    """
    if not where:
        if required:
            raise CustomTableError("update/delete require a non-empty where condition")
        return "", {}
    parts: list[str] = []
    params: dict[str, Any] = {}
    for key, condition in where.items():
        column = safe_sql_identifier(str(key))
        if isinstance(condition, (tuple, list)) and len(condition) == 2:
            op, value = condition
        else:
            op, value = "=", condition
        op = str(op).strip().lower()
        if op not in ALLOWED_WHERE_OPS:
            raise CustomTableError(f"unsupported where operator: {op!r}")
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
    if len(table) > 63:
        raise CustomTableError(f"custom table name too long: {table!r}")
    return table


def _validate_columns(columns: Mapping[str, str] | Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    items = columns.items() if isinstance(columns, Mapping) else columns
    defs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in items:
        column, logical_type = entry
        safe_column = safe_sql_identifier(str(column).strip())
        if safe_column == "id":
            raise CustomTableError("column name 'id' is reserved for the primary key")
        if safe_column in seen:
            continue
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


def _is_postgres(db: Session) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"
