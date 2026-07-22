import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript
from webarchiver.db.session import Base, bind_trial_schema, reset_trial_schema
from webarchiver.script_runtime.custom_tables import (
    CustomTableError,
    _authorize_ddl,
    _where_clause,
    delete_custom_rows,
    ensure_custom_table,
    preview_custom_table_ddl,
    select_custom_rows,
    update_custom_rows,
    write_custom_rows,
)


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_ensure_custom_table_skipped_on_non_postgres(db) -> None:
    result = ensure_custom_table(db, script_id=1, name="my_table", columns={"title": "text", "score": "int"})
    assert result["status"] == "skipped"
    assert result["reason"] == "postgresql_required"
    assert result["table"] == "my_table"
    assert result["columns"] == ["title", "score"]
    assert result["migration_id"].startswith("custom-table:")
    assert result["sql_preview"] == 'CREATE TABLE IF NOT EXISTS "my_table" (id BIGSERIAL PRIMARY KEY, "title" TEXT, "score" BIGINT)'


def test_preview_custom_table_ddl_returns_stable_migration_plan() -> None:
    first = preview_custom_table_ddl(name="records", columns=[("title", "text"), ("score", "int")])
    second = preview_custom_table_ddl(name="records", columns=[("title", "text"), ("score", "int")])

    assert first == second
    assert first["profile"] == "site-ai-script-custom-table-ddl-plan-v1"
    assert first["migration_id"].startswith("custom-table:")
    assert first["hash"].startswith("sha256:")
    assert first["sql_preview"] == 'CREATE TABLE IF NOT EXISTS "records" (id BIGSERIAL PRIMARY KEY, "title" TEXT, "score" BIGINT)'


def test_write_custom_rows_skipped_on_non_postgres(db) -> None:
    result = write_custom_rows(db, script_id=1, name="my_table", rows=[{"title": "x"}])
    assert result["status"] == "skipped"
    assert result["reason"] == "postgresql_required"


def test_select_custom_rows_empty_on_non_postgres(db) -> None:
    assert select_custom_rows(db, script_id=1, name="my_table") == []


def test_update_and_delete_skipped_on_non_postgres(db) -> None:
    updated = update_custom_rows(
        db, script_id=1, name="my_table", values={"title": "y"}, where={"id": 1}
    )
    deleted = delete_custom_rows(db, script_id=1, name="my_table", where={"id": 1})
    assert updated["status"] == "skipped"
    assert deleted["status"] == "skipped"


def test_where_clause_builds_parameterized_conjunction() -> None:
    condition, params = _where_clause({"status": "new", "score": (">=", 5)})
    assert condition == ' WHERE "status" = :w_status AND "score" >= :w_score'
    assert params == {"w_status": "new", "w_score": 5}


def test_where_clause_accepts_list_conditions() -> None:
    condition, params = _where_clause({"title": ["like", "%kw%"]})
    assert condition == ' WHERE "title" LIKE :w_title'
    assert params == {"w_title": "%kw%"}


def test_where_clause_rejects_unsupported_operator() -> None:
    with pytest.raises(CustomTableError):
        _where_clause({"status": ("in", [1, 2])})


def test_where_clause_rejects_unsafe_column() -> None:
    with pytest.raises(ValueError):
        _where_clause({"a; drop table x": 1})


def test_update_requires_where_condition(db) -> None:
    with pytest.raises(CustomTableError):
        update_custom_rows(db, script_id=1, name="t", values={"a": 1}, where={})


def test_update_rejects_id_assignment(db) -> None:
    with pytest.raises(CustomTableError):
        update_custom_rows(db, script_id=1, name="t", values={"id": 9}, where={"a": 1})


def test_update_requires_values(db) -> None:
    with pytest.raises(CustomTableError):
        update_custom_rows(db, script_id=1, name="t", values={}, where={"a": 1})


def test_delete_requires_where_condition(db) -> None:
    with pytest.raises(CustomTableError):
        delete_custom_rows(db, script_id=1, name="t", where={})


def test_validation_rejects_unsafe_table_name(db) -> None:
    with pytest.raises(ValueError):
        ensure_custom_table(db, script_id=1, name="bad-name; drop table", columns={"a": "text"})


def test_validation_rejects_unknown_column_type(db) -> None:
    with pytest.raises(CustomTableError, match="use one of:.*integer"):
        ensure_custom_table(db, script_id=1, name="t", columns={"a": "blob"})


def test_validation_rejects_reserved_id_column(db) -> None:
    with pytest.raises(CustomTableError):
        ensure_custom_table(db, script_id=1, name="t", columns={"id": "int"})


def test_validation_requires_at_least_one_column(db) -> None:
    with pytest.raises(CustomTableError):
        ensure_custom_table(db, script_id=1, name="t", columns={})


def test_validation_accepts_common_sql_type_aliases(db) -> None:
    result = ensure_custom_table(
        db,
        script_id=1,
        name="t",
        columns={
            "count": "INTEGER",
            "enabled": "BOOLEAN",
            "payload": "JSONB",
        },
    )
    assert result["status"] == "skipped"
    assert result["columns"] == ["count", "enabled", "payload"]
    assert result["sql_preview"] == (
        'CREATE TABLE IF NOT EXISTS "t" (id BIGSERIAL PRIMARY KEY, '
        '"count" BIGINT, "enabled" BOOLEAN, "payload" JSONB)'
    )
    assert result["migration_id"] == preview_custom_table_ddl(
        name="t",
        columns={"count": "int", "enabled": "bool", "payload": "json"},
    )["migration_id"]


def test_authorize_trial_sandbox_allows_without_production_gate(db) -> None:
    token = bind_trial_schema("trial_pkg_1_run_1")
    try:
        auth = _authorize_ddl(db, 1)
    finally:
        reset_trial_schema(token)
    assert auth["allowed"] is True
    assert auth["mode"] == "trial_sandbox"


def test_authorize_production_blocked_without_env_flag(db, monkeypatch) -> None:
    monkeypatch.delenv("WEBARCHIVER_SITE_AI_APPLY_SCRIPT_DDL", raising=False)
    auth = _authorize_ddl(db, 1)
    assert auth["allowed"] is False
    assert auth["reason"] == "ddl_apply_disabled"


def test_authorize_production_blocked_when_review_gate_not_met(db, monkeypatch) -> None:
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_APPLY_SCRIPT_DDL", "1")
    script = CrawlerScript(script_path="/tmp/custom_table_script.py", status=ScriptStatus.TRIAL, is_active=False)
    db.add(script)
    db.commit()
    auth = _authorize_ddl(db, script.id)
    assert auth["allowed"] is False
    assert auth["reason"] == "ddl_gate_not_met"


# -- WS8: trial search_path is re-pinned from the ContextVar (survives intra-trial commit) --
def test_after_begin_repins_search_path_from_contextvar() -> None:
    from types import SimpleNamespace

    from webarchiver.db import session as session_mod

    executed: list[str] = []

    class _FakeConn:
        def execute(self, statement) -> None:
            executed.append(str(statement))

    fake_session = SimpleNamespace(info={})  # info unset -> must fall back to the ContextVar
    token = bind_trial_schema("trial_pkg_1_run_2")
    try:
        session_mod._apply_trial_schema_after_transaction_begin(fake_session, None, _FakeConn())
    finally:
        reset_trial_schema(token)

    assert any("trial_pkg_1_run_2" in sql and "search_path" in sql for sql in executed)


def test_after_begin_is_noop_without_trial_context() -> None:
    from types import SimpleNamespace

    from webarchiver.db import session as session_mod

    executed: list[str] = []

    class _FakeConn:
        def execute(self, statement) -> None:
            executed.append(str(statement))

    session_mod._apply_trial_schema_after_transaction_begin(SimpleNamespace(info={}), None, _FakeConn())
    assert executed == []
