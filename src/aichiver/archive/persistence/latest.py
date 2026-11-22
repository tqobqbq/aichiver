"""Derived latest-GET evidence under the URL-state lock protocol."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aichiver.db.models import GetCapture, GetUrlState
from aichiver.db.url_persistence import UrlStateMissingError


def latest_get_capture_id(db: Session, url_id: int) -> int | None:
    """Return the greatest durable GET Capture id for one URL."""

    value = db.scalar(select(func.max(GetCapture.id)).where(GetCapture.url_id == url_id))
    return None if value is None else int(value)


def lock_get_url_state_and_latest_capture(
    db: Session,
    url_id: int,
) -> tuple[GetUrlState, int | None]:
    """Lock mutable URL state, then sample immutable capture evidence.

    GET Capture writers acquire the same state-row lock before inserting, so a
    caller holding this lock observes a stable latest Capture until settlement.
    """

    db.flush()
    state = db.scalar(
        select(GetUrlState)
        .where(GetUrlState.url_id == url_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if state is None:
        raise UrlStateMissingError(f"persisted GET URL {url_id} is missing its 1:1 state row")
    return state, latest_get_capture_id(db, url_id)


__all__ = [
    "latest_get_capture_id",
    "lock_get_url_state_and_latest_capture",
]
