"""Compact, mask-aware evidence for failed residual round trips."""

from __future__ import annotations

import hashlib

from webarchiver.site_ai.template_tree.residual import (
    Residual,
    ResidualMask,
    apply_residual,
    validate_residual_masks,
)


_DIFF_CONTEXT_CHARS = 48


def round_trip_difference(
    rendered: str,
    original: str,
    residual: Residual,
    masks: list[ResidualMask],
) -> dict[str, object]:
    """Describe the first unmasked mismatch without exposing whole pages."""
    ordered = validate_residual_masks(
        residual,
        masks,
        rendered_len=len(rendered),
        page_len=len(original),
    )
    reconstructed_parts: list[str] = []
    segments: list[dict[str, object]] = []
    rendered_start = original_start = reconstructed_start = 0
    for index, mask in enumerate([*ordered, None]):
        rendered_end = len(rendered) if mask is None else mask.rendered_start
        original_end = len(original) if mask is None else mask.page_start
        rendered_segment = rendered[rendered_start:rendered_end]
        reconstructed_segment = apply_residual(
            rendered_segment,
            [
                (start - rendered_start, end - rendered_start, text)
                for start, end, text in residual
                if start >= rendered_start and end <= rendered_end
            ],
        )
        reconstructed_parts.append(reconstructed_segment)
        reconstructed_end = reconstructed_start + len(reconstructed_segment)
        original_segment = original[original_start:original_end]
        segments.append(
            {
                "index": index,
                "rendered_range": [rendered_start, rendered_end],
                "reconstructed_range": [reconstructed_start, reconstructed_end],
                "original_range": [original_start, original_end],
                "reconstructed": reconstructed_segment,
                "original": original_segment,
            }
        )
        reconstructed_start = reconstructed_end
        if mask is None:
            break
        masked_original = original[mask.page_start : mask.page_end]
        reconstructed_parts.append(masked_original)
        reconstructed_start += len(masked_original)
        rendered_start = mask.rendered_end
        original_start = mask.page_end

    reconstructed = "".join(reconstructed_parts)
    evidence: dict[str, object] = {
        "comparison": "masked_residual" if ordered else "residual",
        "mask_count": len(ordered),
        "rendered_output": _text_fingerprint(rendered),
        "reconstructed_output": _text_fingerprint(reconstructed),
        "original_page": _text_fingerprint(original),
    }
    if reconstructed == original:
        evidence["reason"] = (
            "round_trip_predicate_false_without_reconstruction_difference"
        )
        return evidence

    evidence["reason"] = "unmasked_reconstruction_mismatch"
    failing = next(
        (
            segment
            for segment in segments
            if segment["reconstructed"] != segment["original"]
        ),
        None,
    )
    if failing is not None:
        evidence["first_difference"] = _first_text_difference(
            str(failing["reconstructed"]),
            str(failing["original"]),
            reconstructed_offset=int(failing["reconstructed_range"][0]),
            original_offset=int(failing["original_range"][0]),
        )
        evidence["failing_segment"] = {
            key: value
            for key, value in failing.items()
            if key not in {"reconstructed", "original"}
        }
    return evidence


def _text_fingerprint(value: str) -> dict[str, object]:
    encoded = value.encode("utf-8", errors="surrogateescape")
    return {
        "chars": len(value),
        "utf8_bytes": len(encoded),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "truncated": bool(value),
    }


def _first_text_difference(
    reconstructed: str,
    original: str,
    *,
    reconstructed_offset: int = 0,
    original_offset: int = 0,
) -> dict[str, object]:
    limit = min(len(reconstructed), len(original))
    first = 0
    while first < limit and reconstructed[first] == original[first]:
        first += 1
    suffix_limit = limit - first
    suffix = 0
    while (
        suffix < suffix_limit
        and reconstructed[len(reconstructed) - suffix - 1]
        == original[len(original) - suffix - 1]
    ):
        suffix += 1
    return {
        "first_char": original_offset + first,
        "common_prefix_chars": first,
        "common_suffix_chars": suffix,
        "reconstructed_span": _difference_span(
            reconstructed,
            first,
            source_offset=reconstructed_offset,
        ),
        "original_span": _difference_span(
            original,
            first,
            source_offset=original_offset,
        ),
    }


def _difference_span(
    value: str,
    first: int,
    *,
    source_offset: int,
) -> dict[str, object]:
    start = max(0, first - _DIFF_CONTEXT_CHARS)
    end = min(len(value), first + _DIFF_CONTEXT_CHARS + 1)
    encoded = value.encode("utf-8", errors="surrogateescape")
    return {
        "start": source_offset + start,
        "end": source_offset + end,
        "text": value[start:end],
        "segment_chars": len(value),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "truncated": start > 0 or end < len(value),
    }


__all__ = ["round_trip_difference"]
