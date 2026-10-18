"""Read the single current effective label for each URL."""

from __future__ import annotations

from sqlalchemy import false
from sqlalchemy.orm import Query, Session

from aichiver.db.models import TopicPageLabelRecord


def authoritative_page_labels_query(
    db: Session, *, url_ids: tuple[int, ...] | None = None,
) -> Query[TopicPageLabelRecord]:
    query = db.query(TopicPageLabelRecord)
    if url_ids is not None:
        query = query.filter(TopicPageLabelRecord.url_id.in_(url_ids) if url_ids else false())
    return query


__all__ = ["authoritative_page_labels_query"]
