from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy.orm import Session

from webarchiver.db.session import get_db


DbSession = Session


def db_session() -> Iterator[Session]:
    for session in get_db():
        _apply_runtime_overrides(session)
        yield session


def _apply_runtime_overrides(session: Session) -> None:
    """Best-effort push of DB setting overrides onto the Settings singleton.

    TTL-cached inside the application layer, so this is at most one small query
    per cache window. Never lets an overlay problem break an API request.
    """
    from webarchiver.application.runtime_settings import apply_runtime_overrides

    try:
        apply_runtime_overrides(session)
    except Exception:
        session.rollback()
