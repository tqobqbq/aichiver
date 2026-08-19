"""Conservative and dense anchor-envelope construction."""

from __future__ import annotations

from difflib import SequenceMatcher

from aichiver.site_ai.template_tree.canon import canon_literal
from aichiver.site_ai.template_tree.induce.models import _EnvelopeAnchor
from aichiver.site_ai.template_tree.induce.structure import (
    _sample_presence,
    _url_patterns,
)
from aichiver.site_ai.template_tree.lex import Tok
from aichiver.site_ai.template_tree.model import Hole, Template

_MIN_SAMPLES = 5
_ENVELOPE_MIN_ANCHOR = 64
_ENVELOPE_STRUCTURAL_MIN_ANCHOR = 48
_ENVELOPE_MAX_GAP_RATIO = 0.6
_ENVELOPE_EVIDENCE_LIMIT = 6
_ENVELOPE_INTERIOR_FRACTIONS = (1 / 3, 1 / 2, 2 / 3)
_ENVELOPE_STRUCTURAL_ATTRS = frozenset({
    "align", "bgcolor", "border", "cellpadding", "cellspacing", "class",
    "clear", "colspan", "dir", "frame", "height", "lang", "nowrap",
    "rowspan", "rules", "scope", "style", "summary", "target", "valign",
    "width", "xml:lang",
})

def _anchor_envelope_template(pages: list[list[Tok]], urls: list[str]) -> Template | None:
    dense, _conservative = _anchor_envelope_templates(pages, urls)
    return dense


def _anchor_envelope_templates(
    pages: list[list[Tok]],
    urls: list[str],
) -> tuple[Template | None, Template | None]:
    if len(pages) < 2:
        return None, None
    evidence_pages = _envelope_evidence_pages(pages)
    token_pages = [[tok.raw for tok in page] for page in evidence_pages]
    intervals = _common_reference_intervals(token_pages)
    raw_pages = ["".join(tok.raw for tok in page) for page in pages]
    exact_anchors: list[_EnvelopeAnchor] = []
    for start, end in intervals:
        literal = "".join(token_pages[0][start:end])
        canonical = canon_literal(literal)
        if not canonical or not all(page.count(literal) == 1 for page in raw_pages):
            continue
        exact_anchors.append(_EnvelopeAnchor(start, end, literal, canonical))
    dense_anchors = [
        anchor for anchor in exact_anchors
        if len(anchor.canonical) >= _ENVELOPE_MIN_ANCHOR
    ]
    dense = _build_anchor_envelope(
        dense_anchors,
        raw_pages,
        urls,
        treat_gaps_as_data=False,
    )
    conservative_anchors = _conservative_envelope_anchors(
        pages,
        intervals,
        exact_anchors,
        raw_pages,
    )
    conservative = _build_anchor_envelope(
        conservative_anchors,
        raw_pages,
        urls,
        treat_gaps_as_data=True,
    )
    return dense, conservative


def _envelope_evidence_pages(pages: list[list[Tok]]) -> list[list[Tok]]:
    if len(pages) <= _ENVELOPE_EVIDENCE_LIMIT:
        return pages
    last = len(pages) - 1
    indexes = {
        round(position * last / (_ENVELOPE_EVIDENCE_LIMIT - 1))
        for position in range(_ENVELOPE_EVIDENCE_LIMIT)
    }
    return [pages[index] for index in sorted(indexes)]


def _conservative_envelope_anchors(
    pages: list[list[Tok]],
    intervals: list[tuple[int, int]],
    exact_anchors: list[_EnvelopeAnchor],
    raw_pages: list[str],
) -> list[_EnvelopeAnchor]:
    long_anchors = [
        anchor for anchor in exact_anchors
        if len(anchor.canonical) >= _ENVELOPE_MIN_ANCHOR
    ]
    if not long_anchors:
        return []
    first = long_anchors[0]
    body_closers = [
        anchor for anchor in exact_anchors
        if "</body>" in anchor.canonical.casefold()
    ]
    html_closers = [
        anchor for anchor in exact_anchors
        if "</html>" in anchor.canonical.casefold()
    ]
    closers = body_closers or html_closers
    if not closers:
        return []
    terminal = max(closers, key=lambda anchor: anchor.start)
    if terminal.start <= first.end:
        return []

    reference = pages[0]
    structural: list[_EnvelopeAnchor] = []
    for interval_start, interval_end in intervals:
        start = interval_start
        while start < interval_end:
            while start < interval_end and not _is_envelope_structural_token(reference[start]):
                start += 1
            end = start
            while end < interval_end and _is_envelope_structural_token(reference[end]):
                end += 1
            if end > start:
                literal = "".join(tok.raw for tok in reference[start:end])
                canonical = canon_literal(literal)
                if (
                    len(canonical) >= _ENVELOPE_STRUCTURAL_MIN_ANCHOR
                    and start >= first.end
                    and end <= terminal.start
                    and all(page.count(literal) == 1 for page in raw_pages)
                ):
                    structural.append(_EnvelopeAnchor(start, end, literal, canonical))
            start = max(start + 1, end)
    if not structural:
        return []

    reference_length = max(1, len(reference))
    selected = [first, terminal]
    for fraction in _ENVELOPE_INTERIOR_FRACTIONS:
        anchor = min(
            structural,
            key=lambda candidate: (
                abs(candidate.start / reference_length - fraction),
                -len(candidate.canonical),
                candidate.start,
                candidate.literal,
            ),
        )
        if anchor not in selected:
            selected.append(anchor)
    return sorted(selected, key=lambda anchor: anchor.start)


def _is_envelope_structural_token(token: Tok) -> bool:
    if token.kind == "text":
        return not token.raw.strip()
    if token.kind in {"close", "doctype"}:
        return True
    return token.kind in {"open", "void"} and all(
        name in _ENVELOPE_STRUCTURAL_ATTRS for name, _value, _quote in token.attrs
    )


def _build_anchor_envelope(
    anchors: list[_EnvelopeAnchor],
    raw_pages: list[str],
    urls: list[str],
    *,
    treat_gaps_as_data: bool,
) -> Template | None:
    if len(anchors) < 3:
        return None

    positions: list[list[tuple[int, int]]] = []
    for page in raw_pages:
        page_positions = []
        cursor = 0
        for anchor in anchors:
            start = page.find(anchor.literal, cursor)
            if start == -1:
                return None
            page_positions.append((start, start + len(anchor.literal)))
            cursor = start + len(anchor.literal)
        positions.append(page_positions)

    ref_length = max(1, len(raw_pages[0]))
    if positions[0][-1][1] - positions[0][0][0] < ref_length * 0.5:
        return None

    parts: list = [anchors[0].literal]
    region_count = 0
    for index, anchor in enumerate(anchors[1:], 1):
        samples = tuple(
            page[page_positions[index - 1][1]:page_positions[index][0]]
            for page, page_positions in zip(raw_pages, positions, strict=True)
        )
        largest_gap_ratio = max(
            len(sample) / max(1, len(page))
            for sample, page in zip(samples, raw_pages, strict=True)
        )
        if largest_gap_ratio > _ENVELOPE_MAX_GAP_RATIO:
            return None
        if len(set(samples)) == 1 and not treat_gaps_as_data:
            parts.append(samples[0])
        elif any(sample.strip() for sample in samples):
            region_count += 1
            parts.append(Hole(
                field=f"region_{region_count}",
                content_kind="rich_html",
                samples=samples,
                presence=_sample_presence(samples),
            ))
        parts.append(anchor.literal)
    if region_count < 2:
        return None
    return Template(
        parts=parts,
        sample_count=len(raw_pages),
        confidence=round(min(0.75, len(raw_pages) / _MIN_SAMPLES), 3),
        url_patterns=tuple(_url_patterns(urls)),
    )


def _common_reference_intervals(token_pages: list[list[str]]) -> list[tuple[int, int]]:
    reference = token_pages[0]
    intervals = [(0, len(reference))]
    for page in token_pages[1:]:
        matching = [
            (block.a, block.a + block.size)
            for block in SequenceMatcher(None, reference, page, autojunk=False).get_matching_blocks()
            if block.size
        ]
        intervals = _intersect_intervals(intervals, matching)
        if not intervals:
            return []
    merged: list[tuple[int, int]] = []
    for start, end in intervals:
        if merged and merged[-1][1] == start:
            merged[-1] = merged[-1][0], end
        else:
            merged.append((start, end))
    return merged


def _intersect_intervals(left: list[tuple[int, int]], right: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    i = j = 0
    while i < len(left) and j < len(right):
        start = max(left[i][0], right[j][0])
        end = min(left[i][1], right[j][1])
        if start < end:
            out.append((start, end))
        if left[i][1] <= right[j][1]:
            i += 1
        else:
            j += 1
    return out
