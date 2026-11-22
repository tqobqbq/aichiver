from __future__ import annotations

import math

import pytest

from tests.helpers.crawl import extract_page_features
from aichiver.learning.topic.features import (
    PAGE_MAX_DOCUMENT_CHARS,
    PAGE_MAX_KEYWORDS_PER_KIND,
    PAGE_MAX_READABLE_CHARS,
    PageKeywordMatch,
    extract_vocabulary_page_features,
)
from aichiver.keyword_matcher import MAX_MATCHER_TERMS, KeywordMatcherSnapshot


def test_page_features_are_content_only_and_deterministic() -> None:
    first = (
        '<main><article><a href="/topic?id=1" title="secret path">'
        "A stable article contains enough readable words for a human topic decision."
        "</a></article></main>"
    )
    second = (
        '<main><article><a href="https://other.example/unrelated?q=private" '
        'title="different URL evidence">'
        "A stable article contains enough readable words for a human topic decision."
        "</a></article></main>"
    )

    first_extraction = extract_page_features(first)

    assert first_extraction == extract_page_features(second)
    assert first_extraction.has_sufficient_label_evidence is True


@pytest.mark.parametrize("text,approved,negative,domain", [
    ("River archive and flood plain; casinos are separate.", ("ＲＩＶＥＲ", "flood  plain"), ("casino",), ("archive",)),
    ("福沢祐巳と小笠原祥子の物語。", ("福沢祐巳",), ("無関係",), ("小笠原祥子",)),
    ("C++ and cafe\u0301 articles explain naïve tokenization.", (" C++ ", "CAFÉ"), ("spam",), ("naïve",)),
])
def test_prepared_vocabulary_matches_content_across_languages(text, approved, negative, domain):
    vocabulary = KeywordMatcherSnapshot(
        version="prepared", approved_terms=approved, negative_terms=negative, domain_terms=domain,
    )
    document = f"<main><p>{text}</p></main>"
    result = extract_vocabulary_page_features(document, vocabulary)
    assert result.keyword_matches
    assert result.domain_terms


@pytest.mark.parametrize("oversize", [False, True])
def test_full_tree_reuse_preserves_the_learning_source_limit(monkeypatch, oversize):
    from aichiver.extract import readable_text
    from aichiver.parsing.html import parse_html

    document = "<article>start</article>"
    if oversize:
        document += " " * PAGE_MAX_DOCUMENT_CHARS + "<p>discovery only</p>"
    full_tree = parse_html(document)
    parsed = []

    def counted(value):
        parsed.append(len(value))
        return parse_html(value)

    monkeypatch.setattr(readable_text, "parse_html", counted)
    features = extract_vocabulary_page_features(document, None, tree=full_tree)
    assert parsed == ([PAGE_MAX_DOCUMENT_CHARS] if oversize else [])
    assert features.readable_text == "start"


def test_unencodable_page_text_keeps_matching_valid_vocabulary():
    extraction = extract_page_features("alpha \udcff beta gamma", domain_terms=("beta",))
    assert extraction.domain_terms == ("beta",)


@pytest.mark.parametrize("text", [
    "這篇文章詳細介紹瑪莉亞的凝望中的主要角色以及她們之間的關係與故事背景並且整理小說各卷的重要情節",
    "福沢祐巳と小笠原祥子の関係について解説します。作品に登場する人物や物語の背景について紹介します。",
    "ภาษาไทยเป็นภาษาที่มีคำศัพท์หลายรูปแบบและใช้เขียนเรื่องราวต่างๆสำหรับผู้อ่านที่สนใจ",
])
def test_complete_unspaced_articles_have_sufficient_label_evidence(text: str) -> None:
    extraction = extract_page_features(f"<main><p>{text}</p></main>")

    assert extraction.has_sufficient_label_evidence
    assert extraction.token_count >= 5


def test_keyword_and_domain_views_share_one_match(monkeypatch):
    from aichiver.learning.topic import features as module

    counts = module._term_occurrence_counts_normalized
    calls = []

    def counted(text, terms, **kwargs):
        calls.append(tuple(terms))
        return counts(text, terms, **kwargs)

    monkeypatch.setattr(module, "_term_occurrence_counts_normalized", counted)
    result = extract_page_features(
        '<p>Aurora aurora and unrelated casino content.</p>',
        approved_terms=("Aurora",), negative_terms=("casino",), domain_terms=("aurora", "content"),
    )
    assert len(calls) == 1
    assert result.domain_terms == ("content",)
    assert result.keyword_matches == (
        PageKeywordMatch("aurora", "approved", 2), PageKeywordMatch("casino", "negative", 1),
    )


def test_page_extraction_keeps_bounded_keyword_and_dom_evidence() -> None:
    extraction = extract_page_features(
        "<main><article><p>Rosarium rosarium notes, but one spoiler.</p></article></main>",
        approved_terms=("Rosarium",),
        negative_terms=("spoiler", "checkout"),
    )

    assert [
        (match.term, match.kind, match.occurrences)
        for match in extraction.keyword_matches
    ] == [
        ("rosarium", "approved", 2),
        ("spoiler", "negative", 1),
    ]
    assert dict(extraction.dom.region_counts)["main"] == 1
    assert dict(extraction.dom.region_counts)["article"] == 1
    assert extraction.keyword_score == 1


def test_region_counts_include_non_readable_and_self_closing_regions() -> None:
    extraction = extract_page_features(
        "<NAV><ul><li>navigation</li></ul></NAV>"
        "<template><section/><form></form></template>"
        "<script>const markup = '<article/>';</script>"
        "<MAIN><article><p>Readable article.</p></article></MAIN><aside/>"
    )

    assert dict(extraction.dom.region_counts) == {
        "article": 1, "aside": 1, "footer": 0, "form": 1, "header": 0,
        "main": 1, "nav": 1, "ol": 0, "section": 1, "table": 0, "ul": 1,
    }
    assert extraction.readable_text == "navigation readable article."


@pytest.mark.parametrize("term", ["a" * 255, "界" * 170 + "ab"])
def test_page_review_keeps_approved_words_at_the_shared_length_boundaries(term: str) -> None:
    extraction = extract_page_features(
        f"<main><p>{term}</p></main>",
        approved_terms=(term,),
    )

    assert tuple(match.term for match in extraction.keyword_matches) == (term,)


@pytest.mark.parametrize("vocabulary_size", [257, 4096])
@pytest.mark.parametrize("kind", ["approved", "negative"])
def test_page_review_matches_the_last_word_in_a_large_vocabulary(
    vocabulary_size: int, kind: str,
) -> None:
    terms = tuple(f"term{index:04d}" for index in range(vocabulary_size))
    extraction = extract_page_features(
        f"<main><p>{terms[-1]} is the final vocabulary entry in this report.</p></main>",
        **{f"{kind}_terms": terms},
    )

    assert extraction.keyword_matches == (PageKeywordMatch(terms[-1], kind, 1),)
    assert extraction.truncated is False


def test_page_keyword_budget_applies_to_the_complete_vocabulary() -> None:
    terms = tuple(f"term{index:04d}" for index in range(MAX_MATCHER_TERMS))
    approved, negative = terms[:2048], terms[2048:]
    document = f"<main><p>{approved[-1]} and {negative[-1]} both occur here.</p></main>"

    extraction = extract_page_features(
        document,
        approved_terms=approved,
        negative_terms=negative,
    )

    assert tuple(match.term for match in extraction.keyword_matches) == (
        approved[-1], negative[-1],
    )
    with pytest.raises(ValueError, match="matcher snapshot exceeds"):
        extract_page_features(
            document,
            approved_terms=approved,
            negative_terms=(*negative, "extra"),
        )


def test_page_keyword_evidence_is_capped_after_deterministic_matching() -> None:
    approved = tuple(f"approved{index:03d}" for index in range(257))
    negative = tuple(f"negative{index:03d}" for index in range(257))
    document = f"<main><p>{' '.join((*approved, *negative))}</p></main>"

    extraction = extract_page_features(
        document,
        approved_terms=approved,
        negative_terms=negative,
    )
    reordered = extract_page_features(
        document,
        approved_terms=reversed(approved),
        negative_terms=reversed(negative),
    )

    assert extraction == reordered
    assert tuple(match.term for match in extraction.keyword_matches) == (
        *approved[:PAGE_MAX_KEYWORDS_PER_KIND],
        *negative[:PAGE_MAX_KEYWORDS_PER_KIND],
    )
    assert extraction.truncated is True


def test_page_feature_extraction_truncates_work_to_explicit_bounds() -> None:
    extraction = extract_page_features("word " * (PAGE_MAX_DOCUMENT_CHARS // 2))

    assert extraction.truncated is True
    assert len(extraction.readable_text) <= PAGE_MAX_READABLE_CHARS


@pytest.mark.parametrize("extra,reason", [(0, None), (1, "html_character_limit")])
def test_label_html_limit_is_inclusive_and_preserves_late_content(extra, reason) -> None:
    article = "<p>Rosarium has enough readable topic evidence at the end of this document.</p>"
    document = "<!--" + "x" * (500_000 - 7 - len(article)) + "-->" + article + " " * extra
    assert len(document) == 500_000 + extra
    extraction = extract_page_features(document)
    assert extraction.label_skip_reason == reason
    if reason is None:
        assert extraction.label_text.endswith("end of this document.")
    else:
        assert extraction.label_text == ""


@pytest.mark.parametrize("length,reason", [(200_000, None), (200_001, "label_text_character_limit")])
def test_label_text_limit_skips_instead_of_returning_a_prefix(length, reason) -> None:
    text = ("word " * 40_001)[:length - 1] + "x"
    extraction = extract_page_features(text)
    assert extraction.label_skip_reason == reason
    assert extraction.label_text == (text if reason is None else "")


def test_html_work_is_one_parse_of_the_bounded_document(monkeypatch):
    from aichiver.extract import readable_text as module

    parse = module.parse_html
    parsed = []

    def counted(value):
        parsed.append(value)
        return parse(value)

    monkeypatch.setattr(module, "parse_html", counted)
    document = "<p>Inside the limit.</p><!--" + "x" * PAGE_MAX_DOCUMENT_CHARS + "--><p>Beyond the limit.</p>"
    extraction = extract_page_features(document)
    assert parsed == [document[:PAGE_MAX_DOCUMENT_CHARS]]
    assert extraction.readable_text == "inside the limit."
    assert extraction.truncated
    assert extraction.label_skip_reason == "html_character_limit"
    assert extraction.label_text == ""


def test_page_features_recover_omitted_head_body_and_label_evidence():
    extraction = extract_page_features(
        "<html><head><title>Archive title</title><body>"
        "<p>Rosarium is the topic of this detailed article with enough useful words for a label."
        "<p>The second paragraph supplies more information about this topic and its history.</body>",
        approved_terms=("Rosarium",),
    )
    assert extraction.has_sufficient_label_evidence
    assert extraction.dom.paragraph_count == extraction.dom.content_block_count == 2
    assert extraction.dom.is_probably_readable
    assert extraction.keyword_matches == (PageKeywordMatch("rosarium", "approved", 1),)
    assert extraction.label_skip_reason is None
    assert extraction.label_text.startswith("Title: Archive title\nRosarium")
    assert "archive title" not in extraction.readable_text


def test_keyword_matching_reuses_every_readable_word(monkeypatch):
    from aichiver.learning.topic import features as module

    count_terms = module._term_occurrence_counts_normalized
    supplied_words = []

    def counted(text, terms, *, words):
        supplied_words.append(words)
        assert all(word.value == text[word.start:word.end] for word in words)
        return count_terms(text, terms, words=words)

    monkeypatch.setattr(module, "_term_occurrence_counts_normalized", counted)
    result = extract_page_features(
        "filler " * 5000 + "late sentinel",
        approved_terms=("late sentinel",), domain_terms=("sentinel",),
    )
    assert len(supplied_words) == 1
    assert len(supplied_words[0]) == result.token_count == 5002
    assert [word.value for word in supplied_words[0][-2:]] == ["late", "sentinel"]
    assert result.keyword_matches == (PageKeywordMatch("late sentinel", "approved", 1),)
    assert result.domain_terms == ("sentinel",)


@pytest.mark.parametrize("text,approved,negative,domain", [
    ("Ｒｉｖｅｒ archive and flood plain; casinos are separate.", ("river", "flood plain"), ("casino",), ("archive",)),
    ("福沢祐巳と小笠原祥子の物語。𠀀𠀁の資料もあります。", ("福沢祐巳",), ("無関係",), ("小笠原祥子",)),
    ("ภาษาไทยเป็นภาษาที่มีคำศัพท์หลายรูปแบบ", ("ภาษาไทย",), ("spam",), ("คำศัพท์",)),
    ("C++ and café articles explain naïve tokenization.", ("c++", "café"), ("spam",), ("naïve",)),
])
def test_token_reuse_preserves_multilingual_extraction(monkeypatch, text, approved, negative, domain):
    from aichiver.learning.topic import features as module

    document = f"<main><p>{text}</p></main>"
    options = {"approved_terms": approved, "negative_terms": negative, "domain_terms": domain}
    reused = extract_page_features(document, **options)
    count_terms = module._term_occurrence_counts_normalized
    with monkeypatch.context() as previous:
        previous.setattr(
            module, "_term_occurrence_counts_normalized",
            lambda text, terms, **_kwargs: count_terms(text, terms),
        )
        repeated = extract_page_features(document, **options)
    assert reused == repeated


def test_clipped_normalized_text_keeps_words_in_the_same_coordinate_space(monkeypatch):
    from aichiver.learning.topic import features as module

    monkeypatch.setattr(module, "PAGE_MAX_READABLE_CHARS", 2)
    extraction = extract_page_features("ΐ")
    assert extraction.readable_text == "\u03b9\u0308"
    assert extraction.token_count == 1
    assert extraction.truncated


def test_keyword_score_weights_primary_names_over_other_approved_terms():
    vocabulary = KeywordMatcherSnapshot(
        version="v", primary_terms=("rosarium", "aurora"), approved_terms=("archive", "history"),
        negative_terms=("casino",),
    )
    extraction = extract_vocabulary_page_features(
        "<main><p>Rosarium rosarium archive notes about history and one casino.</p></main>", vocabulary,
    )
    assert extraction.keyword_score == pytest.approx(3 + 2 + 0.01 * math.log1p(2))
    assert extract_vocabulary_page_features("<p>Nothing relevant here.</p>", vocabulary).keyword_score == 0
    assert extract_vocabulary_page_features("<p>Rosarium.</p>", None).keyword_score == 0
