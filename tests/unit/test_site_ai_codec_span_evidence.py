from __future__ import annotations

import pytest

from webarchiver.site_ai.codec_span_evidence import (
    CodecSpanEvidenceError,
    codec_literal_span,
    codec_marker_spans,
)
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template


def test_codec_literal_span_maps_decoded_backslash_to_raw_source() -> None:
    literal = '</span>\\");'
    source = to_codec_html(Template(parts=[literal]))

    evidence = codec_literal_span(source, literal)

    assert evidence["match_kind"] == "literal"
    [span] = evidence["spans"]
    assert source[span["match_start"] : span["match_end"]] == literal.replace(
        "\\", "\\\\"
    )


def test_codec_literal_span_uses_block_field_to_disambiguate() -> None:
    source = to_codec_html(
        Template(
            parts=[
                "needle",
                Hole(
                    field="region_49",
                    kind="opt",
                    body=Template(parts=["before needle after", Hole(field="value")]),
                ),
            ]
        )
    )

    root = codec_literal_span(source, "needle", field="*")
    nested = codec_literal_span(source, "needle", field="region_49.")

    assert root["field"] == "*"
    assert nested["field"] == "region_49"
    [root_span] = root["spans"]
    [nested_span] = nested["spans"]
    assert root_span["match_start"] != nested_span["match_start"]
    assert source[nested_span["match_start"] : nested_span["match_end"]] == "needle"


def test_codec_marker_span_includes_exact_marker_range() -> None:
    source = to_codec_html(Template(parts=["<h1>", Hole(field="title"), "</h1>"]))

    evidence = codec_marker_spans(source, ["title"])["title"]

    [span] = evidence["spans"]
    assert source[span["match_start"] : span["match_end"]] == "{{title}}"


def test_codec_literal_canonical_fallback_is_bounded_to_the_matched_anchor() -> None:
    source = to_codec_html(
        Template(parts=["x" * 2_000 + "A   B" + "y" * 2_000])
    )

    evidence = codec_literal_span(source, "A B", context_chars=12)

    assert evidence["match_kind"] == "canonical_literal"
    [span] = evidence["spans"]
    assert source[span["match_start"] : span["match_end"]] == "A   B"
    assert len(span["excerpt"]) <= len("A   B") + 24
    assert len(span["excerpt"]) < 100


def test_codec_marker_lookup_ignores_escaped_literal_marker_text() -> None:
    source = to_codec_html(Template(parts=["literal {{title}} text"]))

    with pytest.raises(CodecSpanEvidenceError, match="no target marker"):
        codec_marker_spans(source, ["title"])


def test_codec_marker_lookup_does_not_fall_back_from_missing_parent_to_global_leaf() -> None:
    source = to_codec_html(Template(parts=[Hole(field="title")]))

    with pytest.raises(CodecSpanEvidenceError, match="missing.title"):
        codec_marker_spans(source, ["missing.title"])


def test_codec_marker_lookup_tracks_nested_same_kind_blocks_to_their_real_close() -> None:
    source = to_codec_html(
        Template(
            parts=[
                Hole(
                    field="outer",
                    kind="opt",
                    body=Template(
                        parts=[
                            Hole(
                                field="inner",
                                kind="opt",
                                body=Template(parts=[Hole(field="deep")]),
                            ),
                            Hole(field="after"),
                        ]
                    ),
                )
            ]
        )
    )

    nested = codec_marker_spans(source, ["outer.inner.deep"])[
        "outer.inner.deep"
    ]
    after = codec_marker_spans(source, ["outer.after"])["outer.after"]

    assert nested["match_kind"] == "leaf"
    assert after["match_kind"] == "leaf"
    assert source[nested["spans"][0]["match_start"] : nested["spans"][0]["match_end"]] == "{{deep}}"
    assert source[after["spans"][0]["match_start"] : after["spans"][0]["match_end"]] == "{{after}}"


def test_codec_span_maps_rendered_literals_and_markers_inside_authored_scope() -> None:
    source = to_codec_html(
        Template(
            parts=[
                Hole(
                    field="scope",
                    kind="scope",
                    assert_depth="structure",
                    body=Template(
                        parts=["<section><h2>needle</h2>", Hole(field="title"), "</section>"]
                    ),
                )
            ]
        )
    )

    opening = codec_literal_span(source, "<section>", field="scope")
    marker = codec_marker_spans(source, ["scope.title"])["scope.title"]

    [opening_span] = opening["spans"]
    raw_opening = source[opening_span["match_start"] : opening_span["match_end"]]
    assert raw_opening.startswith("<section data-wa--assert-depth=")
    assert raw_opening.endswith(">")
    assert marker["match_kind"] == "leaf"
    [marker_span] = marker["spans"]
    assert source[marker_span["match_start"] : marker_span["match_end"]] == "{{title}}"


def test_codec_marker_lookup_accepts_configless_authoring_fragment() -> None:
    evidence = codec_marker_spans("<h1>{{title}}</h1>", ["title"])["title"]

    [span] = evidence["spans"]
    assert span["match_start"] == 4
    assert span["match_end"] == 13
