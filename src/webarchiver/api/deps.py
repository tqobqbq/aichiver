from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy.orm import Session

from webarchiver.db.session import get_db


DbSession = Session


def db_session() -> Iterator[Session]:
    yield from get_db()
