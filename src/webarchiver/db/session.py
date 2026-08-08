from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from webarchiver.route_packages.execution_context import (
    ExecutionFence,
    current_execution_scope,
)
from webarchiver.route_packages.gates import DataTransactionFence
from webarchiver.route_packages.postgres_gates import (
    acquire_sqlalchemy_data_transaction_fence,
)
from webarchiver.db.roles import set_dbapi_owner_role
from webarchiver.settings import get_settings


_ABORTED_ROOT_TRANSACTION_INFO_KEY = "webarchiver_aborted_root_transaction"


class SavepointSettlementError(RuntimeError):
    """A SAVEPOINT outcome was uncertain, so the root transaction was aborted."""


_EXECUTION_SCOPE_INFO_KEY = "webarchiver_execution_scope"
_DATA_TRANSACTION_FENCE_INFO_KEY = "webarchiver_data_transaction_fence"
_CURRENT_DATA_TRANSACTION_FENCE: ContextVar[DataTransactionFence | None] = ContextVar(
    "webarchiver_data_transaction_fence",
    default=None,
)


class ProjectSession(Session):
    """Production project Session fenced by one global execution lease."""

    def __init__(
        self,
        *args: Any,
        execution_scope: ExecutionFence | None = None,
        data_transaction_fence: DataTransactionFence | None = None,
        **kwargs: Any,
    ) -> None:
        scope = (
            execution_scope
            if execution_scope is not None
            else current_execution_scope()
        )
        # This is the final check before SQLAlchemy can allocate a Session or
        # lazily check out a data connection.
        try:
            scope.assert_active()
        except BaseException as failure:
            scope.quarantine(failure)
            raise
        if data_transaction_fence is not None and not isinstance(
            data_transaction_fence,
            DataTransactionFence,
        ):
            raise TypeError(
                "data_transaction_fence must be a DataTransactionFence"
            )
        super().__init__(*args, **kwargs)
        self.info[_EXECUTION_SCOPE_INFO_KEY] = scope
        self.info[_DATA_TRANSACTION_FENCE_INFO_KEY] = (
            _CURRENT_DATA_TRANSACTION_FENCE.get()
            or DataTransactionFence.project()
            if data_transaction_fence is None
            else data_transaction_fence
        )

    def commit(self) -> None:
        try:
            super().commit()
        except BaseException as failure:
            if commit_outcome_may_be_unknown(failure):
                _quarantine_session(self, failure)
            raise

    def rollback(self) -> None:
        try:
            super().rollback()
        except BaseException as failure:
            _quarantine_session(self, failure)
            raise

    def close(self) -> None:
        try:
            super().close()
        except BaseException as failure:
            _quarantine_session(self, failure)
            raise


def _session_execution_scope(session: Session) -> ExecutionFence:
    scope = session.info.get(_EXECUTION_SCOPE_INFO_KEY)
    if scope is None:
        raise RuntimeError("project Session lost its execution scope")
    return scope


def _quarantine_session(session: Session, failure: BaseException) -> None:
    scope = session.info.get(_EXECUTION_SCOPE_INFO_KEY)
    quarantine = getattr(scope, "quarantine", None)
    if callable(quarantine):
        quarantine(failure)


def commit_outcome_may_be_unknown(failure: BaseException) -> bool:
    """Distinguish an uncertain COMMIT/connection from a rejected statement."""

    if isinstance(failure, DBAPIError):
        return bool(failure.connection_invalidated)
    return isinstance(failure, (ConnectionError, OSError, TimeoutError))


@contextmanager
def bind_data_transaction_fence(fence: DataTransactionFence):
    """Apply one explicit xact-fence plan to Sessions created in this task."""

    if not isinstance(fence, DataTransactionFence):
        raise TypeError("fence must be a DataTransactionFence")
    token = _CURRENT_DATA_TRANSACTION_FENCE.set(fence)
    try:
        yield fence
    finally:
        _CURRENT_DATA_TRANSACTION_FENCE.reset(token)


def ensure_sqlite_physical_transaction(connection: Any) -> None:
    """Start the physical SQLite transaction hidden by legacy driver mode."""

    if connection.dialect.name != "sqlite":
        return
    driver_connection = getattr(connection.connection, "driver_connection", None)
    if not bool(getattr(driver_connection, "in_transaction", False)):
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def ensure_savepoint_parent_transaction(db: Session) -> None:
    """Give SQLite SAVEPOINTs a physical parent transaction.

    Python's legacy sqlite transaction mode does not BEGIN for reads. A first
    SAVEPOINT would therefore become the physical top-level transaction and
    RELEASE would commit it behind SQLAlchemy's logical outer transaction.
    PostgreSQL and other dialects need no intervention.
    """

    bind = db.get_bind()
    if bind is None or bind.dialect.name != "sqlite":
        return
    ensure_sqlite_physical_transaction(db.connection())


def release_savepoint(db: Session, savepoint: Any) -> None:
    """Release a savepoint or fail closed by rolling back its root."""

    try:
        savepoint.commit()
    except BaseException as exc:
        try:
            db.rollback()
        except BaseException as rollback_exc:
            db.info[_ABORTED_ROOT_TRANSACTION_INFO_KEY] = (
                "SAVEPOINT release and root rollback both failed"
            )
            raise SavepointSettlementError(
                "SAVEPOINT release and root rollback both failed"
            ) from rollback_exc
        db.info[_ABORTED_ROOT_TRANSACTION_INFO_KEY] = (
            "SAVEPOINT release was uncertain"
        )
        raise SavepointSettlementError(
            "SAVEPOINT release was uncertain; root transaction rolled back"
        ) from exc


def rollback_savepoint(db: Session, savepoint: Any) -> None:
    """Roll back an active savepoint; abort the root if settlement fails."""

    try:
        # A flush error marks SQLAlchemy's nested transaction inactive while
        # still requiring ``rollback()`` to reactivate the parent Session.
        # Treating ``is_active == False`` as already settled leaves the root in
        # PendingRollbackError and cannot prove whether the SAVEPOINT escaped.
        savepoint.rollback()
    except BaseException as exc:
        try:
            db.rollback()
        except BaseException as rollback_exc:
            db.info[_ABORTED_ROOT_TRANSACTION_INFO_KEY] = (
                "SAVEPOINT rollback and root rollback both failed"
            )
            raise SavepointSettlementError(
                "SAVEPOINT rollback and root rollback both failed"
            ) from rollback_exc
        db.info[_ABORTED_ROOT_TRANSACTION_INFO_KEY] = (
            "SAVEPOINT rollback was uncertain"
        )
        raise SavepointSettlementError(
            "SAVEPOINT rollback was uncertain; root transaction rolled back"
        ) from exc


@contextmanager
def fail_closed_savepoint(db: Session):
    """Keep body failures local while making settlement failures root-fatal."""

    ensure_savepoint_parent_transaction(db)
    savepoint = db.begin_nested()
    try:
        yield
    except BaseException:
        rollback_savepoint(db, savepoint)
        raise
    else:
        release_savepoint(db, savepoint)


@contextmanager
def rollback_only_savepoint(db: Session):
    """Run untrusted reads locally and discard every write they attempt."""

    ensure_savepoint_parent_transaction(db)
    savepoint = db.begin_nested()
    try:
        yield
    except BaseException as body_error:
        try:
            rollback_savepoint(db, savepoint)
        except BaseException as settlement_error:
            raise BaseExceptionGroup(
                "rollback-only SAVEPOINT body and settlement both failed",
                [body_error, settlement_error],
            ) from None
        raise
    else:
        rollback_savepoint(db, savepoint)


@event.listens_for(Session, "before_commit")
def _reject_commit_after_uncertain_savepoint(session: Session) -> None:
    reason = session.info.get(_ABORTED_ROOT_TRANSACTION_INFO_KEY)
    if reason is not None:
        raise SavepointSettlementError(
            f"root transaction was aborted after uncertain settlement: {reason}"
        )


@event.listens_for(ProjectSession, "before_commit")
def _assert_execution_gate_before_commit(session: Session) -> None:
    _session_execution_scope(session).assert_active()


@event.listens_for(ProjectSession, "after_begin")
def _acquire_project_data_transaction_fence(
    session: Session,
    transaction: Any,
    connection: Any,
) -> None:
    """Fence a root transaction before its first project statement executes."""

    if bool(getattr(transaction, "nested", False)):
        return
    scope = _session_execution_scope(session)
    try:
        scope.assert_active()
    except BaseException as failure:
        _quarantine_session(session, failure)
        raise
    if connection.dialect.name != "postgresql":
        return
    fence = session.info.get(_DATA_TRANSACTION_FENCE_INFO_KEY)
    if not isinstance(fence, DataTransactionFence):
        failure = RuntimeError("project Session lost its data transaction fence")
        _quarantine_session(session, failure)
        raise failure
    try:
        acquire_sqlalchemy_data_transaction_fence(connection, fence)
    except BaseException as failure:
        _quarantine_session(session, failure)
        raise


@event.listens_for(Session, "after_rollback")
def _clear_aborted_root_transaction(session: Session) -> None:
    # A SAVEPOINT rollback is not proof that the previously-aborted root was
    # explicitly reset. Keep the fail-closed marker until a real root rollback
    # occurs.
    if session.in_nested_transaction():
        return
    session.info.pop(_ABORTED_ROOT_TRANSACTION_INFO_KEY, None)


def _enable_sqlite_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:
    """Enable SQLite FK enforcement for every pooled DB-API connection."""

    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def build_session_factory(
    database_url: str,
    *,
    require_execution_gate: bool = False,
    owner_role: str | None = None,
) -> tuple[Engine, sessionmaker[Session]]:
    backend = make_url(database_url).get_backend_name()
    explicit_engine = create_engine(
        database_url,
        future=True,
        **(
            {"connect_args": {"target_session_attrs": "read-write"}}
            if backend == "postgresql"
            else {}
        ),
    )
    if explicit_engine.dialect.name == "sqlite":
        event.listen(explicit_engine, "connect", _enable_sqlite_foreign_keys)
    elif explicit_engine.dialect.name == "postgresql" and owner_role is not None:
        event.listen(
            explicit_engine,
            "connect",
            partial(set_dbapi_owner_role, owner_role=owner_role),
        )
    factory = sessionmaker(
        bind=explicit_engine,
        class_=ProjectSession if require_execution_gate else Session,
        autoflush=False,
        expire_on_commit=False,
    )
    return explicit_engine, factory


settings = get_settings()
engine, SessionLocal = build_session_factory(
    settings.database_url,
    require_execution_gate=True,
    owner_role=settings.database_owner_role,
)
