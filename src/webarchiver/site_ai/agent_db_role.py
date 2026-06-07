"""The ``site_ai_agent`` database role: read-all + temp-tables, never write existing.

This is the design-time DB capability handed to the CLI agent. The grants are the
hard boundary (Postgres-enforced): the role may ``SELECT`` every table and create
session-private ``TEMPORARY`` tables to experiment, but holds no
INSERT/UPDATE/DELETE on existing tables and no ``CREATE`` on real schemas, so it
can neither mutate production rows nor leave permanent objects behind. Temp tables
are dropped automatically when the connection closes.

DDL only runs on PostgreSQL; on any other dialect (e.g. the sqlite unit suite) the
apply functions are a no-op that report status ``skipped``.
"""

from __future__ import annotations

from typing import Iterable

from sqlalchemy import text
from sqlalchemy.orm import Session

from webarchiver.db.identifiers import safe_sql_identifier

DEFAULT_AGENT_ROLE_NAME = "site_ai_agent"
DEFAULT_STATEMENT_TIMEOUT_MS = 30_000
DEFAULT_CONNECTION_LIMIT = 4


def create_login_role_statement(
    *,
    role_name: str,
    password: str,
    connection_limit: int = DEFAULT_CONNECTION_LIMIT,
) -> str:
    """Admin-only: create the login role itself (run once, by a privileged role)."""
    role = safe_sql_identifier(role_name)
    escaped = password.replace("'", "''")
    return (
        f"CREATE ROLE {role} LOGIN PASSWORD '{escaped}' "
        f"NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT CONNECTION LIMIT {int(connection_limit)}"
    )


def agent_role_grant_statements(
    *,
    role_name: str = DEFAULT_AGENT_ROLE_NAME,
    database: str,
    schema: str = "public",
    statement_timeout_ms: int = DEFAULT_STATEMENT_TIMEOUT_MS,
    connection_limit: int = DEFAULT_CONNECTION_LIMIT,
) -> list[str]:
    """Idempotent grants that define the role's read-all + temp-only capability."""
    role = safe_sql_identifier(role_name)
    db_name = safe_sql_identifier(database)
    schema_name = safe_sql_identifier(schema)
    return [
        f"GRANT USAGE ON SCHEMA {schema_name} TO {role}",
        f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema_name} TO {role}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema_name} GRANT SELECT ON TABLES TO {role}",
        f"GRANT TEMPORARY ON DATABASE {db_name} TO {role}",
        # Hard denials: no permanent objects, and (paired with never granting
        # INSERT/UPDATE/DELETE) no writes to any existing table.
        f"REVOKE CREATE ON SCHEMA {schema_name} FROM {role}",
        # Hardening (§6): statement timeout + connection limit.
        f"ALTER ROLE {role} SET statement_timeout = {int(statement_timeout_ms)}",
        f"ALTER ROLE {role} CONNECTION LIMIT {int(connection_limit)}",
    ]


def ensure_site_ai_agent_grants(
    db: Session,
    *,
    role_name: str = DEFAULT_AGENT_ROLE_NAME,
    database: str,
    schema: str = "public",
    statement_timeout_ms: int = DEFAULT_STATEMENT_TIMEOUT_MS,
    connection_limit: int = DEFAULT_CONNECTION_LIMIT,
) -> dict[str, object]:
    payload: dict[str, object] = {"profile": "site-ai-agent-db-role-v1", "role": role_name, "database": database}
    if not _is_postgres(db):
        return {**payload, "status": "skipped", "reason": "postgresql_required"}
    statements = agent_role_grant_statements(
        role_name=role_name,
        database=database,
        schema=schema,
        statement_timeout_ms=statement_timeout_ms,
        connection_limit=connection_limit,
    )
    _execute(db, statements)
    return {**payload, "status": "granted", "statement_count": len(statements)}


def _execute(db: Session, statements: Iterable[str]) -> None:
    for statement in statements:
        db.execute(text(statement))


def _is_postgres(db: Session) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"
