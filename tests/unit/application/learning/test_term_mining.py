from __future__ import annotations

from datetime import UTC, datetime, timedelta

from aichiver.application.learning.label_authority import (
    PageLabelSource,
    page_label_source_code,
)
from aichiver.application.learning.term_mining import (
    _authoritative_page_labels,
    _lexicon_snapshot,
    _readable_text_from_artifact_bytes,
    _stability_contract_digest,
)
from aichiver.db.enums import TopicPageLabel
from aichiver.db.models import TopicPageLabelRecord
from aichiver.learning.topic.term_mining import TermMiningParameters
from aichiver.learning.topic.profile import TopicProfile


def test_mining_job_decodes_non_utf8_html_before_scoring() -> None:
    raw = '<meta charset="Shift_JIS"><p>マリみて物語</p>'.encode("shift_jis")

    assert "マリみて" in (_readable_text_from_artifact_bytes(raw) or "")


def test_term_mining_uses_human_then_same_source_recency_authority() -> None:
    now = datetime(2026, 8, 23, tzinfo=UTC)
    rows = [
        _label(2, 10, TopicPageLabel.STRONG, "llm", now + timedelta(days=30)),
        _label(1, 10, TopicPageLabel.IRRELEVANT, "human", now),
        _label(4, 11, TopicPageLabel.WEAK, "llm", now),
        _label(3, 11, TopicPageLabel.STRONG, "llm", now),
    ]

    selected = _authoritative_page_labels(_Db(rows), [10, 11])

    assert selected == {
        10: TopicPageLabel.IRRELEVANT,
        11: TopicPageLabel.WEAK,
    }


def test_lexicon_generation_changes_when_same_size_vocabulary_changes() -> None:
    first = TopicProfile(
        canonical_name="topic",
        aliases=(),
        transliterations=(),
        negative_terms=(),
        seed_urls=(),
        approved_terms=("alpha",),
    )
    second = TopicProfile(
        canonical_name="topic",
        aliases=(),
        transliterations=(),
        negative_terms=(),
        seed_urls=(),
        approved_terms=("beta",),
    )

    first_snapshot = _lexicon_snapshot(first)
    second_snapshot = _lexicon_snapshot(second)

    assert first_snapshot.generation != second_snapshot.generation
    assert first_snapshot.digest != second_snapshot.digest
    params = TermMiningParameters()
    assert _stability_contract_digest(first_snapshot, params) == (
        _stability_contract_digest(first_snapshot, params)
    )
    assert _stability_contract_digest(first_snapshot, params) != (
        _stability_contract_digest(second_snapshot, params)
    )
    assert _stability_contract_digest(first_snapshot, params) != (
        _stability_contract_digest(
            first_snapshot,
            TermMiningParameters(min_positive_doc_freq=4),
        )
    )
    assert _stability_contract_digest(first_snapshot, params) != (
        _stability_contract_digest(
            first_snapshot,
            params,
            per_corpus_limit=1000,
        )
    )


def _label(
    row_id: int,
    url_id: int,
    label: TopicPageLabel,
    source: str,
    created_at: datetime,
) -> TopicPageLabelRecord:
    return TopicPageLabelRecord(
        id=row_id,
        url_id=url_id,
        label=label,
        source_code=page_label_source_code(PageLabelSource(source)),
        created_at=created_at,
    )


class _Query:
    def __init__(self, rows: list[TopicPageLabelRecord]) -> None:
        self._rows = rows

    def filter(self, *_args):
        return self

    def order_by(self, *_args):
        return self

    def all(self) -> list[TopicPageLabelRecord]:
        return self._rows


class _Db:
    def __init__(self, rows: list[TopicPageLabelRecord]) -> None:
        self._rows = rows

    def query(self, model: object) -> _Query:
        assert model is TopicPageLabelRecord
        return _Query(self._rows)
