from types import SimpleNamespace

import pytest
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from webarchiver.db.session import (
    ProjectSession,
    SavepointSettlementError,
    _acquire_project_data_transaction_fence,
    build_session_factory,
    fail_closed_savepoint,
    release_savepoint,
    rollback_only_savepoint,
)
from webarchiver.db.roles import set_dbapi_owner_role
from webarchiver.route_packages.execution_context import (
    ExecutionScopeRequired,
    bind_execution_scope,
)
from webarchiver.route_packages.gates import DataTransactionFence


_POSTGRESQL_URL = (
    "postgresql+psycopg://session-test-user:session-test-password@db.invalid/archive"
)


class _ExecutionScope:
    def __init__(self, *, fail_after: int | None = None) -> None:
        self.can_execute = True
        self.assertions = 0
        self.fail_after = fail_after
        self.quarantined_by: BaseException | None = None

    def assert_active(self) -> None:
        self.assertions += 1
        if self.fail_after is not None and self.assertions > self.fail_after:
            raise ConnectionError("execution lease was lost")

    def quarantine(self, cause: BaseException | None = None) -> None:
        self.can_execute = False
        self.quarantined_by = cause


def test_build_session_factory_uses_explicit_database_url() -> None:
    engine, factory = build_session_factory(_POSTGRESQL_URL)
    db = factory()
    try:
        assert engine.url.render_as_string(hide_password=False) == _POSTGRESQL_URL
        assert engine.dialect.name == "postgresql"
        assert db.get_bind() is engine
        assert isinstance(db, Session)
        assert db.autoflush is False
        assert db.expire_on_commit is False
    finally:
        db.close()
        engine.dispose()


@pytest.mark.parametrize(
    "database_url",
    (
        "sqlite+pysqlite:///:memory:",
        "mysql+pymysql://session-secret-user:session-secret-password@localhost/db",
    ),
)
def test_build_session_factory_rejects_non_postgresql_backends_without_leaking_dsn(
    database_url: str,
) -> None:
    with pytest.raises(ValueError, match="must use the PostgreSQL backend") as raised:
        build_session_factory(database_url)

    rendered_error = str(raised.value)
    assert database_url not in rendered_error
    assert "session-secret-password" not in rendered_error


def test_build_session_factory_rejects_malformed_url_without_leaking_input() -> None:
    secret_marker = "malformed-session-url-secret"

    with pytest.raises(ValueError, match="valid PostgreSQL SQLAlchemy URL") as raised:
        build_session_factory(f"not a database URL {secret_marker}")

    assert secret_marker not in str(raised.value)


def test_postgres_connections_set_the_configured_common_owner_role() -> None:
    statements: list[str] = []

    class Cursor:
        def execute(self, statement: str) -> None:
            statements.append(statement)

        def close(self) -> None:
            statements.append("closed")

    class Connection:
        autocommit = False

        def cursor(self) -> Cursor:
            assert self.autocommit is True
            return Cursor()

    connection = Connection()
    set_dbapi_owner_role(
        connection,
        None,
        owner_role="webarchiver_owner",
    )

    assert statements == ['SET ROLE "webarchiver_owner"', "closed"]
    assert connection.autocommit is False


def test_owner_role_connect_hook_restores_autocommit_when_set_role_fails() -> None:
    class Cursor:
        def execute(self, _statement: str) -> None:
            raise RuntimeError("SET ROLE rejected")

        def close(self) -> None:
            pass

    class Connection:
        autocommit = False

        def cursor(self) -> Cursor:
            assert self.autocommit is True
            return Cursor()

    connection = Connection()
    with pytest.raises(RuntimeError, match="SET ROLE rejected"):
        set_dbapi_owner_role(
            connection,
            None,
            owner_role="webarchiver_owner",
        )

    assert connection.autocommit is False


def test_project_session_cannot_exist_without_an_execution_scope() -> None:
    engine, factory = build_session_factory(
        _POSTGRESQL_URL,
        require_execution_gate=True,
    )
    checkouts = 0

    def checked_out(*_args) -> None:
        nonlocal checkouts
        checkouts += 1

    event.listen(engine, "checkout", checked_out)
    try:
        with pytest.raises(ExecutionScopeRequired, match="requires a global"):
            factory()
        assert checkouts == 0
    finally:
        engine.dispose()


def test_lost_gate_prevents_session_and_connection_construction() -> None:
    engine, factory = build_session_factory(
        _POSTGRESQL_URL,
        require_execution_gate=True,
    )
    scope = _ExecutionScope(fail_after=0)
    checkouts = 0

    def checked_out(*_args) -> None:
        nonlocal checkouts
        checkouts += 1

    event.listen(engine, "checkout", checked_out)
    try:
        with pytest.raises(ConnectionError, match="lease was lost"):
            factory(execution_scope=scope)
        assert checkouts == 0
        assert isinstance(scope.quarantined_by, ConnectionError)
    finally:
        engine.dispose()


def test_project_session_checks_gate_before_construction_and_commit() -> None:
    engine, factory = build_session_factory(
        _POSTGRESQL_URL,
        require_execution_gate=True,
    )
    scope = _ExecutionScope()
    try:
        with bind_execution_scope(scope):
            with factory() as db:
                assert isinstance(db, ProjectSession)
                assert scope.assertions == 1
                db.commit()
                assert scope.assertions == 2
    finally:
        engine.dispose()


def test_project_session_acquires_root_data_fence_before_project_sql() -> None:
    events: list[tuple[str, object]] = []
    scope = _ExecutionScope()
    fence = DataTransactionFence.package_write((9, 2))
    db = ProjectSession(
        execution_scope=scope,
        data_transaction_fence=fence,
    )

    class Connection:
        dialect = SimpleNamespace(name="postgresql")

        @staticmethod
        def exec_driver_sql(statement: str, parameters: object) -> None:
            events.append((statement, parameters))

    try:
        _acquire_project_data_transaction_fence(
            db,
            SimpleNamespace(nested=False),
            Connection(),
        )
        events.append(("PROJECT SQL", ()))
    finally:
        db.close()

    assert events == [
        ("SELECT pg_advisory_xact_lock_shared(%s)", (-(1 << 63),)),
        ("SELECT pg_advisory_xact_lock(%s)", (2,)),
        ("SELECT pg_advisory_xact_lock(%s)", (9,)),
        ("PROJECT SQL", ()),
    ]
    assert scope.quarantined_by is None


def test_project_session_quarantines_failed_data_fence_acquisition() -> None:
    scope = _ExecutionScope()
    db = ProjectSession(execution_scope=scope)
    failure = OSError("xact fence unavailable")

    class Connection:
        dialect = SimpleNamespace(name="postgresql")

        @staticmethod
        def exec_driver_sql(_statement: str, _parameters: object) -> None:
            raise failure

    try:
        with pytest.raises(OSError, match="xact fence unavailable"):
            _acquire_project_data_transaction_fence(
                db,
                SimpleNamespace(nested=False),
                Connection(),
            )
    finally:
        db.close()

    assert scope.quarantined_by is failure


def test_project_session_rejects_non_postgresql_connections() -> None:
    scope = _ExecutionScope()
    db = ProjectSession(execution_scope=scope)

    class Connection:
        dialect = SimpleNamespace(name="mysql")

    try:
        with pytest.raises(RuntimeError, match="requires a PostgreSQL connection"):
            _acquire_project_data_transaction_fence(
                db,
                SimpleNamespace(nested=False),
                Connection(),
            )
    finally:
        db.close()

    assert isinstance(scope.quarantined_by, RuntimeError)


def test_project_session_quarantines_a_lost_precommit_lease() -> None:
    engine, factory = build_session_factory(
        _POSTGRESQL_URL,
        require_execution_gate=True,
    )
    scope = _ExecutionScope(fail_after=1)
    try:
        with bind_execution_scope(scope):
            with factory() as db:
                with pytest.raises(ConnectionError, match="lease was lost"):
                    db.commit()
        assert isinstance(scope.quarantined_by, ConnectionError)
        assert scope.can_execute is False
    finally:
        engine.dispose()


def test_rejected_statement_commit_can_rollback_without_quarantine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory = build_session_factory(
        _POSTGRESQL_URL,
        require_execution_gate=True,
    )
    scope = _ExecutionScope()
    failure = DBAPIError(
        "INSERT",
        None,
        ValueError("unique constraint rejected the statement"),
        connection_invalidated=False,
    )

    def fail_commit(_session: Session) -> None:
        raise failure

    monkeypatch.setattr(Session, "commit", fail_commit)
    try:
        with bind_execution_scope(scope):
            with factory() as db:
                with pytest.raises(DBAPIError):
                    db.commit()
                assert scope.quarantined_by is None
                assert scope.can_execute is True
                db.rollback()
    finally:
        engine.dispose()


def test_invalidated_commit_connection_quarantines_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory = build_session_factory(
        _POSTGRESQL_URL,
        require_execution_gate=True,
    )
    scope = _ExecutionScope()
    failure = DBAPIError(
        "COMMIT",
        None,
        OSError("connection lost"),
        connection_invalidated=True,
    )

    def fail_commit(_session: Session) -> None:
        raise failure

    monkeypatch.setattr(Session, "commit", fail_commit)
    try:
        with bind_execution_scope(scope):
            with factory() as db:
                with pytest.raises(DBAPIError):
                    db.commit()
        assert scope.quarantined_by is failure
        assert scope.can_execute is False
    finally:
        engine.dispose()


def test_unknown_rollback_quarantines_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory = build_session_factory(
        _POSTGRESQL_URL,
        require_execution_gate=True,
    )
    scope = _ExecutionScope()
    failure = OSError("rollback outcome unknown")

    def fail_rollback(_session: Session) -> None:
        raise failure

    monkeypatch.setattr(Session, "rollback", fail_rollback)
    try:
        with bind_execution_scope(scope):
            db = factory()
            with pytest.raises(OSError, match="rollback outcome unknown"):
                db.rollback()
            db.close()
        assert scope.quarantined_by is failure
        assert scope.can_execute is False
    finally:
        engine.dispose()


def test_fail_closed_savepoint_releases_successful_body() -> None:
    events: list[str] = []

    class Savepoint:
        def commit(self) -> None:
            events.append("released")

    class Database:
        def begin_nested(self) -> Savepoint:
            events.append("opened")
            return Savepoint()

    with fail_closed_savepoint(Database()):  # type: ignore[arg-type]
        events.append("body")

    assert events == ["opened", "body", "released"]


def test_rollback_only_savepoint_discards_successful_body() -> None:
    events: list[str] = []

    class Savepoint:
        def rollback(self) -> None:
            events.append("rolled back")

    class Database:
        def begin_nested(self) -> Savepoint:
            events.append("opened")
            return Savepoint()

    with rollback_only_savepoint(Database()):  # type: ignore[arg-type]
        events.append("body")

    assert events == ["opened", "body", "rolled back"]


def test_uncertain_savepoint_release_aborts_the_root_until_explicit_rollback() -> None:
    class BrokenSavepoint:
        def commit(self) -> None:
            raise OSError("release outcome unknown")

    engine, factory = build_session_factory(_POSTGRESQL_URL)
    try:
        with factory() as db:
            with pytest.raises(
                SavepointSettlementError,
                match="root transaction rolled back",
            ):
                release_savepoint(db, BrokenSavepoint())

            with pytest.raises(
                SavepointSettlementError,
                match="root transaction was aborted",
            ):
                db.commit()

            db.rollback()
            db.commit()
    finally:
        engine.dispose()
