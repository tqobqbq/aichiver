"""Current page-label classification and its separate operational utility."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TypeVar

from aichiver.db.enums import PageLabelSource, TopicPageLabel

PAGE_LABEL_TARGETS = {TopicPageLabel.STRONG: 1.0, TopicPageLabel.WEAK: 0.4, TopicPageLabel.IRRELEVANT: 0.0}

_Fact = TypeVar("_Fact")


def page_label_target(label: TopicPageLabel | str) -> float:
    """Return the fixed ordinal target; ``abstain`` has none."""

    return PAGE_LABEL_TARGETS[TopicPageLabel(label)]


def authoritative_page_label(facts: Iterable[_Fact]) -> _Fact | None:
    """Select the authoritative label fact, or ``None`` without labels."""

    return max(facts, key=lambda fact: (fact.created_at, fact.id), default=None)


def page_label_probabilities(label: TopicPageLabel | str) -> tuple[float, float, float]:
    """Independent categorical target in strong, weak, irrelevant order."""

    selected = TopicPageLabel(label)
    return tuple(float(selected is item) for item in (
        TopicPageLabel.STRONG, TopicPageLabel.WEAK, TopicPageLabel.IRRELEVANT,
    ))


__all__ = [
    "PAGE_LABEL_TARGETS",
    "PageLabelSource",
    "authoritative_page_label",
    "page_label_target",
    "page_label_probabilities",
]
