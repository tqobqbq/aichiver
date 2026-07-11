from __future__ import annotations

from contextvars import ContextVar, Token
import re
from typing import Any

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.model_base import Base, TrialAwareSession
from webarchiver.db.identifiers import safe_sql_identifier
from webarchiver.settings import get_settings


_TRIAL_SCHEMA_INFO_KEY = "webarchiver_trial_schema"
_trial_schema_context: ContextVar[str | None] = ContextVar("webarchiver_trial_schema", default=None)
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
