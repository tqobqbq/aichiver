from __future__ import annotations

from datetime import datetime

from sqlalchemy import and_ as db_and
from sqlalchemy import or_ as db_or
from sqlalchemy import update
from sqlalchemy.orm import Session

from webarchiver.application.frontier_projection_policy import OVERRIDE_URL_STATES
from webarchiver.db.models import ApexDomain, FullDomain, Url


def frontier_rows_for_url_ids(
    db: Session,
    url_ids: list[int],
    *,
    claim_expired_before: datetime,
) -> list[object]:
    return (
        db.query(Url, FullDomain, ApexDomain)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .filter(
            Url.id.in_(url_ids),
            Url.is_deleted.is_(False),
            _claim_is_available(claim_expired_before),
        )
        .all()
    )


def candidate_rows(
    db: Session,
    *,
    batch_size: int,
    include_suppressed: bool,
    claim_expired_before: datetime,
) -> list[object]:
    query = _candidate_query(
        db,
        include_suppressed=include_suppressed,
        claim_expired_before=claim_expired_before,
    )
    return query.order_by(Url.topic_score.desc(), Url.id.asc()).limit(batch_size).all()


def candidate_rows_paginated(
    db: Session,
    *,
    batch_size: int,
    after_url_id: int | None,
    include_suppressed: bool,
    claim_expired_before: datetime,
) -> list[object]:
    query = _candidate_query(
        db,
        include_suppressed=include_suppressed,
        claim_expired_before=claim_expired_before,
    )
    if after_url_id is not None:
        query = query.filter(Url.id > after_url_id)
    return query.order_by(Url.id.asc()).limit(batch_size).all()


def claim_url(
    db: Session,
    *,
    url_id: int,
    claimed_at: datetime,
    claim_expired_before: datetime,
    expected_state: str,
    expected_last_attempted_at: datetime | None,
) -> bool:
    """Atomically acquire and commit a durable lease before network I/O."""

    result = db.execute(
        update(Url)
        .where(
            Url.id == url_id,
            Url.is_deleted.is_(False),
            Url.state == expected_state,
            (
                Url.last_attempted_at.is_(None)
                if expected_last_attempted_at is None
                else Url.last_attempted_at == expected_last_attempted_at
            ),
            _claim_is_available(claim_expired_before),
        )
        .values(state="inflight", last_attempted_at=claimed_at)
        .execution_options(synchronize_session="fetch")
    )
    claimed = result.rowcount == 1
    # The commit is the claim-write lease boundary: no claim transaction
    # or claim row lock is held across capture network I/O. A caller may still
    # autobegin an unrelated read transaction during execution.
    db.commit()
    if not claimed:
        db.expire_all()
    return claimed


def park_expired_unsafe_post_claims(
    db: Session,
    *,
    claim_expired_before: datetime,
) -> int:
    """Move unknown-outcome unsafe POST leases to manual review."""

    result = db.execute(
        update(Url)
        .where(
            Url.is_deleted.is_(False),
            Url.state == "inflight",
            Url.request_body_id.is_not(None),
            Url.request_retry_safe.is_(False),
            db_or(
                Url.last_attempted_at.is_(None),
                Url.last_attempted_at <= claim_expired_before,
            ),
        )
        .values(
            state="pending_human",
            last_error_kind="unsafe_post_outcome_unknown",
        )
        .execution_options(synchronize_session="fetch")
    )
    parked = int(result.rowcount or 0)
    # Even a zero-row UPDATE opens a write transaction on SQLite; close this
    # recovery boundary before projection or network execution.
    db.commit()
    return parked


def _claim_is_available(claim_expired_before: datetime):
    return db_or(
        Url.state != "inflight",
        db_and(
            db_or(
                Url.last_attempted_at.is_(None),
                Url.last_attempted_at <= claim_expired_before,
            ),
            db_or(
                Url.request_body_id.is_(None),
                Url.request_retry_safe.is_(True),
            ),
        ),
    )


def _candidate_query(
    db: Session,
    *,
    include_suppressed: bool,
    claim_expired_before: datetime,
):
    query = (
        db.query(Url, FullDomain, ApexDomain)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .filter(
            Url.is_deleted.is_(False),
            _claim_is_available(claim_expired_before),
        )
    )
    if include_suppressed:
        return query
    return query.filter(
        db_or(ApexDomain.status.is_(None), ApexDomain.status.notin_(["banned", "paused"])),
        Url.state.notin_(OVERRIDE_URL_STATES),
    )


__all__ = [
    "candidate_rows",
    "candidate_rows_paginated",
    "claim_url",
    "frontier_rows_for_url_ids",
    "park_expired_unsafe_post_claims",
]
