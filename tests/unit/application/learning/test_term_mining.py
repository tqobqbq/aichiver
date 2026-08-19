from __future__ import annotations

from aichiver.application.learning.term_mining import (
    _lexicon_snapshot,
    _readable_text_from_artifact_bytes,
    _stability_contract_digest,
)

from aichiver.learning.topic.term_mining import TermMiningParameters

from aichiver.learning.topic.profile import TopicProfile


def test_mining_job_decodes_non_utf8_html_before_scoring() -> None:
    raw = '<meta charset="Shift_JIS"><p>マリみて物語</p>'.encode("shift_jis")

    assert "マリみて" in (_readable_text_from_artifact_bytes(raw) or "")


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
