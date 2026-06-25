from __future__ import annotations

from sqlalchemy import or_ as db_or
from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, FullDomain, TopicFrontierState, Url


def frontier_rows_for_url_ids(db: Session, url_ids: list[int]) -> list[object]:
    return (
        db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
        .filter(Url.id.in_(url_ids), Url.is_deleted.is_(False))
        .all()
    )


def candidate_rows(db: Session, *, batch_size: int, include_suppressed: bool) -> list[object]:
    query = _candidate_query(db, include_suppressed=include_suppressed)
    return query.order_by(TopicFrontierState.topic_score.desc().nullslast(), Url.id.asc()).limit(batch_size).all()


def candidate_rows_paginated(
    db: Session,
    *,
    batch_size: int,
    after_url_id: int | None,
    include_suppressed: bool,
) -> list[object]:
    query = _candidate_query(db, include_suppressed=include_suppressed)
    if after_url_id is not None:
        query = query.filter(Url.id > after_url_id)
    return query.order_by(Url.id.asc()).limit(batch_size).all()


def _candidate_query(db: Session, *, include_suppressed: bool):
    query = (
        db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
        .filter(Url.is_deleted.is_(False))
    )
    if include_suppressed:
        return query
    return query.filter(
        db_or(ApexDomain.status.is_(None), ApexDomain.status.notin_(["banned", "paused"])),
        db_or(TopicFrontierState.id.is_(None), TopicFrontierState.suppression_reason.is_(None)),
        db_or(TopicFrontierState.id.is_(None), TopicFrontierState.crawl_status.in_(("queued", "retry", "revisit"))),
    )


__all__ = ["candidate_rows", "candidate_rows_paginated", "frontier_rows_for_url_ids"]
