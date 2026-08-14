import sqlalchemy as sa
import pytest

from webarchiver.db.bootstrap import bootstrap_database
from webarchiver.db.schema_status import (
    FINAL_SCHEMA_REVISION,
    build_schema_status,
    reset_schema,
)
from webarchiver.route_packages.execution_context import ExecutionScopeRequired
from webarchiver.settings import get_settings


class _ExecutionFence:
    def __init__(self, *, fail_on_assertion: int | None = None) -> None:
        self.assertions = 0
        self.fail_on_assertion = fail_on_assertion
        self.quarantined_by: BaseException | None = None

    def assert_active(self) -> None:
        self.assertions += 1
        if self.assertions == self.fail_on_assertion:
            raise ConnectionError("execution fence was lost")

    def quarantine(self, cause: BaseException | None = None) -> None:
        self.quarantined_by = cause


def _reset(engine: sa.Engine, fence: _ExecutionFence) -> dict[str, object]:
    with engine.connect() as connection:
        settings = get_settings()
        previous_owner_role = settings.database_owner_role
        settings.database_owner_role = str(
            connection.scalar(sa.text("SELECT current_user"))
        )
        connection.rollback()
        try:
            return reset_schema(connection, execution_scope=fence)
        finally:
            settings.database_owner_role = previous_owner_role


def test_reset_schema_recreates_the_fresh_baseline(postgres_engine: sa.Engine) -> None:
    engine = postgres_engine
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE obsolete_table (id INTEGER PRIMARY KEY)"))

    fence = _ExecutionFence()
    status = _reset(engine, fence)

    assert FINAL_SCHEMA_REVISION == "0001_fresh_schema"
    assert status["status"] == "ready"
    assert status["current_revision"] == FINAL_SCHEMA_REVISION
    assert status["missing_tables"] == []
    assert "obsolete_table" not in sa.inspect(engine).get_table_names()
    assert {
        "crawler_scripts",
        "script_trials",
        "site_ai_trial_runs",
        "site_ai_record_views",
    }.isdisjoint(sa.inspect(engine).get_table_names())
    assert "sweep_completions" in sa.inspect(engine).get_table_names()
    assert fence.assertions >= 3
    assert fence.quarantined_by is None


def test_fresh_bootstrap_matches_schema_fingerprint(postgres_engine: sa.Engine) -> None:
    engine = postgres_engine
    fence = _ExecutionFence()
    _reset(engine, fence)
    with sa.orm.Session(engine) as db:
        bootstrap_database(db)

    status = build_schema_status(engine, execution_scope=fence)

    assert status["status"] == "ready"
    assert status["structure_ready"] is True
    assert status["fingerprint"]


def test_schema_status_reports_missing_fresh_columns(postgres_engine: sa.Engine) -> None:
    engine = postgres_engine
    with engine.begin() as connection:
        connection.execute(
            sa.text("CREATE TABLE alembic_version (version_num VARCHAR(255) PRIMARY KEY)")
        )
        connection.execute(
            sa.text("INSERT INTO alembic_version VALUES (:revision)"),
            {"revision": FINAL_SCHEMA_REVISION},
        )
        connection.execute(
            sa.text("CREATE TABLE site_ai_packages (id INTEGER PRIMARY KEY)")
        )

    status = build_schema_status(
        engine,
        execution_scope=_ExecutionFence(),
    )

    assert status["status"] == "not_ready"
    assert "is_active" in status["missing_columns"]["site_ai_packages"]


def test_package_owned_extra_tables_do_not_make_core_schema_unready(
    postgres_engine: sa.Engine,
) -> None:
    engine = postgres_engine
    fence = _ExecutionFence()
    _reset(engine, fence)
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE package_data (id INTEGER PRIMARY KEY)"))

    status = build_schema_status(engine, execution_scope=fence)

    assert status["status"] == "ready"
    assert status["extra_tables"] == ["package_data"]


def test_schema_engine_access_requires_execution_fence_before_checkout(
    postgres_engine: sa.Engine,
) -> None:
    engine = postgres_engine
    checkouts = 0

    @sa.event.listens_for(engine, "checkout")
    def checked_out(*_args) -> None:
        nonlocal checkouts
        checkouts += 1

    with pytest.raises(ExecutionScopeRequired, match="execution fence"):
        build_schema_status(engine)
    assert checkouts == 0


def test_reset_schema_rechecks_and_quarantines_lost_precommit_fence(
    postgres_engine: sa.Engine,
) -> None:
    engine = postgres_engine
    fence = _ExecutionFence(fail_on_assertion=2)
    with pytest.raises(ConnectionError, match="execution fence was lost"):
        _reset(engine, fence)
    assert fence.assertions == 2
    assert isinstance(fence.quarantined_by, ConnectionError)


def test_reset_schema_quarantines_unknown_commit_outcome(
    postgres_engine: sa.Engine,
) -> None:
    engine = postgres_engine
    fence = _ExecutionFence()
    failure = OSError("schema COMMIT reply was lost")

    @sa.event.listens_for(engine, "commit")
    def lose_commit_reply(_connection) -> None:
        raise failure

    with pytest.raises(OSError, match="COMMIT reply was lost"):
        _reset(engine, fence)
    assert fence.assertions == 2
    assert fence.quarantined_by is failure
