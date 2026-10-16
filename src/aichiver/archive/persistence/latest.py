"""Derived latest-GET evidence under the URL-state lock protocol."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aichiver.db.models import GetCapture, GetUrlState


def latest_get_capture_id(db: Session, url_id: int) -> int | None:
    """Return the greatest durable GET Capture id for one URL."""

    value = db.scalar(select(func.max(GetCapture.id)).where(GetCapture.url_id == url_id))
    return None if value is None else int(value)


def latest_get_capture_ids(db: Session, url_ids: Iterable[int]) -> dict[int, int]:
    """Return the greatest durable GET Capture id per URL, in one round trip.

    Unlocked evidence for listing pages: ``ix_get_captures_url_id`` covers the
    grouped maximum, so a page costs one query regardless of its row count.
    URLs without a Capture are simply absent from the mapping.
    """

    normalized = set(url_ids)
    if not normalized:
        return {}
    rows = db.execute(
        select(GetCapture.url_id, func.max(GetCapture.id))
        .where(GetCapture.url_id.in_(normalized))
        .group_by(GetCapture.url_id)
    ).all()
    return {int(url_id): int(capture_id) for url_id, capture_id in rows}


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
        raise RuntimeError("persisted GET URL is missing its 1:1 state row")
    return state, latest_get_capture_id(db, url_id)


__all__ = [
    "latest_get_capture_id",
    "latest_get_capture_ids",
    "lock_get_url_state_and_latest_capture",
]
