import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from webarchiver.route_packages.trial_staging import (
    CORE_TRIAL_TABLES,
    RoutePackageTrialStaging,
    TrialExecutionContext,
)


class FakeDb:
    def __init__(
        self,
        *,
        fail_on_statement: str | None = None,
        failure: Exception | None = None,
        current_search_path: str = "public",
    ) -> None:
        self.executed: list[tuple[str, dict[str, object]]] = []
        self.fail_on_statement = fail_on_statement
        self.failure = failure or RuntimeError("db execute failed")
        self.current_search_path = current_search_path
        self.info: dict[str, object] = {}

    def execute(self, statement, params=None):
        sql = str(statement)
        self.executed.append((sql, dict(params or {})))
        if self.fail_on_statement and self.fail_on_statement in sql:
            raise self.failure
        if sql == "SELECT current_setting('search_path')":
            return FakeScalarResult(self.current_search_path)


class FakeScalarResult:
    def __init__(self, value: str) -> None:
        self.value = value

    def scalar_one(self) -> str:
        return self.value


def test_trial_schema_name_is_stable_and_safe() -> None:
    staging = RoutePackageTrialStaging()
    assert staging.schema_name(package_id=12, trial_run_id=34) == "trial_pkg_12_run_34"
    assert staging.promoted_schema_name(package_id=12, version=3) == "pkg_12_v3"
    assert staging.artifact_namespace(package_id=12, trial_run_id=34) == "trial-artifacts/12/34"


def test_create_trial_schema_creates_schema_and_core_table_clones() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.create_trial_schema(db, schema_name="trial_pkg_12_run_34")

    executed_sql = "\n".join(sql for sql, _params in db.executed)
    assert "CREATE SCHEMA IF NOT EXISTS trial_pkg_12_run_34" in executed_sql
    assert "INCLUDING DEFAULTS INCLUDING IDENTITY" in executed_sql
    assert "INCLUDING ALL" not in executed_sql
    for table_name in CORE_TRIAL_TABLES:
        assert f"CREATE TABLE IF NOT EXISTS trial_pkg_12_run_34.{table_name}" in executed_sql
        assert f"LIKE public.{table_name}" in executed_sql


def test_create_trial_schema_rebinds_primary_key_defaults_to_trial_sequences() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.create_trial_schema(db, schema_name="trial_pkg_12_run_34")

    executed_sql = "\n".join(sql for sql, _params in db.executed)
    for table_name in CORE_TRIAL_TABLES:
        sequence_name = f"{table_name}_id_seq"
        assert f"CREATE SEQUENCE IF NOT EXISTS trial_pkg_12_run_34.{sequence_name}" in executed_sql
        assert f"OWNED BY trial_pkg_12_run_34.{table_name}.id" in executed_sql
        assert f"ALTER TABLE trial_pkg_12_run_34.{table_name} ALTER COLUMN id SET DEFAULT" in executed_sql
        assert f"nextval('trial_pkg_12_run_34.{sequence_name}'::regclass)" in executed_sql
        assert f"nextval('public.{sequence_name}'::regclass)" not in executed_sql


def test_grant_trial_schema_access_emits_schema_table_sequence_and_default_privileges() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.grant_trial_schema_access(db, schema_name="trial_pkg_12_run_34", role_name="webarchiver_trial")

    assert db.executed == [
        ("GRANT USAGE, CREATE ON SCHEMA trial_pkg_12_run_34 TO webarchiver_trial", {}),
        (
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA trial_pkg_12_run_34 TO webarchiver_trial",
            {},
        ),
        (
            "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA trial_pkg_12_run_34 TO webarchiver_trial",
            {},
        ),
        (
            "ALTER DEFAULT PRIVILEGES IN SCHEMA trial_pkg_12_run_34 "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO webarchiver_trial",
            {},
        ),
        (
            "ALTER DEFAULT PRIVILEGES IN SCHEMA trial_pkg_12_run_34 "
            "GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO webarchiver_trial",
            {},
        ),
    ]


def test_grant_trial_schema_access_rejects_unsafe_role_name_before_sql_execution() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    with pytest.raises(ValueError, match="Unsafe SQL identifier"):
        staging.grant_trial_schema_access(db, schema_name="trial_pkg_12_run_34", role_name="webarchiver_trial;DROP")

    assert db.executed == []


def test_core_trial_tables_include_script_writable_platform_tables() -> None:
    assert "scheme_codes" in CORE_TRIAL_TABLES
    assert "request_method_codes" in CORE_TRIAL_TABLES
    assert "content_type_codes" in CORE_TRIAL_TABLES
    assert "script_trials" in CORE_TRIAL_TABLES


def test_trial_execution_context_sets_local_search_path_without_session_reset() -> None:
    db = FakeDb()
    context = TrialExecutionContext(db, schema_name="trial_pkg_12_run_34")

    with context:
        pass

    assert db.executed == [
        ("SELECT current_setting('search_path')", {}),
        ("SET LOCAL search_path TO trial_pkg_12_run_34", {}),
        ("SELECT set_config('search_path', :search_path, true)", {"search_path": "public"}),
    ]


def test_trial_execution_context_binds_schema_to_new_sessionlocal_sessions_without_autobegin(monkeypatch) -> None:
    from webarchiver.db import session as db_session

    created_sessions: list[FakeDb] = []

    def fake_session_factory():
        session = FakeDb()
        created_sessions.append(session)
        return session

    monkeypatch.setattr(db_session, "_SessionFactory", fake_session_factory, raising=False)
    service_db = FakeDb()

    with TrialExecutionContext(service_db, schema_name="trial_pkg_12_run_34"):
        script_db = db_session.SessionLocal()

    assert created_sessions == [script_db]
    assert script_db.info["webarchiver_trial_schema"] == "trial_pkg_12_run_34"
    assert script_db.executed == []

    outside_trial_session = db_session.SessionLocal()
    assert created_sessions == [script_db, outside_trial_session]
    assert outside_trial_session.executed == []


def test_trial_aware_session_applies_bound_schema_when_transaction_begins() -> None:
    from webarchiver.db import session as db_session

    script_db = FakeDb()
    script_db.info["webarchiver_trial_schema"] = "trial_pkg_12_run_34"
    connection = FakeDb()

    db_session._apply_trial_schema_after_transaction_begin(script_db, object(), connection)

    assert connection.executed == [
        ("SET LOCAL search_path TO trial_pkg_12_run_34", {}),
    ]


def test_trial_aware_session_rejects_unsafe_schema_name_before_sql_execution() -> None:
    from webarchiver.db import session as db_session

    script_db = FakeDb()
    script_db.info["webarchiver_trial_schema"] = "trial_pkg_1_run_1; DROP SCHEMA public"
    connection = FakeDb()

    with pytest.raises(ValueError, match="Unsafe SQL identifier"):
        db_session._apply_trial_schema_after_transaction_begin(script_db, object(), connection)

    assert connection.executed == []


def test_trial_sql_guard_blocks_explicit_public_schema_writes() -> None:
    from webarchiver.db import session as db_session

    token = db_session.bind_trial_schema("trial_pkg_12_run_34")
    try:
        with pytest.raises(ValueError, match="Trial execution cannot write to public schema"):
            db_session._block_public_schema_writes_during_trial(
                None,
                None,
                "INSERT INTO public.urls (original_url) VALUES ('https://example.com')",
                None,
                None,
                False,
            )
    finally:
        db_session.reset_trial_schema(token)


@pytest.mark.parametrize(
    "statement",
    [
        'INSERT INTO "public"."urls" (original_url) VALUES (\'https://example.com\')',
        "UPDATE public . urls SET last_error_kind = 'x'",
        'DELETE FROM "public" . "urls"',
    ],
)
def test_trial_sql_guard_blocks_quoted_or_spaced_public_schema_writes(statement: str) -> None:
    from webarchiver.db import session as db_session

    token = db_session.bind_trial_schema("trial_pkg_12_run_34")
    try:
        with pytest.raises(ValueError, match="Trial execution cannot write to public schema"):
            db_session._block_public_schema_writes_during_trial(None, None, statement, None, None, False)
    finally:
        db_session.reset_trial_schema(token)


def test_trial_sql_guard_allows_public_reads_and_trial_clone_statements() -> None:
    from webarchiver.db import session as db_session

    token = db_session.bind_trial_schema("trial_pkg_12_run_34")
    try:
        db_session._block_public_schema_writes_during_trial(None, None, "SELECT * FROM public.urls", None, None, False)
        db_session._block_public_schema_writes_during_trial(
            None,
            None,
            "CREATE TABLE trial_pkg_12_run_34.urls (LIKE public.urls INCLUDING DEFAULTS)",
            None,
            None,
            False,
        )
    finally:
        db_session.reset_trial_schema(token)


def test_trial_sql_guard_allows_public_writes_outside_trial_context() -> None:
    from webarchiver.db import session as db_session

    db_session._block_public_schema_writes_during_trial(
        None,
        None,
        "INSERT INTO public.urls (original_url) VALUES ('https://example.com')",
        None,
        None,
        False,
    )


def test_trial_role_can_write_trial_schema_but_not_public_schema_in_postgres() -> None:
    from uuid import uuid4

    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import SQLAlchemyError

    postgres_url = os.environ.get("WEBARCHIVER_TEST_POSTGRES_URL")
    if not postgres_url:
        pytest.skip("set WEBARCHIVER_TEST_POSTGRES_URL to run PostgreSQL trial role permission test")

    suffix = uuid4().hex[:12]
    role_name = f"wa_trial_{suffix}"
    schema_name = f"trial_pkg_1_run_{suffix}"
    password = f"trial_{suffix}_password"
    public_table = f"wa_trial_public_guard_{suffix}"
    admin_engine = create_engine(postgres_url, future=True)
    restricted_engine = None
    role_created = False
    try:
        with admin_engine.begin() as db:
            try:
                db.execute(text(f"CREATE ROLE {role_name} LOGIN PASSWORD :password"), {"password": password})
                role_created = True
            except SQLAlchemyError as exc:
                pytest.skip(f"WEBARCHIVER_TEST_POSTGRES_URL cannot create roles: {exc}")
            db.execute(text(f"CREATE TABLE public.{public_table} (id integer primary key)"))
            db.execute(text(f"REVOKE ALL ON TABLE public.{public_table} FROM PUBLIC"))
            db.execute(text(f"REVOKE ALL ON TABLE public.{public_table} FROM {role_name}"))
            db.execute(text(f"CREATE SCHEMA {schema_name}"))
            db.execute(text(f"CREATE TABLE {schema_name}.urls (id integer primary key)"))
            RoutePackageTrialStaging().grant_trial_schema_access(db, schema_name=schema_name, role_name=role_name)

        restricted_url = make_url(postgres_url).set(username=role_name, password=password)
        restricted_engine = create_engine(restricted_url, future=True)
        with pytest.raises(SQLAlchemyError):
            with restricted_engine.begin() as db:
                db.execute(text(f"INSERT INTO public.{public_table} (id) VALUES (1)"))
        with restricted_engine.begin() as db:
            db.execute(text(f"INSERT INTO {schema_name}.urls (id) VALUES (1)"))
    finally:
        if restricted_engine is not None:
            restricted_engine.dispose()
        with admin_engine.begin() as db:
            db.execute(text(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE"))
            db.execute(text(f"DROP TABLE IF EXISTS public.{public_table} CASCADE"))
            if role_created:
                db.execute(text(f"DROP ROLE IF EXISTS {role_name}"))
        admin_engine.dispose()


def test_trial_execution_context_preserves_original_exception_on_exit() -> None:
    db = FakeDb(
        fail_on_statement="SELECT set_config('search_path', :search_path, true)",
        failure=RuntimeError("cleanup failed"),
    )
    context = TrialExecutionContext(db, schema_name="trial_pkg_12_run_34")

    with pytest.raises(ValueError, match="boom"):
        with context:
            raise ValueError("boom")

    assert db.executed == [
        ("SELECT current_setting('search_path')", {}),
        ("SET LOCAL search_path TO trial_pkg_12_run_34", {}),
        ("SELECT set_config('search_path', :search_path, true)", {"search_path": "public"}),
    ]


def test_trial_execution_context_raises_cleanup_error_after_successful_body() -> None:
    db = FakeDb(
        fail_on_statement="SELECT set_config('search_path', :search_path, true)",
        failure=RuntimeError("cleanup failed"),
    )
    context = TrialExecutionContext(db, schema_name="trial_pkg_12_run_34")

    with pytest.raises(RuntimeError, match="cleanup failed"):
        with context:
            pass

    assert db.executed == [
        ("SELECT current_setting('search_path')", {}),
        ("SET LOCAL search_path TO trial_pkg_12_run_34", {}),
        ("SELECT set_config('search_path', :search_path, true)", {"search_path": "public"}),
    ]


def test_trial_execution_context_restores_search_path_in_postgres_transaction() -> None:
    postgres_url = os.environ.get("WEBARCHIVER_TEST_POSTGRES_URL")
    if not postgres_url:
        pytest.skip("set WEBARCHIVER_TEST_POSTGRES_URL to run PostgreSQL transaction test")

    engine = create_engine(postgres_url, future=True)
    try:
        with Session(engine) as db, db.begin():
            initial_search_path = db.execute(text("SELECT current_setting('search_path')")).scalar_one()

            with TrialExecutionContext(db, schema_name="trial_pkg_12_run_34"):
                in_context_search_path = db.execute(text("SELECT current_setting('search_path')")).scalar_one()

            restored_search_path = db.execute(text("SELECT current_setting('search_path')")).scalar_one()
    finally:
        engine.dispose()

    assert in_context_search_path == "trial_pkg_12_run_34"
    assert restored_search_path == initial_search_path


def test_promote_trial_schema_renames_schema() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.promote_schema(db, source_schema="trial_pkg_12_run_34", target_schema="pkg_12_v3")

    assert db.executed == [
        ("ALTER SCHEMA trial_pkg_12_run_34 RENAME TO pkg_12_v3", {}),
    ]


def test_reject_trial_schema_drops_schema() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.drop_schema(db, schema_name="trial_pkg_12_run_34")

    assert db.executed == [
        ("DROP SCHEMA IF EXISTS trial_pkg_12_run_34 CASCADE", {}),
    ]
