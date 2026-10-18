from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from aichiver.crawl.learning.label_authority import PAGE_LABEL_TARGETS, authoritative_page_label, page_label_target
from aichiver.db.enums import PageLabelSource, TopicPageLabel


@dataclass(frozen=True)
class _Fact:
    id: int
    created_at: datetime
    label: TopicPageLabel
    source: PageLabelSource


_NOW = datetime(2026, 8, 23, tzinfo=UTC)


def test_page_label_targets_are_fixed_and_abstain_is_not_gold() -> None:
    assert PAGE_LABEL_TARGETS == {TopicPageLabel.STRONG: 1.0, TopicPageLabel.WEAK: 0.4, TopicPageLabel.IRRELEVANT: 0.0}
    assert page_label_target("weak") == 0.4
    with pytest.raises(ValueError):
        page_label_target("abstain")


def test_latest_valid_label_replaces_old_label_regardless_of_source() -> None:
    human = _Fact(1, _NOW, TopicPageLabel.WEAK, PageLabelSource.HUMAN)
    newer_llm = _Fact(2, _NOW + timedelta(days=30), TopicPageLabel.STRONG, PageLabelSource.LLM)

    assert authoritative_page_label((newer_llm, human)) is newer_llm


def test_same_authority_uses_created_at_then_id() -> None:
    llm = PageLabelSource.LLM
    earlier = _Fact(9, _NOW, TopicPageLabel.STRONG, llm)
    later_low_id = _Fact(1, _NOW + timedelta(seconds=1), TopicPageLabel.IRRELEVANT, llm)
    later_high_id = _Fact(2, _NOW + timedelta(seconds=1), TopicPageLabel.WEAK, llm)

    assert authoritative_page_label((later_low_id, earlier, later_high_id)) is later_high_id
    assert authoritative_page_label(()) is None
