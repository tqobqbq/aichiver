from __future__ import annotations

from collections import Counter

import pytest

from aichiver.learning.topic.features import (
    page_feature_channel,
    PAGE_FEATURE_SCHEMA_VERSION,
    PAGE_MAX_DOCUMENT_CHARS,
    PAGE_MAX_FEATURES,
    PAGE_MAX_INPUT_KEYWORDS,
    PAGE_MAX_KEYWORDS_PER_KIND,
    PAGE_MAX_READABLE_CHARS,
    PageFeatureChannel,
    PageFeatureVector,
    PageKeywordMatch,
    extract_page_features,
)
from aichiver.learning.feature_keys import FEATURE_KEY_MAX_VALUE_BYTES, decode_feature_key


def _page_vector(document: str) -> PageFeatureVector:
    return extract_page_features(document).vector



def _channel_counts(vector) -> Counter:
    return Counter(page_feature_channel(index) for index in vector.indices)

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

    first_vector = _page_vector(first)
    second_vector = _page_vector(second)

    assert first_vector == second_vector
    assert first_vector.has_sufficient_label_evidence is True
    assert first_vector.indices


@pytest.mark.parametrize("text", [
    "這篇文章詳細介紹瑪莉亞的凝望中的主要角色以及她們之間的關係與故事背景並且整理小說各卷的重要情節",
    "福沢祐巳と小笠原祥子の関係について解説します。作品に登場する人物や物語の背景について紹介します。",
    "ภาษาไทยเป็นภาษาที่มีคำศัพท์หลายรูปแบบและใช้เขียนเรื่องราวต่างๆสำหรับผู้อ่านที่สนใจ",
])
def test_complete_unspaced_articles_have_sufficient_label_evidence(text: str) -> None:
    vector = _page_vector(f"<main><p>{text}</p></main>")

    assert vector.has_sufficient_label_evidence
    assert vector.token_count >= 5


def test_ngram_budget_keeps_all_lengths_and_evidence_near_the_end() -> None:
    text = "".join(chr(0x4e00 + offset) for offset in range(150)) + "福沢祐巳"
    vector = _page_vector(f"<main><p>{text}</p></main>")
    values = {decoded.value for index in vector.indices if (decoded := decode_feature_key(index)).channel == PageFeatureChannel.NO_SPACE_NGRAM}

    assert len(values) <= 128
    assert {len(value) for value in values} == {2, 3, 4}
    assert "福沢祐巳" in values


def test_domain_term_is_neutral_additional_evidence_and_does_not_rewrite_base_x() -> None:
    document = "<main><p>福沢祐巳と小笠原祥子の紹介です。</p></main>"
    base = extract_page_features(document)
    expanded = extract_page_features(document, domain_terms=("福沢祐巳",))

    assert expanded.domain_terms == ("福沢祐巳",)
    assert set(base.vector.indices).issubset(expanded.vector.indices)
    added = set(expanded.vector.indices) - set(base.vector.indices)
    assert {decode_feature_key(index).value for index in added} == {"福沢祐巳"}
    assert all(page_feature_channel(index) is PageFeatureChannel.DOMAIN_TERM for index in added)
    assert expanded.keyword_matches == base.keyword_matches == ()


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
    channel_counts = _channel_counts(extraction.vector)
    assert channel_counts[PageFeatureChannel.TEXT_TOKEN] > 0
    assert channel_counts[PageFeatureChannel.APPROVED_TERM] == 2
    assert channel_counts[PageFeatureChannel.NEGATIVE_TERM] == 2
    assert channel_counts[PageFeatureChannel.DOM_REGION] > 0
    assert channel_counts[PageFeatureChannel.LAYOUT] > 0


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
    channel = (
        PageFeatureChannel.APPROVED_TERM
        if kind == "approved"
        else PageFeatureChannel.NEGATIVE_TERM
    )
    assert _channel_counts(extraction.vector)[channel] == 2
    assert extraction.vector.truncated is False


def test_page_keyword_budget_applies_to_the_complete_vocabulary() -> None:
    terms = tuple(f"term{index:04d}" for index in range(PAGE_MAX_INPUT_KEYWORDS))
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
    with pytest.raises(ValueError, match="vocabulary exceeds its term-count bound"):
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
    assert extraction.vector.truncated is True
    channels = _channel_counts(extraction.vector)
    assert channels[PageFeatureChannel.APPROVED_TERM] == 96
    assert channels[PageFeatureChannel.NEGATIVE_TERM] == 96
    assert len(extraction.vector.indices) <= PAGE_MAX_FEATURES == 896


def test_evidence_clipping_marks_truncation_without_filling_feature_channels() -> None:
    # These valid words exceed the feature-key byte budget, so keyword evidence
    # is the only budget that the last matching word can exhaust.
    terms = tuple(
        "a" * FEATURE_KEY_MAX_VALUE_BYTES + f"{index:03d}"
        for index in range(257)
    )
    at_limit = extract_page_features(
        f"<main><p>{' '.join(terms[:256])}</p></main>",
        approved_terms=terms,
    )
    over_limit = extract_page_features(
        f"<main><p>{' '.join(terms)}</p></main>",
        approved_terms=terms,
    )

    assert at_limit.vector.truncated is False
    assert over_limit.keyword_matches == at_limit.keyword_matches
    assert over_limit.vector.truncated is True


def test_page_text_changes_x_while_mutable_state_is_not_an_input() -> None:
    relevant = _page_vector(
        "<p>carefully written topic evidence with stable primary content</p>"
    )
    irrelevant = _page_vector(
        "<p>checkout cart boilerplate and generic account navigation</p>"
    )

    assert relevant != irrelevant


def test_page_feature_extraction_truncates_work_to_explicit_bounds() -> None:
    extraction = extract_page_features("word " * (PAGE_MAX_DOCUMENT_CHARS // 2))

    assert extraction.vector.truncated is True
    assert len(extraction.readable_text) <= PAGE_MAX_READABLE_CHARS
    assert len(extraction.vector.indices) <= PAGE_MAX_FEATURES
