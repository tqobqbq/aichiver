from __future__ import annotations

import math

import pytest

from webarchiver.scoring.term_mining import (
    MinedDocument,
    TermMiningParameters,
    mine_terms,
    weighted_log_odds_z,
)


def _doc(text: str, score: int) -> MinedDocument:
    return MinedDocument(text=text, topic_score=score)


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

    terms = {t.term: t for t in mine_terms(docs, params)}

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

    terms = {term.term for term in mine_terms(docs, params)}

    assert "topical" in terms
    assert "common" not in terms


def test_mine_terms_requires_rare_background_document_rate() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=10)
    docs = [_doc("topic topic topic", 90) for _ in range(6)]
    docs += [_doc("topic topic", 5) for _ in range(6)]

    assert "topic" not in {term.term for term in mine_terms(docs, params)}


def test_mine_terms_needs_background_evidence() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3)
    docs = [_doc("marimite story", 90) for _ in range(6)]

    assert mine_terms(docs, params) == []


def test_mine_terms_requires_independent_document_support() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=10)
    docs = [_doc("repeated repeated repeated marimite", 90)]
    docs += [_doc("marimite yamayurikai", 90) for _ in range(2)]
    docs += [_doc("noise", 5) for _ in range(3)]

    terms = {term.term: term for term in mine_terms(docs, params)}

    assert "repeated" not in terms
    assert "marimite" in terms
    assert terms["marimite"].positive_doc_freq == 3


def test_mine_terms_supports_unicode_words_in_spaced_scripts() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, top_k=10)
    docs = [_doc("маримите розарий история", 90) for _ in range(4)]
    docs += [_doc("магазин корзина доставка", 5) for _ in range(4)]

    terms = {t.term for t in mine_terms(docs, params)}

    assert "розарий" in terms
    assert "корзина" not in terms


def test_mine_terms_ignores_documents_in_the_grey_band() -> None:
    params = TermMiningParameters(positive_threshold=70, background_threshold=20, min_positive_doc_freq=2)
    docs = [_doc("greyband marimite", 50) for _ in range(5)]  # neither corpus
    docs += [_doc("marimite yamayurikai", 90) for _ in range(3)]
    docs += [_doc("noise page", 5) for _ in range(3)]

    terms = {t.term for t in mine_terms(docs, params)}
    # greyband-only word never reaches the positive corpus
    assert "greyband" not in terms


def test_mine_terms_discovers_cjk_ngram_with_free_boundaries() -> None:
    params = TermMiningParameters(
        min_positive_doc_freq=3,
        min_cjk_ngram=2,
        max_cjk_ngram=4,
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

    terms = {t.term: t for t in mine_terms(docs, params)}

    assert "玛丽美帆" in terms
    assert terms["玛丽美帆"].kind == "cjk"
    # sub-grams have a locked boundary (zero accessor variety) -> rejected
    assert "玛丽美" not in terms
    assert "丽美帆" not in terms


def test_mine_terms_accepts_standalone_no_space_run() -> None:
    params = TermMiningParameters(
        min_positive_doc_freq=3,
        min_cjk_ngram=2,
        max_cjk_ngram=4,
        min_boundary_entropy=0.5,
    )
    docs = [_doc("玛丽美帆", 90) for _ in range(4)]
    docs += [_doc("购物车结账", 5) for _ in range(4)]

    terms = {term.term: term for term in mine_terms(docs, params)}

    assert "玛丽美帆" in terms
    assert terms["玛丽美帆"].boundary_entropy == float("inf")


def test_mine_terms_handles_thai_no_space_runs() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, min_cjk_ngram=2, max_cjk_ngram=4)
    docs = [_doc("ภาษา", 90) for _ in range(4)]
    docs += [_doc("ร้านค้า", 5) for _ in range(4)]

    terms = {term.term for term in mine_terms(docs, params)}

    assert "ภาษา" in terms


def test_mine_terms_rejects_cjk_ngram_locked_inside_a_fixed_context() -> None:
    # 美帆 always appears glued inside 玛丽美帆X -> low boundary entropy on the left
    params = TermMiningParameters(
        min_positive_doc_freq=3,
        min_cjk_ngram=2,
        max_cjk_ngram=2,
        min_boundary_entropy=1.0,
        top_k=20,
    )
    docs = [_doc("玛丽美帆好", 90) for _ in range(3)]
    docs += [_doc("玛丽美帆棒", 90) for _ in range(3)]
    docs += [_doc("其它内容", 5) for _ in range(3)]

    terms = {t.term for t in mine_terms(docs, params)}
    # 丽美 is always preceded by 玛 and followed by 帆 -> zero-entropy boundaries -> rejected
    assert "丽美" not in terms


def test_mine_terms_treats_complete_cjk_run_edges_as_word_boundaries() -> None:
    params = TermMiningParameters(
        min_positive_doc_freq=3,
        min_cjk_ngram=2,
        max_cjk_ngram=4,
        min_boundary_entropy=0.5,
        top_k=20,
    )
    docs = [_doc("玛丽美帆", 90) for _ in range(4)]
    docs += [_doc("购物车结账", 5) for _ in range(4)]

    terms = {term.term for term in mine_terms(docs, params)}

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

    first = mine_terms(docs, params)
    second = mine_terms(list(reversed(docs)), params)

    assert [t.term for t in first] == [t.term for t in second]
    assert len(first) <= 3
    # sorted by score descending
    assert all(first[i].score >= first[i + 1].score for i in range(len(first) - 1))


def test_mine_terms_empty_positive_corpus_returns_nothing() -> None:
    params = TermMiningParameters()
    docs = [_doc("only background", 5) for _ in range(5)]
    assert mine_terms(docs, params) == []
