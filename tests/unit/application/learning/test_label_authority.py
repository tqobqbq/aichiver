from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from aichiver.application.learning.label_authority import (
    PAGE_LABEL_TARGETS,
    PageLabel,
    PageLabelSource,
    authoritative_page_label,
    page_label_source_code,
    page_label_target,
)
from aichiver.db.enums import TopicPageLabel


@dataclass(frozen=True)
class _Fact:
    id: int
    created_at: datetime
    label: object
    source_code: int


_NOW = datetime(2026, 8, 23, tzinfo=UTC)


def test_page_label_targets_are_fixed_and_abstain_is_not_gold() -> None:
    assert PAGE_LABEL_TARGETS == {
        PageLabel.STRONG: 1.0,
        PageLabel.WEAK: 0.4,
        PageLabel.IRRELEVANT: 0.0,
    }
    assert page_label_target(TopicPageLabel.STRONG) == 1.0
    assert page_label_target("weak") == 0.4
    assert page_label_target(PageLabel.IRRELEVANT) == 0.0
    with pytest.raises(ValueError, match="strong, weak, or irrelevant"):
        page_label_target("abstain")


def test_human_always_outranks_a_newer_llm_label() -> None:
    human = _Fact(
        id=1,
        created_at=_NOW,
        label=PageLabel.WEAK,
        source_code=page_label_source_code(PageLabelSource.HUMAN),
    )
    newer_llm = _Fact(
        id=2,
        created_at=_NOW + timedelta(days=30),
        label=PageLabel.STRONG,
        source_code=page_label_source_code(PageLabelSource.LLM),
    )

    assert authoritative_page_label((newer_llm, human)) is human


def test_same_authority_uses_created_at_then_id() -> None:
    llm = page_label_source_code("llm")
    earlier = _Fact(9, _NOW, "strong", llm)
    later_low_id = _Fact(1, _NOW + timedelta(seconds=1), "irrelevant", llm)
    later_high_id = _Fact(2, _NOW + timedelta(seconds=1), "weak", llm)

    assert (
        authoritative_page_label((later_low_id, earlier, later_high_id))
        is later_high_id
    )
    assert authoritative_page_label(()) is None


def test_authority_rejects_nonpersistent_or_ambiguous_facts() -> None:
    with pytest.raises(ValueError, match="aware datetime"):
        authoritative_page_label(
            (_Fact(1, datetime(2026, 8, 23), "strong", page_label_source_code("human")),)
        )
    with pytest.raises(ValueError, match="source code must be 1 or 2"):
        authoritative_page_label((_Fact(1, _NOW, "strong", 3),))
    with pytest.raises(ValueError, match="strong, weak, or irrelevant"):
        authoritative_page_label(
            (_Fact(1, _NOW, "abstain", page_label_source_code("human")),)
        )

    human = page_label_source_code("human")
    first = _Fact(1, _NOW, "strong", human)
    conflicting_duplicate = _Fact(1, _NOW, "irrelevant", human)
    with pytest.raises(ValueError, match="duplicate page label id"):
        authoritative_page_label((first, conflicting_duplicate))
