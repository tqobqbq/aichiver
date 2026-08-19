from __future__ import annotations

import math

import pytest

from aichiver.learning.topic.term_mining import (
    CORPUS_NOT_READY,
    INSUFFICIENT_POSITIVE_DOCUMENT_FREQUENCY,
    LOW_INTERNAL_COHESION,
    MinedDocument,
    NOT_OBSERVED,
    OUTSIDE_TOP_K,
    TermMiningParameters,
    mine_term_report,
    weighted_log_odds_z,
)
from aichiver.extract.primitives.lexical import normalize_text


def _doc(text: str, score: int) -> MinedDocument:
    return MinedDocument(text=text, topic_score=score, document_key=text)


def _mine_terms(documents: list[MinedDocument], params: TermMiningParameters):
    return list(mine_term_report(documents, params).selected_terms)


def _outcome(report, term: str):
    key = normalize_text(term)
    return next((outcome for outcome in report.outcomes if outcome.term == key), None)


def test_weighted_log_odds_positive_when_term_favors_positive_corpus() -> None:
    z = weighted_log_odds_z(positive_freq=40, background_freq=1, positive_total=50, background_total=50, prior=0.01)
    assert z > 0


def test_weighted_log_odds_symmetry_sign_flips() -> None:
    forward = weighted_log_odds_z(
        positive_freq=40,
        background_freq=2,
        positive_total=50,
        background_total=50,
        prior=0.5,
    )
    reverse = weighted_log_odds_z(
        positive_freq=2,
        background_freq=40,
        positive_total=50,
        background_total=50,
        prior=0.5,
    )
    assert forward == pytest.approx(-reverse, rel=1e-9)


def test_weighted_log_odds_rarer_evidence_has_smaller_magnitude() -> None:
    strong = weighted_log_odds_z(
        positive_freq=40,
        background_freq=1,
        positive_total=50,
        background_total=50,
        prior=0.5,
    )
    weak = weighted_log_odds_z(positive_freq=4, background_freq=1, positive_total=50, background_total=50, prior=0.5)
    assert abs(strong) > abs(weak)


def test_mine_terms_surfaces_word_that_marks_positive_corpus() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=10)
    docs = [
        _doc("marimite yamayurikai student council story", 90) for _ in range(6)
    ]
    docs += [_doc("generic unrelated shopping cart checkout", 5) for _ in range(6)]

    terms = {t.term: t for t in _mine_terms(docs, params)}

    assert "marimite" in terms
    assert terms["marimite"].positive_doc_freq >= 3
    assert terms["marimite"].positive_occurrences == 6
    assert terms["marimite"].background_occurrences == 0
    assert terms["marimite"].score > 0


def test_mine_terms_compares_occurrence_counts_in_both_corpora() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=10)
    docs = [
        _doc("common common common common topical", 90) for _ in range(6)
    ]
    docs += [
        _doc("common common common common unrelated", 5) for _ in range(6)
    ]

    terms = {term.term for term in _mine_terms(docs, params)}

    assert "topical" in terms
    assert "common" not in terms


def test_mine_terms_requires_rare_background_document_rate() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=10)
    docs = [_doc("topic topic topic", 90) for _ in range(6)]
    docs += [_doc("topic topic", 5) for _ in range(6)]

    assert "topic" not in {term.term for term in _mine_terms(docs, params)}


def test_mine_terms_needs_background_evidence() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3)
    docs = [_doc("marimite story", 90) for _ in range(6)]

    assert _mine_terms(docs, params) == []


def test_mine_terms_requires_independent_document_support() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=10)
    docs = [_doc("repeated repeated repeated marimite", 90)]
    docs += [_doc("marimite yamayurikai", 90) for _ in range(2)]
    docs += [_doc("noise", 5) for _ in range(3)]

    terms = {term.term: term for term in _mine_terms(docs, params)}

    assert "repeated" not in terms
    assert "marimite" in terms
    assert terms["marimite"].positive_doc_freq == 3


def test_mine_terms_supports_unicode_words_in_spaced_scripts() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=10)
    docs = [_doc("маримите розарий история", 90) for _ in range(4)]
    docs += [_doc("магазин корзина доставка", 5) for _ in range(4)]

    terms = {t.term for t in _mine_terms(docs, params)}

    assert "розарий" in terms
    assert "корзина" not in terms


def test_mine_terms_ignores_documents_in_the_grey_band() -> None:
    params = TermMiningParameters(positive_threshold=70, background_threshold=20, min_positive_doc_freq=2)
    docs = [_doc("greyband marimite", 50) for _ in range(5)]  # neither corpus
    docs += [_doc("marimite yamayurikai", 90) for _ in range(3)]
    docs += [_doc("noise page", 5) for _ in range(3)]

    terms = {t.term for t in _mine_terms(docs, params)}
    # greyband-only word never reaches the positive corpus
    assert "greyband" not in terms


def test_mine_terms_discovers_cjk_ngram_with_free_boundaries() -> None:
    params = TermMiningParameters(
        min_positive_doc_freq=3,
        min_grapheme_ngram=2,
        max_grapheme_ngram=4,
        min_boundary_entropy=0.5,
        top_k=20,
    )
    # 玛丽美帆 appears surrounded by DIFFERENT characters each time -> free boundaries;
    # its sub-grams (玛丽美, 丽美帆, ...) each have one locked side and must be rejected.
    positive_bodies = [
        "今天玛丽美帆很好",
        "看到玛丽美帆真棒",
        "喜欢玛丽美帆故事",
        "阅读玛丽美帆漫画",
    ]
    docs = [_doc(body, 90) for body in positive_bodies]
    docs += [_doc("购物车结账页面", 5) for _ in range(4)]

    terms = {t.term: t for t in _mine_terms(docs, params)}

    assert "玛丽美帆" in terms
    assert terms["玛丽美帆"].kind == "no_space"
    # sub-grams have a locked boundary (zero accessor variety) -> rejected
    assert "玛丽美" not in terms
    assert "丽美帆" not in terms


def test_mine_terms_accepts_standalone_no_space_run() -> None:
    params = TermMiningParameters(
        min_positive_doc_freq=3,
        min_grapheme_ngram=2,
        max_grapheme_ngram=4,
        min_boundary_entropy=0.5,
    )
    docs = [_doc("玛丽美帆", 90) for _ in range(4)]
    docs += [_doc("购物车结账", 5) for _ in range(4)]

    terms = {term.term: term for term in _mine_terms(docs, params)}

    assert "玛丽美帆" in terms
    assert terms["玛丽美帆"].boundary_entropy == float("inf")


def test_mine_terms_handles_thai_no_space_runs() -> None:
    params = TermMiningParameters(
        min_positive_doc_freq=3,
        min_grapheme_ngram=2,
        max_grapheme_ngram=4,
    )
    docs = [_doc("ภาษา", 90) for _ in range(4)]
    docs += [_doc("ร้านค้า", 5) for _ in range(4)]

    terms = {term.term for term in _mine_terms(docs, params)}

    assert "ภาษา" in terms


def test_mine_terms_keeps_mixed_no_space_run_together() -> None:
    params = TermMiningParameters(
        min_positive_doc_freq=3,
        min_grapheme_ngram=3,
        max_grapheme_ngram=3,
        min_boundary_entropy=0.0,
        top_k=20,
    )
    docs = [_doc("第2章", 90) for _ in range(4)]
    docs += [_doc("购物车结账", 5) for _ in range(4)]

    terms = {term.term for term in _mine_terms(docs, params)}

    assert "第2章" in terms


def test_mine_terms_never_labels_pure_word_ngram_as_no_space() -> None:
    params = TermMiningParameters(
        min_positive_doc_freq=3,
        min_grapheme_ngram=3,
        max_grapheme_ngram=3,
        min_boundary_entropy=0.0,
        top_k=100,
    )
    positive = [
        _doc("甲afoob乙", 90),
        _doc("丙cfooc丁", 90),
        _doc("戊efood己", 90),
        _doc("庚gfooh辛", 90),
    ]
    docs = positive + [_doc("购物车结账页面", 5) for _ in range(4)]

    report = mine_term_report(docs, params)

    outcome = _outcome(report, "foo")
    assert outcome is None or outcome.kind != "no_space"


def test_mine_terms_rejects_cjk_ngram_locked_inside_a_fixed_context() -> None:
    # 美帆 always appears glued inside 玛丽美帆X -> low boundary entropy on the left
    params = TermMiningParameters(
        min_positive_doc_freq=3,
        min_grapheme_ngram=2,
        max_grapheme_ngram=2,
        min_boundary_entropy=1.0,
        top_k=20,
    )
    docs = [_doc("玛丽美帆好", 90) for _ in range(3)]
    docs += [_doc("玛丽美帆棒", 90) for _ in range(3)]
    docs += [_doc("其它内容", 5) for _ in range(3)]

    terms = {t.term for t in _mine_terms(docs, params)}
    # 丽美 is always preceded by 玛 and followed by 帆 -> zero-entropy boundaries -> rejected
    assert "丽美" not in terms


def test_mine_terms_treats_complete_cjk_run_edges_as_word_boundaries() -> None:
    params = TermMiningParameters(
        min_positive_doc_freq=3,
        min_grapheme_ngram=2,
        max_grapheme_ngram=4,
        min_boundary_entropy=0.5,
        top_k=20,
    )
    docs = [_doc("玛丽美帆", 90) for _ in range(4)]
    docs += [_doc("购物车结账", 5) for _ in range(4)]

    terms = {term.term for term in _mine_terms(docs, params)}

    assert "玛丽美帆" in terms
    assert "玛丽美" not in terms
    assert "丽美帆" not in terms
    assert "丽美" not in terms


def test_mine_terms_is_deterministic_and_top_k_bounded() -> None:
    params = TermMiningParameters(min_positive_doc_freq=2, top_k=3)
    docs = [
        _doc(f"alpha beta gamma delta epsilon term{i % 4}", 90)
        for i in range(8)
    ]
    docs += [_doc("noise", 5) for _ in range(4)]

    first = _mine_terms(docs, params)
    second = _mine_terms(list(reversed(docs)), params)

    assert [t.term for t in first] == [t.term for t in second]
    assert len(first) <= 3
    # sorted by score descending
    assert all(first[i].score >= first[i + 1].score for i in range(len(first) - 1))


def test_mine_terms_empty_positive_corpus_returns_nothing() -> None:
    params = TermMiningParameters()
    docs = [_doc("only background", 5) for _ in range(5)]
    assert _mine_terms(docs, params) == []


def test_mining_report_discovers_word_phrases_with_split_pmi() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=100)
    docs = [_doc(f"lillian academy story volume{i}", 90) for i in range(6)]
    docs += [_doc(f"generic checkout shipping page{i}", 5) for i in range(6)]

    outcome = _outcome(mine_term_report(docs, params), "lillian academy")

    assert outcome is not None
    assert outcome.qualified is True
    assert outcome.kind == "phrase"
    assert outcome.evidence is not None
    assert outcome.evidence.internal_cohesion > 0.0


def test_split_pmi_uses_length_matched_sequence_opportunities() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=100)
    docs = [_doc("alpha beta gamma", 90) for _ in range(3)]
    docs += [_doc("unrelated checkout shipping", 5) for _ in range(3)]

    outcome = _outcome(mine_term_report(docs, params), "alpha beta")

    assert outcome is not None and outcome.evidence is not None
    # P(term)=3/6, P(alpha)=P(beta)=3/9, so PMI is log2(4.5).
    assert outcome.evidence.internal_cohesion == pytest.approx(math.log2(4.5))


def test_mining_report_rejects_accidental_phrase_by_internal_cohesion() -> None:
    params = TermMiningParameters(
        min_positive_doc_freq=3,
        min_internal_cohesion=0.0,
        top_k=100,
    )
    docs = [
        _doc("alpha alpha alpha alpha alpha beta beta beta beta beta topic", 90)
        for _ in range(4)
    ]
    docs += [_doc("unrelated checkout", 5) for _ in range(4)]

    outcome = _outcome(mine_term_report(docs, params), "alpha beta")

    assert outcome is not None
    assert outcome.qualified is False
    assert outcome.reason == LOW_INTERNAL_COHESION
    assert outcome.evidence is not None
    assert outcome.evidence.internal_cohesion < 0.0


def test_mining_report_discovers_eight_grapheme_no_space_term() -> None:
    term = "甲乙丙丁戊己庚辛"
    docs = [_doc(term, 90) for _ in range(4)]
    docs += [_doc("购物车结账页面", 5) for _ in range(4)]

    outcome = _outcome(mine_term_report(
        docs,
        TermMiningParameters(min_positive_doc_freq=3, top_k=100),
    ), term)

    assert outcome is not None
    assert outcome.qualified is True
    assert outcome.kind == "no_space"
    assert outcome.evidence is not None
    assert outcome.evidence.boundary_entropy == float("inf")


def test_top_k_is_queue_selection_not_negative_evidence() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=1)
    docs = [_doc("alpha beta gamma zeta", 90) for _ in range(5)]
    docs += [_doc("unrelated checkout", 5) for _ in range(5)]

    report = mine_term_report(docs, params, tracked_terms=("zeta", "missing"))
    outside = _outcome(report, "zeta")
    missing = _outcome(report, "missing")

    assert len(report.selected_terms) == 1
    assert outside is not None
    assert outside.qualified is True
    assert outside.selected is False
    assert outside.reason == OUTSIDE_TOP_K
    assert missing is not None
    assert missing.reason == NOT_OBSERVED


def test_corpus_not_ready_has_explicit_outcome_without_candidates() -> None:
    report = mine_term_report(
        [_doc("rosarium story", 90)],
        TermMiningParameters(),
        tracked_terms=("rosarium",),
    )

    assert report.corpus_ready is False
    assert report.selected_terms == ()
    outcome = _outcome(report, "rosarium")
    assert outcome is not None
    assert outcome.reason == CORPUS_NOT_READY


def test_background_only_vocabulary_is_streamed_except_tracked_terms() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=20)
    docs = [_doc("signal", 90) for _ in range(4)]
    docs += [_doc(f"backgroundword{index}", 5) for index in range(200)]

    untracked = mine_term_report(docs, params)
    tracked = mine_term_report(
        docs,
        params,
        tracked_terms=("backgroundword17",),
    )

    assert untracked.first_pass_candidate_count == 1
    assert tracked.first_pass_candidate_count == 2
    outcome = _outcome(tracked, "backgroundword17")
    assert outcome is not None and outcome.evidence is not None
    assert outcome.reason == INSUFFICIENT_POSITIVE_DOCUMENT_FREQUENCY
    assert outcome.evidence.positive_doc_freq == 0
    assert outcome.evidence.background_doc_freq == 1


def test_fixed_fold_stability_uses_disjoint_document_keys() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=20)
    docs = [
        MinedDocument("rosarium story", 90, document_key=f"positive-{index}")
        for index in range(60)
    ]
    docs += [
        MinedDocument("generic checkout", 5, document_key=f"background-{index}")
        for index in range(60)
    ]

    outcome = _outcome(mine_term_report(docs, params), "rosarium")

    assert outcome is not None and outcome.evidence is not None
    assert outcome.evidence.eligible_fold_count == params.fixed_fold_count
    assert outcome.evidence.qualified_fold_count == params.fixed_fold_count
    assert outcome.evidence.fixed_fold_stable is True
