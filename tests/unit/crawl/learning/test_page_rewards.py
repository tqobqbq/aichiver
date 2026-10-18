from __future__ import annotations

from datetime import UTC, datetime

import pytest

from aichiver.crawl.learning.page_rewards import resolve_authoritative_page_rewards
from aichiver.db.enums import PageLabelSource, TopicPageLabel
from aichiver.db.models import TopicPageLabelRecord
from aichiver.integer_limits import SIGNED_INT32_MIN
from aichiver.page_reward import PageRewardObservation, PageRewardSource


def test_batch_resolver_preserves_order_missing_and_exact_label_trust() -> None:
    human = _row(
        row_id=9,
        url_id=11,
        label=TopicPageLabel.STRONG,
        source="human",
        sample_weight=1.0,
    )
    llm = _row(
        row_id=10,
        url_id=12,
        label=TopicPageLabel.WEAK,
        source="llm",
        sample_weight=0.65,
    )
    db = _Db([human, llm])

    result = resolve_authoritative_page_rewards(db, (12, 99, 11, 12))

    assert len(result) == 4
    assert result[1] is None
    assert result[0] is result[3]
    assert result[0].value == 1.0
    assert result[0].class_probabilities == (0.0, 1.0, 0.0)
    assert result[0].trust == 0.65
    assert result[0].source is PageRewardSource.LLM
    assert result[0].authority_label_id == 10
    assert result[2].value == 1.0
    assert result[2].class_probabilities == (1.0, 0.0, 0.0)
    assert result[2].trust == 1.0
    assert result[2].source is PageRewardSource.HUMAN


def test_an_empty_batch_does_not_query() -> None:
    db = _Db([])
    assert resolve_authoritative_page_rewards(db, ()) == ()
    assert db.queries == 0


def test_batch_resolver_carries_signed_label_and_url_ids() -> None:
    row = _row(
        row_id=SIGNED_INT32_MIN,
        url_id=SIGNED_INT32_MIN,
        label=TopicPageLabel.STRONG,
        source="llm",
        sample_weight=0.5,
    )

    (result,) = resolve_authoritative_page_rewards(_Db([row]), (SIGNED_INT32_MIN,))

    assert result is not None
    assert result.authority_label_id == SIGNED_INT32_MIN
    assert result.trust == 0.5


@pytest.mark.parametrize("label_id", (SIGNED_INT32_MIN, -1, 0))
def test_authoritative_reward_accepts_non_positive_label_ids(label_id: int) -> None:
    observation = PageRewardObservation(
        value=1.0,
        trust=1.0,
        source=PageRewardSource.HUMAN,
        authority_label_id=label_id,
        class_probabilities=(1.0, 0.0, 0.0),
    )

    assert observation.authority_label_id == label_id


def _row(
    *,
    row_id: int,
    url_id: int,
    label: TopicPageLabel,
    source: str,
    sample_weight: float,
) -> TopicPageLabelRecord:
    return TopicPageLabelRecord(
        id=row_id,
        url_id=url_id,
        label=label,
        source=PageLabelSource(source),
        confidence=sample_weight,
        provider="test",
        model=None if source == "human" else "test-model",
        prompt_version="test-v1",
        reason_codes_json=["test"],
        created_at=datetime(2026, 8, 23, tzinfo=UTC),
    )


class _Query:
    def __init__(self, rows: list[TopicPageLabelRecord]) -> None:
        self._rows = rows

    def join(self, *_args: object):
        return self

    def filter(self, *_args: object):
        return self

    def all(self) -> list[TopicPageLabelRecord]:
        return self._rows


class _Db:
    def __init__(self, rows: list[TopicPageLabelRecord]) -> None:
        self._rows = rows
        self.queries = 0

    def query(self, model: object) -> _Query:
        assert model is TopicPageLabelRecord
        self.queries += 1
        return _Query(self._rows)
