"""Page-label targets and the authority order of append-only label rows.

Consumers never treat the last physical row as truth: every human decision
outranks every LLM decision, then ``(created_at, id)`` breaks ties within the
same source. SQL readers order rows by the same key.
"""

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

    return max(facts, key=lambda fact: (fact.source.code, fact.created_at, fact.id), default=None)


__all__ = [
    "PAGE_LABEL_TARGETS",
    "PageLabelSource",
    "authoritative_page_label",
    "page_label_target",
]
