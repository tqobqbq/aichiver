from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime

import pytest

from aichiver.application.learning.label_authority import page_label_source_code
from aichiver.application.learning.page_rewards import (
    DatabaseAuthoritativePageRewardResolver,
    resolve_authoritative_page_rewards,
)
from aichiver.db.enums import TopicPageLabel
from aichiver.db.models import TopicPageLabelRecord
from aichiver.page_reward import PageRewardSource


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
    assert result[0].value == 0.4
    assert result[0].trust == 0.65
    assert result[0].source is PageRewardSource.LLM
    assert result[0].authority_label_id == 10
    assert result[2].value == 1.0
    assert result[2].trust == 1.0
    assert result[2].source is PageRewardSource.HUMAN


def test_session_owning_adapter_implements_the_neutral_runtime_port() -> None:
    db = _Db(
        [
            _row(
                row_id=4,
                url_id=7,
                label=TopicPageLabel.IRRELEVANT,
                source="human",
                sample_weight=1.0,
            )
        ]
    )
    resolver = DatabaseAuthoritativePageRewardResolver(
        lambda: nullcontext(db)  # type: ignore[arg-type]
    )

    (observation,) = resolver.resolve_authoritative_page_rewards((7,))

    assert observation is not None
    assert observation.value == 0.0
    assert observation.authoritative is True


def test_batch_resolver_validates_the_exact_tuple_contract_without_querying() -> None:
    db = _Db([])
    assert resolve_authoritative_page_rewards(db, ()) == ()
    assert db.queries == 0
    with pytest.raises(TypeError, match="tuple"):
        resolve_authoritative_page_rewards(db, [1])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="url_id"):
        resolve_authoritative_page_rewards(db, (True,))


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
        source_code=page_label_source_code(source),
        confidence=sample_weight,
        feature_blob=b"placeholder feature blob",
        provider="test",
        model=None if source == "human" else "test-model",
        prompt_version="test-v1",
        reason_codes_json=["test"],
        evidence_json=[],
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
