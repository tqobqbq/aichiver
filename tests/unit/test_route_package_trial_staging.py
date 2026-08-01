import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from webarchiver.route_packages.trial_staging import (
    CORE_TRIAL_TABLES,
    RoutePackageTrialStaging,
    TrialExecutionContext,
    TrialSessionSettlementError,
)


def _postgres_string_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _trial_foreign_key_sql(
    constraint: str,
    table: str,
    local_columns: str,
    target: str,
) -> str:
    return (
        "DO $webarchiver$\n"
        "BEGIN\n"
        "    IF NOT EXISTS (\n"
        "        SELECT 1 FROM pg_constraint\n"
        f"        WHERE conname = '{constraint}'\n"
        f"          AND conrelid = '{table}'::regclass\n"
        "    ) THEN\n"
        f"        ALTER TABLE {table} ADD CONSTRAINT {constraint} "
        f"FOREIGN KEY {local_columns} REFERENCES {target};\n"
        "    END IF;\n"
        "END;\n"
        "$webarchiver$"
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
        self.lifecycle: list[str] = []

    def execute(self, statement, params=None):
        sql = str(statement)
        self.executed.append((sql, dict(params or {})))
        if self.fail_on_statement and self.fail_on_statement in sql:
            raise self.failure
        if sql == "SELECT current_setting('search_path')":
            return FakeScalarResult(self.current_search_path)

    def commit(self) -> None:
        self.lifecycle.append("commit")

    def rollback(self) -> None:
        self.lifecycle.append("rollback")

    def close(self) -> None:
        self.lifecycle.append("close")


class FakeScalarResult:
    def __init__(self, value: str) -> None:
        self.value = value

    def scalar_one(self) -> str:
        return self.value


def test_trial_schema_name_is_stable_and_safe() -> None:
    staging = RoutePackageTrialStaging()
    assert staging.schema_name(package_id=12, trial_run_id=34) == "trial_pkg_12_run_34"
    assert staging.artifact_namespace(package_id=12, trial_run_id=34) == "trial-artifacts/12/34"


def test_create_trial_schema_creates_schema_and_core_table_clones() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.create_trial_schema(db, schema_name="trial_pkg_12_run_34")

    executed_sql = "\n".join(sql for sql, _params in db.executed)
    assert db.executed[0] == (
        "CREATE SCHEMA IF NOT EXISTS trial_pkg_12_run_34",
        {},
    )
    assert (
        "INCLUDING DEFAULTS INCLUDING IDENTITY INCLUDING CONSTRAINTS INCLUDING INDEXES"
        in executed_sql
    )
    assert "INCLUDING ALL" not in executed_sql
    clone_statements = [
        statement
        for statement in db.executed
        if statement[0].startswith("CREATE TABLE IF NOT EXISTS ")
    ]
    assert clone_statements == [
        (
            f"CREATE TABLE IF NOT EXISTS trial_pkg_12_run_34.{table_name} "
            f"(LIKE public.{table_name} INCLUDING DEFAULTS INCLUDING IDENTITY "
            "INCLUDING CONSTRAINTS INCLUDING INDEXES)",
            {},
        )
        for table_name in CORE_TRIAL_TABLES
    ]
    for table_name in CORE_TRIAL_TABLES:
        assert f"CREATE TABLE IF NOT EXISTS trial_pkg_12_run_34.{table_name}" in executed_sql
        assert f"LIKE public.{table_name}" in executed_sql


def test_create_trial_schema_adds_all_idempotent_clone_foreign_keys() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.create_trial_schema(db, schema_name="trial_pkg_12_run_34")

    executed_sql = "\n".join(sql for sql, _params in db.executed)
    expected_constraints = {
        "fk_trial_artifacts_file": (
            "trial_pkg_12_run_34.artifacts",
            "(file_id)",
            "trial_pkg_12_run_34.artifact_files (id)",
        ),
        "fk_trial_full_domains_apex_domain": (
            "trial_pkg_12_run_34.full_domains",
            "(apex_domain_id)",
            "trial_pkg_12_run_34.apex_domains (id)",
        ),
        "fk_trial_script_trials_script": (
            "trial_pkg_12_run_34.script_trials",
            "(script_id)",
            "public.crawler_scripts (id)",
        ),
        "fk_trial_request_bodies_artifact": (
            "trial_pkg_12_run_34.request_bodies",
            "(artifact_id)",
            "trial_pkg_12_run_34.artifacts (id)",
        ),
        "fk_trial_request_bodies_content_type": (
            "trial_pkg_12_run_34.request_bodies",
            "(request_content_type_code)",
            "trial_pkg_12_run_34.content_type_codes (id)",
        ),
        "fk_trial_get_urls_full_domain": (
            "trial_pkg_12_run_34.get_urls",
            "(full_domain_id)",
            "trial_pkg_12_run_34.full_domains (id)",
        ),
        "fk_trial_get_urls_scheme_code": (
            "trial_pkg_12_run_34.get_urls",
            "(scheme_code)",
            "trial_pkg_12_run_34.scheme_codes (id)",
        ),
        "fk_trial_post_urls_full_domain": (
            "trial_pkg_12_run_34.post_urls",
            "(full_domain_id)",
            "trial_pkg_12_run_34.full_domains (id)",
        ),
        "fk_trial_post_urls_scheme_code": (
            "trial_pkg_12_run_34.post_urls",
            "(scheme_code)",
            "trial_pkg_12_run_34.scheme_codes (id)",
        ),
        "fk_trial_post_urls_content_type": (
            "trial_pkg_12_run_34.post_urls",
            "(request_content_type_code)",
            "trial_pkg_12_run_34.content_type_codes (id)",
        ),
        "fk_trial_get_captures_url": (
            "trial_pkg_12_run_34.get_captures",
            "(url_id)",
            "trial_pkg_12_run_34.get_urls (id)",
        ),
        "fk_trial_get_captures_script": (
            "trial_pkg_12_run_34.get_captures",
            "(script_id)",
            "public.crawler_scripts (id)",
        ),
        "fk_trial_get_captures_artifact": (
            "trial_pkg_12_run_34.get_captures",
            "(artifact_id)",
            "trial_pkg_12_run_34.artifacts (id)",
        ),
        "fk_trial_get_captures_proxy_endpoint": (
            "trial_pkg_12_run_34.get_captures",
            "(proxy_endpoint_id)",
            "public.proxy_endpoints (id)",
        ),
        "fk_trial_get_captures_content_type": (
            "trial_pkg_12_run_34.get_captures",
            "(content_type_code)",
            "trial_pkg_12_run_34.content_type_codes (id)",
        ),
        "fk_trial_post_captures_url": (
            "trial_pkg_12_run_34.post_captures",
            "(url_id)",
            "trial_pkg_12_run_34.post_urls (id)",
        ),
        "fk_trial_post_captures_script": (
            "trial_pkg_12_run_34.post_captures",
            "(script_id)",
            "public.crawler_scripts (id)",
        ),
        "fk_trial_post_captures_request_body": (
            "trial_pkg_12_run_34.post_captures",
            "(request_body_id)",
            "trial_pkg_12_run_34.request_bodies (id)",
        ),
        "fk_trial_post_captures_response_artifact": (
            "trial_pkg_12_run_34.post_captures",
            "(response_artifact_id)",
            "trial_pkg_12_run_34.artifacts (id)",
        ),
        "fk_trial_post_captures_proxy_endpoint": (
            "trial_pkg_12_run_34.post_captures",
            "(proxy_endpoint_id)",
            "public.proxy_endpoints (id)",
        ),
        "fk_trial_post_captures_content_type": (
            "trial_pkg_12_run_34.post_captures",
            "(content_type_code)",
            "trial_pkg_12_run_34.content_type_codes (id)",
        ),
        "fk_trial_site_ai_records_apex": (
            "trial_pkg_12_run_34.site_ai_record_views",
            "(apex_domain_id)",
            "public.apex_domains (id)",
        ),
        "fk_trial_site_ai_records_package": (
            "trial_pkg_12_run_34.site_ai_record_views",
            "(site_package_id)",
            "public.site_ai_packages (id)",
        ),
        "fk_trial_site_ai_records_script": (
            "trial_pkg_12_run_34.site_ai_record_views",
            "(script_id)",
            "public.crawler_scripts (id)",
        ),
    }
    for constraint, (table, local_columns, target) in expected_constraints.items():
        assert f"conname = '{constraint}'" in executed_sql
        assert f"conrelid = '{table}'::regclass" in executed_sql
        assert f"ALTER TABLE {table} ADD CONSTRAINT {constraint}" in executed_sql
        assert f"FOREIGN KEY {local_columns} REFERENCES {target}" in executed_sql
    foreign_key_statements = [
        statement
        for statement in db.executed
        if "ADD CONSTRAINT fk_trial_" in statement[0]
    ]
    assert foreign_key_statements == [
        (
            _trial_foreign_key_sql(constraint, table, local_columns, target),
            {},
        )
        for constraint, (table, local_columns, target) in expected_constraints.items()
    ]
    assert executed_sql.count("IF NOT EXISTS") >= len(expected_constraints) + 1
    assert "REFERENCES trial_pkg_12_run_34.crawler_scripts" not in executed_sql
    assert "REFERENCES trial_pkg_12_run_34.proxy_endpoints" not in executed_sql
    assert "ON DELETE" not in executed_sql
    assert "ON UPDATE" not in executed_sql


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
        ("GRANT USAGE ON SCHEMA public TO webarchiver_trial", {}),
        (
            "GRANT SELECT, INSERT, UPDATE ON TABLE "
            "public.apex_rate_limit_windows TO webarchiver_trial",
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
    assert CORE_TRIAL_TABLES == (
        "scheme_codes",
        "content_type_codes",
        "apex_domains",
        "full_domains",
        "script_trials",
        "artifact_files",
        "artifacts",
        "request_bodies",
        "get_urls",
        "post_urls",
        "get_captures",
        "post_captures",
        "site_ai_record_views",
    )


def test_trial_execution_context_uses_isolated_session_and_commits_success() -> None:
    caller_db = FakeDb()
    trial_db = FakeDb()
    context = TrialExecutionContext(
        caller_db,
        schema_name="trial_pkg_12_run_34",
        trial_session_factory=lambda db: trial_db if db is caller_db else None,
    )

    with context as execution_db:
        assert execution_db is trial_db

    assert caller_db.executed == []
    assert trial_db.info["webarchiver_trial_schema"] == "trial_pkg_12_run_34"
    assert trial_db.lifecycle == ["commit", "close"]


def test_trial_execution_context_resets_schema_after_setup_and_close_failures(
    monkeypatch,
) -> None:
    from webarchiver.db.session import current_trial_schema
    from webarchiver.route_packages import trial_staging

    caller_db = FakeDb()
    trial_db = FakeDb()
    setup_error = RuntimeError("setup failed")
    close_error = RuntimeError("close failed")

    def fail_setup(*_args) -> None:
        raise setup_error

    def fail_close() -> None:
        trial_db.lifecycle.append("close")
        raise close_error

    monkeypatch.setattr(trial_staging, "configure_trial_session", fail_setup)
    trial_db.close = fail_close
    context = TrialExecutionContext(
        caller_db,
        schema_name="trial_pkg_12_run_34",
        trial_session_factory=lambda _db: trial_db,
    )

    with pytest.raises(
        ExceptionGroup,
        match="isolated trial setup and session settlement both failed",
    ) as exc_info:
        with context:
            pass

    assert trial_db.lifecycle == ["close"]
    assert current_trial_schema() is None
    assert exc_info.value.exceptions[0] is setup_error
    settlement_error = exc_info.value.exceptions[1]
    assert isinstance(settlement_error, TrialSessionSettlementError)
    assert settlement_error.operation == "close"
    assert settlement_error.settlement_cause is close_error


def test_trial_execution_context_binds_schema_to_new_sessionlocal_sessions_without_autobegin(monkeypatch) -> None:
    from webarchiver.db import session as db_session

    created_sessions: list[FakeDb] = []

    def fake_session_factory():
        session = FakeDb()
        created_sessions.append(session)
        return session

    monkeypatch.setattr(db_session, "_SessionFactory", fake_session_factory, raising=False)
    service_db = FakeDb()
    trial_db = FakeDb()

    with TrialExecutionContext(
        service_db,
        schema_name="trial_pkg_12_run_34",
        trial_session_factory=lambda _db: trial_db,
    ):
        script_db = db_session.SessionLocal()

    assert created_sessions == [script_db]
    assert script_db.info["webarchiver_trial_schema"] == "trial_pkg_12_run_34"
    assert script_db.executed == []

    outside_trial_session = db_session.SessionLocal()
    assert created_sessions == [script_db, outside_trial_session]
    assert outside_trial_session.executed == []
    assert trial_db.lifecycle == ["commit", "close"]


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


def test_trial_sql_guard_narrowly_authorizes_platform_limiter_upsert() -> None:
    from webarchiver.db import session as db_session

    token = db_session.bind_trial_schema("trial_pkg_12_run_34")
    try:
        with db_session.authorize_global_rate_limit_write():
            db_session._block_public_schema_writes_during_trial(
                None,
                None,
                "INSERT INTO public.apex_rate_limit_windows "
                "(apex_hostname, duration_ns) VALUES ('example.com', 1) "
                "ON CONFLICT (apex_hostname, duration_ns) DO UPDATE SET used_cost = 1",
                None,
                None,
                False,
            )
            with pytest.raises(
                ValueError,
                match="Trial execution cannot write to public schema",
            ):
                db_session._block_public_schema_writes_during_trial(
                    None,
                    None,
                    "INSERT INTO public.urls (original_url) "
                    "VALUES ('https://example.com')",
                    None,
                    None,
                    False,
                )
            with pytest.raises(
                ValueError,
                match="Trial execution cannot write to public schema",
            ):
                db_session._block_public_schema_writes_during_trial(
                    None,
                    None,
                    "INSERT INTO public.apex_rate_limit_windows "
                    "(apex_hostname, duration_ns) VALUES ('example.com', 1); "
                    "DELETE FROM public.urls",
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


@pytest.mark.integration
def test_trial_role_can_write_trial_schema_but_not_public_schema_in_postgres() -> None:
    from uuid import uuid4

    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import SQLAlchemyError

    from webarchiver.capture.global_politeness import PostgresApexThrottle
    from webarchiver.db.model_site_ai import ApexRateLimitWindow
    from webarchiver.db.session import bind_trial_schema, reset_trial_schema

    postgres_url = os.environ.get("WEBARCHIVER_TEST_POSTGRES_URL")
    if not postgres_url:
        pytest.skip("set WEBARCHIVER_TEST_POSTGRES_URL to run PostgreSQL trial role permission test")

    suffix = uuid4().hex[:12]
    role_name = f"wa_trial_{suffix}"
    schema_name = f"trial_pkg_1_run_{suffix}"
    password = f"trial_{suffix}_password"
    public_table = f"wa_trial_public_guard_{suffix}"
    admin_engine = create_engine(postgres_url, future=True)
    ApexRateLimitWindow.__table__.create(bind=admin_engine, checkfirst=True)
    restricted_engine = None
    role_created = False
    try:
        with admin_engine.begin() as db:
            try:
                db.execute(text(f"CREATE ROLE {role_name} LOGIN PASSWORD {_postgres_string_literal(password)}"))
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
        token = bind_trial_schema(schema_name)
        try:
            decision = PostgresApexThrottle(
                engine=restricted_engine,
                windows=((60.0, 1),),
            ).reserve(f"{suffix}.trial.example")
            assert decision.allowed is True
        finally:
            reset_trial_schema(token)
    finally:
        if restricted_engine is not None:
            restricted_engine.dispose()
        with admin_engine.begin() as db:
            db.execute(
                text(
                    "DELETE FROM public.apex_rate_limit_windows "
                    "WHERE apex_hostname = :hostname"
                ),
                {"hostname": f"{suffix}.trial.example"},
            )
            db.execute(text(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE"))
            db.execute(text(f"DROP TABLE IF EXISTS public.{public_table} CASCADE"))
            if role_created:
                db.execute(
                    text(
                        "REVOKE SELECT, INSERT, UPDATE ON TABLE "
                        f"public.apex_rate_limit_windows FROM {role_name}"
                    )
                )
                db.execute(text(f"REVOKE USAGE ON SCHEMA public FROM {role_name}"))
                db.execute(text(f"DROP ROLE IF EXISTS {role_name}"))
        admin_engine.dispose()


def test_trial_execution_context_reports_body_and_rollback_failures() -> None:
    caller_db = FakeDb()
    trial_db = FakeDb()
    body_error = ValueError("boom")
    rollback_error = RuntimeError("rollback failed")

    def fail_rollback() -> None:
        trial_db.lifecycle.append("rollback")
        raise rollback_error

    trial_db.rollback = fail_rollback
    context = TrialExecutionContext(
        caller_db,
        schema_name="trial_pkg_12_run_34",
        trial_session_factory=lambda _db: trial_db,
    )

    with pytest.raises(
        ExceptionGroup,
        match="isolated trial body and session settlement both failed",
    ) as exc_info:
        with context:
            raise body_error

    assert trial_db.lifecycle == ["rollback", "close"]
    assert exc_info.value.exceptions[0] is body_error
    settlement_error = exc_info.value.exceptions[1]
    assert isinstance(settlement_error, TrialSessionSettlementError)
    assert settlement_error.operation == "rollback"
    assert settlement_error.settlement_cause is rollback_error
    assert settlement_error.__cause__ is rollback_error


def test_trial_execution_context_reports_body_and_close_failures() -> None:
    caller_db = FakeDb()
    trial_db = FakeDb()
    body_error = ValueError("boom")
    close_error = RuntimeError("close failed")

    def fail_close() -> None:
        trial_db.lifecycle.append("close")
        raise close_error

    trial_db.close = fail_close
    context = TrialExecutionContext(
        caller_db,
        schema_name="trial_pkg_12_run_34",
        trial_session_factory=lambda _db: trial_db,
    )

    with pytest.raises(
        ExceptionGroup,
        match="isolated trial body and session settlement both failed",
    ) as exc_info:
        with context:
            raise body_error

    assert trial_db.lifecycle == ["rollback", "close"]
    assert exc_info.value.exceptions[0] is body_error
    settlement_error = exc_info.value.exceptions[1]
    assert isinstance(settlement_error, TrialSessionSettlementError)
    assert settlement_error.operation == "close"
    assert settlement_error.settlement_cause is close_error
    assert settlement_error.__cause__ is close_error


def test_trial_execution_context_raises_commit_error_after_successful_body() -> None:
    caller_db = FakeDb()
    trial_db = FakeDb()

    def fail_commit() -> None:
        trial_db.lifecycle.append("commit")
        raise RuntimeError("commit failed")

    trial_db.commit = fail_commit
    context = TrialExecutionContext(
        caller_db,
        schema_name="trial_pkg_12_run_34",
        trial_session_factory=lambda _db: trial_db,
    )

    with pytest.raises(
        TrialSessionSettlementError,
        match="isolated trial session commit failed",
    ) as exc_info:
        with context:
            pass

    assert trial_db.lifecycle == ["commit", "close"]
    assert exc_info.value.operation == "commit"
    assert exc_info.value.settlement_cause is not None
    assert str(exc_info.value.settlement_cause) == "commit failed"


def test_trial_execution_context_raises_close_error_after_successful_body() -> None:
    caller_db = FakeDb()
    trial_db = FakeDb()
    close_error = RuntimeError("close failed")

    def fail_close() -> None:
        trial_db.lifecycle.append("close")
        raise close_error

    trial_db.close = fail_close
    context = TrialExecutionContext(
        caller_db,
        schema_name="trial_pkg_12_run_34",
        trial_session_factory=lambda _db: trial_db,
    )

    with pytest.raises(
        TrialSessionSettlementError,
        match="isolated trial session close failed",
    ) as exc_info:
        with context:
            pass

    assert trial_db.lifecycle == ["commit", "close"]
    assert exc_info.value.operation == "close"
    assert exc_info.value.settlement_cause is close_error
    assert exc_info.value.__cause__ is close_error


@pytest.mark.integration
def test_trial_execution_context_isolates_search_path_in_postgres_transaction() -> None:
    postgres_url = os.environ.get("WEBARCHIVER_TEST_POSTGRES_URL")
    if not postgres_url:
        pytest.skip("set WEBARCHIVER_TEST_POSTGRES_URL to run PostgreSQL transaction test")

    engine = create_engine(postgres_url, future=True)
    try:
        with Session(engine) as db, db.begin():
            initial_search_path = db.execute(text("SELECT current_setting('search_path')")).scalar_one()

            with TrialExecutionContext(db, schema_name="trial_pkg_12_run_34") as trial_db:
                trial_search_path = trial_db.execute(
                    text("SELECT current_setting('search_path')")
                ).scalar_one()
                caller_search_path = db.execute(
                    text("SELECT current_setting('search_path')")
                ).scalar_one()

            restored_search_path = db.execute(text("SELECT current_setting('search_path')")).scalar_one()
    finally:
        engine.dispose()

    assert trial_search_path == "trial_pkg_12_run_34"
    assert caller_search_path == initial_search_path
    assert restored_search_path == initial_search_path


def test_reject_trial_schema_drops_schema_and_cleans_artifacts(monkeypatch) -> None:
    cleaned: list[str] = []
    monkeypatch.setattr(
        "webarchiver.route_packages.trial_staging.remove_trial_artifact_storage",
        cleaned.append,
    )
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.drop_schema(db, schema_name="trial_pkg_12_run_34")

    assert db.executed == [
        ("DROP SCHEMA IF EXISTS trial_pkg_12_run_34 CASCADE", {}),
    ]
    assert cleaned == ["trial_pkg_12_run_34"]
