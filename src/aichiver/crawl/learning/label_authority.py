"""Current page-label classification and its separate operational utility."""

from __future__ import annotations


from sqlalchemy.orm import Query, Session

from aichiver.db.enums import PageLabelSource, TopicPageLabel
from aichiver.db.models import TopicPageLabelRecord

PAGE_LABEL_TARGETS = {TopicPageLabel.STRONG: 1.0, TopicPageLabel.WEAK: 0.4, TopicPageLabel.IRRELEVANT: 0.0}

def page_label_target(label: TopicPageLabel | str) -> float:
    """Return the fixed ordinal target; ``abstain`` has none."""

    return PAGE_LABEL_TARGETS[TopicPageLabel(label)]


def authoritative_page_labels_query(
    db: Session, *, url_ids: tuple[int, ...],
) -> Query[TopicPageLabelRecord]:
    """Read the single current effective label for each requested URL."""
    return db.query(TopicPageLabelRecord).filter(TopicPageLabelRecord.url_id.in_(url_ids))


def page_label_probabilities(label: TopicPageLabel | str) -> tuple[float, float, float]:
    """Independent categorical target in strong, weak, irrelevant order."""

    selected = TopicPageLabel(label)
    return tuple(float(selected is item) for item in (
        TopicPageLabel.STRONG, TopicPageLabel.WEAK, TopicPageLabel.IRRELEVANT,
    ))


__all__ = [
    "PAGE_LABEL_TARGETS",
    "PageLabelSource",
    "authoritative_page_labels_query",
    "page_label_target",
    "page_label_probabilities",
]
