from __future__ import annotations

import struct

import pytest

from aichiver.learning.topic.features import (
    PAGE_FEATURE_SCHEMA_VERSION,
    PAGE_MAX_DOCUMENT_CHARS,
    PAGE_MAX_FEATURES,
    PAGE_MAX_KEYWORDS_PER_KIND,
    PAGE_MAX_READABLE_CHARS,
    PageFeatureChannel,
    PageFeatureVector,
    decode_page_feature_vector,
    encode_page_feature_vector,
    extract_page_feature_vector,
    extract_page_features,
)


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

    first_vector = extract_page_feature_vector(first)
    second_vector = extract_page_feature_vector(second)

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
    channel_counts = dict(extraction.vector.channel_counts)
    assert channel_counts[PageFeatureChannel.TEXT_TOKEN] > 0
    assert channel_counts[PageFeatureChannel.APPROVED_TERM] == 2
    assert channel_counts[PageFeatureChannel.NEGATIVE_TERM] == 2
    assert channel_counts[PageFeatureChannel.DOM_REGION] > 0
    assert channel_counts[PageFeatureChannel.LAYOUT] > 0


def test_page_text_changes_x_while_mutable_state_is_not_an_input() -> None:
    relevant = extract_page_feature_vector(
        "<p>carefully written topic evidence with stable primary content</p>"
    )
    irrelevant = extract_page_feature_vector(
        "<p>checkout cart boilerplate and generic account navigation</p>"
    )

    assert relevant != irrelevant


def test_page_feature_codec_is_exact_and_rejects_noncanonical_blobs() -> None:
    vector = extract_page_feature_vector(
        "<main><p>one two three four five six seven eight nine ten</p></main>"
    )
    blob = encode_page_feature_vector(vector)

    assert decode_page_feature_vector(blob) == vector
    with pytest.raises(TypeError, match="must be bytes"):
        decode_page_feature_vector(bytearray(blob))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="invalid feature count"):
        decode_page_feature_vector(blob + b"\x00")

    unsupported = blob[:4] + struct.pack(">H", PAGE_FEATURE_SCHEMA_VERSION + 1) + blob[6:]
    with pytest.raises(ValueError, match="unsupported page feature schema"):
        decode_page_feature_vector(unsupported)

    if len(vector.indices) >= 2:
        header_size = 18
        swapped = (
            blob[:header_size]
            + blob[header_size + 4 : header_size + 8]
            + blob[header_size : header_size + 4]
            + blob[header_size + 8 :]
        )
        with pytest.raises(ValueError, match="unique and sorted"):
            decode_page_feature_vector(swapped)


def test_page_feature_extraction_truncates_work_to_explicit_bounds() -> None:
    extraction = extract_page_features("word " * (PAGE_MAX_DOCUMENT_CHARS // 2))

    assert extraction.vector.truncated is True
    assert len(extraction.readable_text) <= PAGE_MAX_READABLE_CHARS
    assert len(extraction.vector.indices) <= PAGE_MAX_FEATURES
    assert len(encode_page_feature_vector(extraction.vector)) <= 18 + PAGE_MAX_FEATURES * 4


def test_page_feature_terms_are_strictly_bounded() -> None:
    with pytest.raises(TypeError, match="iterable of strings"):
        extract_page_features("text", approved_terms="not-a-term-list")
    with pytest.raises(ValueError, match="term-count bound"):
        extract_page_features(
            "text",
            approved_terms=(
                f"term-{index}" for index in range(PAGE_MAX_KEYWORDS_PER_KIND + 1)
            ),
        )
    with pytest.raises(ValueError, match="blank terms"):
        extract_page_features("text", negative_terms=("   ",))


def test_page_feature_value_rejects_wrong_schema_or_noncanonical_indices() -> None:
    with pytest.raises(ValueError, match="schema must be"):
        PageFeatureVector(
            schema_version=PAGE_FEATURE_SCHEMA_VERSION + 1,
            indices=(),
            readable_char_count=0,
            token_count=0,
            truncated=False,
        )
    with pytest.raises(ValueError, match="unique and sorted"):
        PageFeatureVector(
            schema_version=PAGE_FEATURE_SCHEMA_VERSION,
            indices=(2, 1),
            readable_char_count=0,
            token_count=0,
            truncated=False,
        )
