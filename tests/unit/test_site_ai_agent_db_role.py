from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from webarchiver.site_ai.agent_db_role import (
    DEFAULT_AGENT_ROLE_NAME,
    agent_role_grant_statements,
    create_login_role_statement,
    ensure_site_ai_agent_grants,
)


def test_grant_statements_allow_read_and_temp_but_no_writes() -> None:
    statements = agent_role_grant_statements(database="webarchiver")
    joined = "\n".join(statements)

    assert f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {DEFAULT_AGENT_ROLE_NAME}" in joined
    assert "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES" in joined
    assert "GRANT TEMPORARY ON DATABASE webarchiver" in joined
    assert "REVOKE CREATE ON SCHEMA public" in joined
    assert "statement_timeout" in joined
    assert f"ALTER ROLE {DEFAULT_AGENT_ROLE_NAME} CONNECTION LIMIT" in joined
    # The whole point: the role can never write or alter existing tables.
    for forbidden in ("INSERT", "UPDATE", "DELETE", "GRANT CREATE", "GRANT ALL"):
        assert forbidden not in joined


def test_create_login_role_statement_is_least_privilege() -> None:
    statement = create_login_role_statement(role_name="site_ai_agent", password="s3cret")
    assert statement.startswith("CREATE ROLE site_ai_agent LOGIN PASSWORD 's3cret'")
    assert "NOSUPERUSER" in statement and "NOCREATEDB" in statement and "NOCREATEROLE" in statement
    assert "CONNECTION LIMIT" in statement


def test_grant_statements_reject_unsafe_identifiers() -> None:
    with pytest.raises(ValueError):
        agent_role_grant_statements(role_name="evil; DROP TABLE urls;--", database="webarchiver")


def test_ensure_grants_is_noop_on_non_postgres() -> None:
    engine = create_engine("sqlite://")
    with Session(engine) as db:
        result = ensure_site_ai_agent_grants(db, database="webarchiver")
    assert result["status"] == "skipped"
    assert result["reason"] == "postgresql_required"
