"""Bounded, exact codec marker spans for authoring and repair prompts."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

from webarchiver.site_ai.template_tree.canon import canonicalize
from webarchiver.site_ai.template_tree.codec import (
    CodecLiteralSegment,
    CodecMarkerSegment,
    codec_literal_segments,
    codec_marker_segments,
)


class CodecSpanEvidenceError(ValueError):
    pass


def _source_spans(
    source: str,
    matches: Iterable[re.Match[str]],
    *,
    context_chars: int,
    max_spans: int,
) -> list[dict[str, object]]:
    return _source_range_spans(
        source,
        ((match.start(), match.end()) for match in matches),
        context_chars=context_chars,
        max_spans=max_spans,
    )


def _source_range_spans(
    source: str,
    matches: Iterable[tuple[int, int]],
    *,
    context_chars: int,
    max_spans: int,
) -> list[dict[str, object]]:
    spans: list[dict[str, object]] = []
    for match_start, match_end in list(matches)[:max_spans]:
        start = max(0, match_start - context_chars)
        end = min(len(source), match_end + context_chars)
        excerpt = source[start:end]
        matched = source[match_start:match_end]
        spans.append(
            {
                "start": start,
                "end": end,
                "sha256": hashlib.sha256(excerpt.encode("utf-8")).hexdigest(),
                "match_start": match_start,
                "match_end": match_end,
                "match_sha256": hashlib.sha256(matched.encode("utf-8")).hexdigest(),
                "excerpt": excerpt,
            }
        )
    return spans


def codec_marker_spans(
    source: str,
    fields: Iterable[str],
    *,
    context_chars: int = 240,
    max_spans: int = 3,
) -> dict[str, dict[str, object]]:
    """Return exact source excerpts centered on each named codec marker."""
    if context_chars < 0 or max_spans <= 0:
        raise ValueError("codec span bounds must be non-negative and non-zero")
    markers = codec_marker_segments(source)
    result: dict[str, dict[str, object]] = {}
    for field in sorted({str(item).strip() for item in fields if str(item).strip()}):
        direct = [
            marker
            for marker in markers
            if _marker_field(marker) == (field, False)
        ]
        block = [
            marker
            for marker in markers
            if _marker_field(marker) == (field, True)
        ]
        matches = direct or block
        marker_field = field
        parent_field: str | None = None
        match_kind = "direct" if direct else "block"
        if not matches and "." in field:
            parent_field, marker_field = field.rsplit(".", 1)
            qualified = [
                marker
                for marker in markers
                if _qualified_marker_field(marker) == field
            ]
            qualified_direct = [
                marker for marker in qualified if _marker_field(marker)[1] is False
            ]
            matches = qualified_direct or qualified
            if matches:
                marker_field = _marker_field(matches[0])[0]
                match_kind = "leaf" if qualified_direct else "block_leaf"
        if not matches:
            raise CodecSpanEvidenceError(
                f"codec has no target marker for field: {field}"
            )

        result[field] = {
            "field": field,
            "marker_field": marker_field,
            **({"parent_field": parent_field} if parent_field else {}),
            "match_kind": match_kind,
            "occurrence_count": len(matches),
            "spans": _source_range_spans(
                source,
                ((match.raw_start, match.raw_end) for match in matches),
                context_chars=context_chars,
                max_spans=max_spans,
            ),
        }
    return result


def _marker_field(marker: CodecMarkerSegment) -> tuple[str, bool]:
    if marker.kind == "rich":
        return marker.value.strip(), False
    value = marker.value.strip()
    opening = re.fullmatch(r"#(?:if|each|oneof)\s+(.+)", value)
    if opening is not None:
        return opening.group(1).strip(), True
    prefixed = re.fullmatch(r"@(?:opaque|default|volatile):(.+)", value)
    if prefixed is not None:
        return prefixed.group(1).strip(), False
    if value == "@opaque":
        return "opaque", False
    if value.startswith(("#", "/", "@")):
        return "", False
    return value, False


def _qualified_marker_field(marker: CodecMarkerSegment) -> str:
    field, _is_block = _marker_field(marker)
    if not field:
        return ""
    return f"{marker.path}.{field}" if marker.path else field


def codec_literal_span(
    source: str,
    literal: str,
    *,
    field: str = "*",
    context_chars: int = 240,
    max_spans: int = 3,
) -> dict[str, object]:
    """Return escape-aware raw source ranges for one decoded literal anchor."""
    if context_chars < 0 or max_spans <= 0:
        raise ValueError("codec span bounds must be non-negative and non-zero")
    if not literal:
        raise CodecSpanEvidenceError("codec literal anchor must not be empty")
    normalized_field = str(field or "").strip().rstrip(".") or "*"
    exact: list[tuple[int, int]] = []
    canonical: list[tuple[int, int]] = []
    for segment in codec_literal_segments(source):
        if segment.path != ("" if normalized_field == "*" else normalized_field):
            continue
        offset = 0
        while True:
            found = segment.text.find(literal, offset)
            if found < 0:
                break
            raw_start = segment.char_ranges[found][0]
            raw_end = segment.char_ranges[found + len(literal) - 1][1]
            exact.append((raw_start, raw_end))
            offset = found + max(1, len(literal))
        if exact:
            continue
        canonicalized = canonicalize(segment.text)
        offset = 0
        while True:
            found = canonicalized.find(literal, offset)
            if found < 0:
                break
            decoded_start = canonicalized.raw_offset(found)
            decoded_end = canonicalized.raw_offset(found + len(literal))
            canonical.append(
                _literal_source_range(segment, decoded_start, decoded_end)
            )
            offset = found + max(1, len(literal))
    matches = exact or canonical
    if not matches:
        raise CodecSpanEvidenceError("codec has no matching literal anchor")
    encoded = literal.encode("utf-8")
    return {
        "field": normalized_field,
        "match_kind": "literal" if exact else "canonical_literal",
        "literal_chars": len(literal),
        "literal_utf8_bytes": len(encoded),
        "literal_sha256": hashlib.sha256(encoded).hexdigest(),
        "occurrence_count": len(matches),
        "spans": _source_range_spans(
            source,
            matches,
            context_chars=context_chars,
            max_spans=max_spans,
        ),
    }


def _literal_source_range(
    segment: CodecLiteralSegment,
    decoded_start: int,
    decoded_end: int,
) -> tuple[int, int]:
    if not 0 <= decoded_start < decoded_end <= len(segment.char_ranges):
        raise CodecSpanEvidenceError("canonical literal has no exact source range")
    return (
        segment.char_ranges[decoded_start][0],
        segment.char_ranges[decoded_end - 1][1],
    )


__all__ = [
    "CodecSpanEvidenceError",
    "codec_literal_span",
    "codec_marker_spans",
]
