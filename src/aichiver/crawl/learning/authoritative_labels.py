"""Single SQL projection for authoritative append-only page labels."""

from __future__ import annotations

from sqlalchemy import false, func, select
from sqlalchemy.orm import Query, Session

from aichiver.db.models import TopicPageLabelRecord


def authoritative_page_labels_query(
    db: Session,
    *,
    url_ids: tuple[int, ...] | None = None,
) -> Query[TopicPageLabelRecord]:
    """Return one human-first, newest-within-source row per selected URL."""

    ranked_statement = select(
        TopicPageLabelRecord.id.label("label_id"),
        func.row_number()
        .over(
            partition_by=TopicPageLabelRecord.url_id,
            order_by=(
                TopicPageLabelRecord.source.desc(),
                TopicPageLabelRecord.created_at.desc(),
                TopicPageLabelRecord.id.desc(),
            ),
        )
        .label("authority_position"),
    )
    if url_ids is not None:
        ranked_statement = ranked_statement.where(
            TopicPageLabelRecord.url_id.in_(url_ids)
            if url_ids
            else false()
        )
    ranked = ranked_statement.subquery()
    return (
        db.query(TopicPageLabelRecord)
        .join(ranked, ranked.c.label_id == TopicPageLabelRecord.id)
        .filter(ranked.c.authority_position == 1)
    )


__all__ = ["authoritative_page_labels_query"]
