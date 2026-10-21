"""Durable authoritative page-D observations for runtime composition."""

from __future__ import annotations

from sqlalchemy.orm import Session

from aichiver.crawl.learning.authoritative_labels import authoritative_page_labels_query
from aichiver.crawl.learning.label_authority import PageLabelSource, page_label_probabilities
from aichiver.page_reward import (
    PageRewardObservation,
    PageRewardSource,
)


def resolve_authoritative_page_rewards(
    db: Session,
    url_ids: tuple[int, ...],
) -> tuple[PageRewardObservation | None, ...]:
    """Resolve the current valid label per URL.

    The result is aligned exactly with the requested tuple, including duplicate
    IDs and ``None`` for unlabeled URLs.  This query intentionally has no join
    to mutable frontier projections; value and trust come only from the
    current label row.
    """

    if not url_ids:
        return ()
    rows = authoritative_page_labels_query(db, url_ids=tuple(dict.fromkeys(url_ids))).all()
    observations = {
        row.url_id: PageRewardObservation(
            value=sum(page_label_probabilities(row.label)[:2]),
            trust=1.0 if row.source is PageLabelSource.HUMAN else row.confidence,
            source=PageRewardSource(row.source.value),
            authority_label_id=row.id,
            class_probabilities=page_label_probabilities(row.label),
        )
        for row in rows if row.label is not None
    }
    return tuple(observations.get(url_id) for url_id in url_ids)


__all__ = [
    "resolve_authoritative_page_rewards",
]
