from __future__ import annotations

import math

import pytest

from webarchiver.scoring.term_mining import (
    MinedDocument,
    TermMiningParameters,
    mine_terms,
    weighted_log_odds_z,
)


def _doc(text: str, host: str, score: int) -> MinedDocument:
    return MinedDocument(text=text, host=host, topic_score=score)


def test_weighted_log_odds_positive_when_term_favors_positive_corpus() -> None:
    z = weighted_log_odds_z(positive_freq=40, background_freq=1, positive_total=50, background_total=50, prior=0.01)
    assert z > 0


def test_weighted_log_odds_symmetry_sign_flips() -> None:
    forward = weighted_log_odds_z(positive_freq=40, background_freq=2, positive_total=50, background_total=50, prior=0.5)
    reverse = weighted_log_odds_z(positive_freq=2, background_freq=40, positive_total=50, background_total=50, prior=0.5)
    assert forward == pytest.approx(-reverse, rel=1e-9)


def test_weighted_log_odds_rarer_evidence_has_smaller_magnitude() -> None:
    strong = weighted_log_odds_z(positive_freq=40, background_freq=1, positive_total=50, background_total=50, prior=0.5)
    weak = weighted_log_odds_z(positive_freq=4, background_freq=1, positive_total=50, background_total=50, prior=0.5)
    assert abs(strong) > abs(weak)


def test_mine_terms_surfaces_word_that_marks_positive_corpus() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, min_hosts=2, top_k=10)
    docs = [
        _doc("marimite yamayurikai student council story", f"a{i}.example.com" if i % 2 else f"b{i}.example.org", 90)
        for i in range(6)
    ]
    docs += [_doc("generic unrelated shopping cart checkout", f"c{i}.example.net", 5) for i in range(6)]

    terms = {t.term: t for t in mine_terms(docs, params)}

    assert "marimite" in terms
    assert terms["marimite"].positive_doc_freq >= 3
    assert terms["marimite"].host_count >= 2
    assert terms["marimite"].score > 0


def test_mine_terms_compares_occurrence_counts_in_both_corpora() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, min_hosts=2, top_k=10)
    docs = [
        _doc("common common common common topical", f"p{i}.example.com", 90)
        for i in range(6)
    ]
    docs += [
        _doc("common common common common unrelated", f"n{i}.example.net", 5)
        for i in range(6)
    ]

    terms = {term.term for term in mine_terms(docs, params)}

    assert "topical" in terms
    assert "common" not in terms


def test_mine_terms_requires_cross_host_coverage() -> None:
    params = TermMiningParameters(min_positive_doc_freq=2, min_hosts=2, top_k=10)
    # "singlehost" appears in 3 positive docs but all on ONE host -> rejected
    docs = [_doc("singlehost marimite", "only.example.com", 90) for _ in range(3)]
    docs += [_doc("marimite yamayurikai", f"h{i}.example.org", 90) for i in range(3)]
    docs += [_doc("noise", f"n{i}.example.net", 5) for i in range(3)]

    terms = {t.term for t in mine_terms(docs, params)}

    assert "singlehost" not in terms
    assert "marimite" in terms


def test_mine_terms_enforces_per_host_contribution_cap() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, min_hosts=2, max_host_fraction=0.6, top_k=10)
    # "skewed" appears in 9 docs on host A and 1 on host B -> 0.9 fraction > 0.6 cap
    docs = [_doc("skewed term", "a.example.com", 90) for _ in range(9)]
    docs += [_doc("skewed other", "b.example.org", 90)]
    # "balanced" spread evenly
    docs += [_doc("balanced term", f"h{i}.example.net", 90) for i in range(6)]
    docs += [_doc("noise", f"n{i}.example.io", 5) for i in range(6)]

    terms = {t.term for t in mine_terms(docs, params)}

    assert "skewed" not in terms
    assert "balanced" in terms


def test_mine_terms_ignores_documents_in_the_grey_band() -> None:
    params = TermMiningParameters(positive_threshold=70, background_threshold=20, min_positive_doc_freq=2, min_hosts=2)
    docs = [_doc("greyband marimite", f"g{i}.example.com", 50) for i in range(5)]  # neither corpus
    docs += [_doc("marimite yamayurikai", f"h{i}.example.org", 90) for i in range(3)]
    docs += [_doc("noise page", f"n{i}.example.net", 5) for i in range(3)]

    terms = {t.term for t in mine_terms(docs, params)}
    # greyband-only word never reaches the positive corpus
    assert "greyband" not in terms


def test_mine_terms_discovers_cjk_ngram_with_free_boundaries() -> None:
    params = TermMiningParameters(min_positive_doc_freq=3, min_hosts=2, min_cjk_ngram=2, max_cjk_ngram=4, min_boundary_entropy=0.5, top_k=20)
    # 玛丽美帆 appears surrounded by DIFFERENT characters each time -> free boundaries;
    # its sub-grams (玛丽美, 丽美帆, ...) each have one locked side and must be rejected.
    positive_bodies = [
        "今天玛丽美帆很好",
        "看到玛丽美帆真棒",
        "喜欢玛丽美帆故事",
        "阅读玛丽美帆漫画",
    ]
    docs = [_doc(body, f"h{i}.example.com" if i % 2 else f"k{i}.example.org", 90) for i, body in enumerate(positive_bodies)]
    docs += [_doc("购物车结账页面", f"n{i}.example.net", 5) for i in range(4)]

    terms = {t.term: t for t in mine_terms(docs, params)}

    assert "玛丽美帆" in terms
    assert terms["玛丽美帆"].kind == "cjk"
    # sub-grams have a locked boundary (zero accessor variety) -> rejected
    assert "玛丽美" not in terms
    assert "丽美帆" not in terms


def test_mine_terms_rejects_cjk_ngram_locked_inside_a_fixed_context() -> None:
    # 美帆 always appears glued inside 玛丽美帆X -> low boundary entropy on the left
    params = TermMiningParameters(min_positive_doc_freq=3, min_hosts=2, min_cjk_ngram=2, max_cjk_ngram=2, min_boundary_entropy=1.0, top_k=20)
    docs = [_doc("玛丽美帆好", f"h{i}.example.com", 90) for i in range(3)]
    docs += [_doc("玛丽美帆棒", f"k{i}.example.org", 90) for i in range(3)]
    docs += [_doc("其它内容", f"n{i}.example.net", 5) for i in range(3)]

    terms = {t.term for t in mine_terms(docs, params)}
    # 丽美 is always preceded by 玛 and followed by 帆 -> zero-entropy boundaries -> rejected
    assert "丽美" not in terms


def test_mine_terms_is_deterministic_and_top_k_bounded() -> None:
    params = TermMiningParameters(min_positive_doc_freq=2, min_hosts=2, top_k=3)
    docs = [
        _doc(f"alpha beta gamma delta epsilon term{i % 4}", f"h{i}.example.com", 90)
        for i in range(8)
    ]
    docs += [_doc("noise", f"n{i}.example.org", 5) for i in range(4)]

    first = mine_terms(docs, params)
    second = mine_terms(docs, params)

    assert [t.term for t in first] == [t.term for t in second]
    assert len(first) <= 3
    # sorted by score descending
    assert all(first[i].score >= first[i + 1].score for i in range(len(first) - 1))


def test_mine_terms_empty_positive_corpus_returns_nothing() -> None:
    params = TermMiningParameters()
    docs = [_doc("only background", f"n{i}.example.net", 5) for i in range(5)]
    assert mine_terms(docs, params) == []
