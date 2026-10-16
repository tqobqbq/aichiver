from __future__ import annotations

from collections import Counter
import struct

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
    decode_page_feature_vector,
    encode_page_feature_vector,
    extract_page_features,
)
from aichiver.learning.feature_keys import FEATURE_KEY_MAX_VALUE_BYTES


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


def test_page_feature_codec_is_exact_and_versioned() -> None:
    vector = _page_vector("<main><p>one two three four five six seven eight nine ten</p></main>")
    blob = encode_page_feature_vector(vector)

    assert decode_page_feature_vector(blob) == vector
    unsupported = blob[:4] + struct.pack(">H", PAGE_FEATURE_SCHEMA_VERSION + 1) + blob[6:]
    with pytest.raises(ValueError, match="unsupported page feature blob"):
        decode_page_feature_vector(unsupported)


def test_page_feature_extraction_truncates_work_to_explicit_bounds() -> None:
    extraction = extract_page_features("word " * (PAGE_MAX_DOCUMENT_CHARS // 2))

    assert extraction.vector.truncated is True
    assert len(extraction.readable_text) <= PAGE_MAX_READABLE_CHARS
    assert len(extraction.vector.indices) <= PAGE_MAX_FEATURES
