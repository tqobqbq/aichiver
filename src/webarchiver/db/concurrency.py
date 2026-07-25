from __future__ import annotations

from typing import Callable, TypeVar

from sqlalchemy.exc import IntegrityError

from webarchiver.db.session import fail_closed_savepoint


RowT = TypeVar("RowT")


def add_or_get_on_conflict(db, row: RowT, lookup: Callable[[], RowT | None]) -> RowT:
    """Insert inside a savepoint and recover a concurrently-created row."""
    try:
        with fail_closed_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError:
        existing = lookup()
        if existing is None:
            raise
        return existing
    return row


__all__ = ["add_or_get_on_conflict"]
