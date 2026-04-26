from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from webarchiver.db.identifiers import safe_sql_identifier
from webarchiver.settings import get_settings


class Base(DeclarativeBase):
    pass


class TrialAwareSession(Session):
    pass


_TRIAL_SCHEMA_INFO_KEY = "webarchiver_trial_schema"
_trial_schema_context: ContextVar[str | None] = ContextVar("webarchiver_trial_schema", default=None)


def bind_trial_schema(schema_name: str) -> Token[str | None]:
    return _trial_schema_context.set(safe_sql_identifier(schema_name))


def reset_trial_schema(token: Token[str | None]) -> None:
    _trial_schema_context.reset(token)


def _trial_search_path_sql(schema_name: str):
    schema = safe_sql_identifier(schema_name)
    return text(f"SET LOCAL search_path TO {schema}")


@event.listens_for(TrialAwareSession, "after_begin")
def _apply_trial_schema_after_transaction_begin(
    session: TrialAwareSession,
    _transaction: Any,
    connection: Any,
) -> None:
    schema_name = session.info.get(_TRIAL_SCHEMA_INFO_KEY)
    if schema_name is not None:
        connection.execute(_trial_search_path_sql(str(schema_name)))


settings = get_settings()
engine = create_engine(settings.database_url, future=True)
_SessionFactory = sessionmaker(
    bind=engine,
    class_=TrialAwareSession,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


def SessionLocal(*args, **kwargs):
    db = _SessionFactory(*args, **kwargs)
    schema_name = _trial_schema_context.get()
    if schema_name is not None:
        db.info[_TRIAL_SCHEMA_INFO_KEY] = schema_name
    return db


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
