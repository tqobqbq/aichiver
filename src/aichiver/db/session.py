from __future__ import annotations

from functools import partial
from threading import Lock
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from aichiver.db.roles import set_dbapi_owner_role
from aichiver.config import get_settings, parse_database_url


def build_session_factory(
    database_url: str, *, owner_role: str | None = None,
) -> tuple[Engine, sessionmaker[Session]]:
    engine = create_engine(
        parse_database_url(database_url), connect_args={"target_session_attrs": "read-write"},
    )
    if owner_role is not None:
        event.listen(engine, "connect", partial(set_dbapi_owner_role, owner_role=owner_role))
    return engine, sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


_DEFAULT_DATABASE_LOCK = Lock()
_DEFAULT_DATABASE: tuple[Engine, sessionmaker[Session]] | None = None


def _default_database() -> tuple[Engine, sessionmaker[Session]]:
    global _DEFAULT_DATABASE
    with _DEFAULT_DATABASE_LOCK:
        if _DEFAULT_DATABASE is None:
            settings = get_settings()
            _DEFAULT_DATABASE = build_session_factory(
                settings.database_url,
                owner_role=settings.database_owner_role,
            )
        return _DEFAULT_DATABASE


def get_default_engine() -> Engine:
    """Create the offline database pool on first explicit use."""

    return _default_database()[0]


def SessionLocal(**kwargs: Any) -> Session:
    """Open an offline Session; the running application injects its own factory."""

    return _default_database()[1](**kwargs)
