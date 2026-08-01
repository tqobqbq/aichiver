from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
import re
from typing import Any

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from webarchiver.db.model_base import Base, TrialAwareSession
from webarchiver.db.identifiers import safe_sql_identifier
from webarchiver.settings import get_settings


_TRIAL_SCHEMA_INFO_KEY = "webarchiver_trial_schema"
_ABORTED_ROOT_TRANSACTION_INFO_KEY = "webarchiver_aborted_root_transaction"
_trial_schema_context: ContextVar[str | None] = ContextVar("webarchiver_trial_schema", default=None)
_script_controlled_sessions: ContextVar[tuple[Session, ...]] = ContextVar(
    "webarchiver_script_controlled_sessions",
    default=(),
)
_authorized_script_session_commits: ContextVar[tuple[Session, ...]] = ContextVar(
    "webarchiver_authorized_script_session_commits",
    default=(),
)
_authorized_global_rate_limit_writes: ContextVar[int] = ContextVar(
    "webarchiver_authorized_global_rate_limit_writes",
    default=0,
)
_PUBLIC_SCHEMA_REF = r'(?:"public"|public)\s*\.'
_PUBLIC_SCHEMA_NAME = r'(?:"public"|public)\b'
_PUBLIC_SCHEMA_WRITE_RE = re.compile(
    r"\b(?:insert\s+into|update|delete\s+from|merge\s+into|truncate(?:\s+table)?|copy|"
    r"alter\s+(?:table|sequence|index)|drop\s+(?:table|sequence|index)|"
    r"create\s+(?:table|sequence))\s+(?:if\s+(?:not\s+)?exists\s+)?(?:only\s+)?"
    + _PUBLIC_SCHEMA_REF
    + r"|\bcreate\s+(?:unique\s+)?index\b.*\bon\s+"
    + _PUBLIC_SCHEMA_REF
    + r"|\b(?:drop|alter)\s+schema\s+"
    + _PUBLIC_SCHEMA_NAME,
    re.IGNORECASE | re.DOTALL,
)
_GLOBAL_RATE_LIMIT_INSERT_RE = re.compile(
    r'^\s*insert\s+into\s+(?:"public"|public)\s*\.\s*'
    r'(?:"apex_rate_limit_windows"|apex_rate_limit_windows)\b',
    re.IGNORECASE,
)


class SavepointSettlementError(RuntimeError):
    """A SAVEPOINT outcome was uncertain, so the root transaction was aborted."""


class ScriptSessionCommitError(RuntimeError):
    """Script-controlled code attempted to settle its platform-owned Session."""


def _contains_session(sessions: tuple[Session, ...], candidate: Session) -> bool:
    return any(session is candidate for session in sessions)


@contextmanager
def bind_script_controlled_session(db: Session) -> Iterator[Session]:
    """Prevent a bound script frame from committing its platform-owned Session."""

    token = _script_controlled_sessions.set((*_script_controlled_sessions.get(), db))
    try:
        yield db
    finally:
        _script_controlled_sessions.reset(token)


@contextmanager
def authorize_script_session_commit(db: Session) -> Iterator[None]:
    """Narrowly authorize platform settlement of one script-controlled Session."""

    token = _authorized_script_session_commits.set(
        (*_authorized_script_session_commits.get(), db)
    )
    try:
        yield
    finally:
        _authorized_script_session_commits.reset(token)


@contextmanager
def authorize_global_rate_limit_write() -> Iterator[None]:
    """Authorize only the platform limiter's public-table UPSERT in a trial."""

    token = _authorized_global_rate_limit_writes.set(
        _authorized_global_rate_limit_writes.get() + 1
    )
    try:
        yield
    finally:
        _authorized_global_rate_limit_writes.reset(token)


def bind_trial_schema(schema_name: str) -> Token[str | None]:
    return _trial_schema_context.set(safe_sql_identifier(schema_name))


def reset_trial_schema(token: Token[str | None]) -> None:
    _trial_schema_context.reset(token)


def current_trial_schema() -> str | None:
    """Return the active trial schema name, or None outside a trial sandbox.

    A non-None value means writes are confined to an isolated trial schema
    (search_path bound + public-schema writes blocked), which is the
    authorization boundary for trial-time script-owned DDL.
    """
    return _trial_schema_context.get()


def ensure_sqlite_physical_transaction(connection: Any) -> None:
    """Start the physical SQLite transaction hidden by legacy driver mode."""

    if connection.dialect.name != "sqlite":
        return
    driver_connection = getattr(connection.connection, "driver_connection", None)
    if not bool(getattr(driver_connection, "in_transaction", False)):
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def ensure_savepoint_parent_transaction(db: Session) -> None:
    """Give SQLite SAVEPOINTs a physical parent transaction.

    Python's legacy sqlite transaction mode does not BEGIN for reads.  A first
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
        with authorize_script_session_commit(db):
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


@event.listens_for(Session, "before_commit")
def _reject_script_controlled_session_commit(session: Session) -> None:
    if not _contains_session(_script_controlled_sessions.get(), session):
        return
    if _contains_session(_authorized_script_session_commits.get(), session):
        return
    raise ScriptSessionCommitError(
        "script-controlled Session commit requires platform settlement authorization"
    )


@event.listens_for(Session, "after_rollback")
def _clear_aborted_root_transaction(session: Session) -> None:
    # A SAVEPOINT rollback is not proof that the previously-aborted root was
    # explicitly reset.  Keep the fail-closed marker until a real root
    # rollback occurs; otherwise a caller could catch the settlement error,
    # roll back an unrelated later SAVEPOINT, and then commit despite the
    # unknown earlier outcome.
    if session.in_nested_transaction():
        return
    session.info.pop(_ABORTED_ROOT_TRANSACTION_INFO_KEY, None)


def configure_trial_session(session: Any, schema_name: str) -> None:
    """Pin a trial-aware session to one validated schema on every transaction."""
    session.info[_TRIAL_SCHEMA_INFO_KEY] = safe_sql_identifier(schema_name)


def _trial_search_path_sql(schema_name: str):
    schema = safe_sql_identifier(schema_name)
    return text(f"SET LOCAL search_path TO {schema}")


@event.listens_for(Engine, "before_cursor_execute")
def _block_public_schema_writes_during_trial(
    _conn: Any,
    _cursor: Any,
    statement: str,
    _parameters: Any,
    _context: Any,
    _executemany: bool,
) -> None:
    if _trial_schema_context.get() is None:
        return
    if _PUBLIC_SCHEMA_WRITE_RE.search(statement):
        if (
            _authorized_global_rate_limit_writes.get() > 0
            and _GLOBAL_RATE_LIMIT_INSERT_RE.match(statement)
            and ";" not in statement
        ):
            return
        raise ValueError("Trial execution cannot write to public schema")


@event.listens_for(TrialAwareSession, "after_begin")
def _apply_trial_schema_after_transaction_begin(
    session: TrialAwareSession,
    _transaction: Any,
    connection: Any,
) -> None:
    # Re-pin the trial search_path on every transaction begin. ``SET LOCAL`` is
    # transaction-scoped, so without this re-pin an intra-trial commit would revert
    # search_path to ``public`` and let an *unqualified* write escape the trial schema
    # (the lexical guard only catches explicit ``public.`` writes). Fall back to the
    # ContextVar because the trial binds it *after* the session is created, so
    # ``session.info`` is often unset on the real trial path.
    schema_name = session.info.get(_TRIAL_SCHEMA_INFO_KEY) or _trial_schema_context.get()
    if schema_name is not None:
        connection.execute(_trial_search_path_sql(str(schema_name)))


def _enable_sqlite_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:
    """Enable SQLite FK enforcement for every pooled DB-API connection."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def build_session_factory(database_url: str) -> tuple[Engine, sessionmaker[TrialAwareSession]]:
    explicit_engine = create_engine(database_url, future=True)
    if explicit_engine.dialect.name == "sqlite":
        event.listen(explicit_engine, "connect", _enable_sqlite_foreign_keys)
    factory = sessionmaker(
        bind=explicit_engine,
        class_=TrialAwareSession,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    return explicit_engine, factory


settings = get_settings()
engine, _SessionFactory = build_session_factory(settings.database_url)


def SessionLocal(*args, **kwargs):
    db = _SessionFactory(*args, **kwargs)
    schema_name = _trial_schema_context.get()
    if schema_name is not None:
        configure_trial_session(db, schema_name)
    return db


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
