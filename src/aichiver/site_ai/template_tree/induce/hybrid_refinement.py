"""Hybrid structural, keyed-row, gap, and island refinement."""

from __future__ import annotations

import copy
import re
from collections import defaultdict
from difflib import SequenceMatcher

from aichiver.site_ai.template_tree.canon import canon_literal
from aichiver.site_ai.template_tree.induce.anchors import (
    _ENVELOPE_INTERIOR_FRACTIONS,
    _anchor_envelope_templates,
    _common_reference_intervals,
    _conservative_envelope_anchors,
)
from aichiver.site_ai.template_tree.induce.build import _build_template
from aichiver.site_ai.template_tree.induce.certification import (
    _candidate_round_trips,
    _hybrid_candidate_key,
    _template_literal_bytes,
    _unique_templates,
)
from aichiver.site_ai.template_tree.induce.lcs import (
    _LcsBudgetExceeded,
    _indexed_lcs,
    _lcs,
)
from aichiver.site_ai.template_tree.induce.models import (
    _EnvelopeAnchor,
    _HybridKeyedRow,
    _HybridReplacement,
    _Namer,
)
from aichiver.site_ai.template_tree.induce.repeat_candidates import (
    _alignment_contexts,
    _parent_contexts,
)
from aichiver.site_ai.template_tree.induce.structure import (
    _sample_presence,
    _url_patterns,
)
from aichiver.site_ai.template_tree.lex import Tok, tokenize
from aichiver.site_ai.template_tree.model import Hole, Template

_MIN_SAMPLES = 5
_HYBRID_STRUCTURAL_ATTRS = frozenset({
    "align", "cellpadding", "cellspacing", "class", "colspan", "dir",
    "lang", "rel", "role", "rowspan", "scope", "type", "valign",
    "width", "xml:lang",
})
_HYBRID_KEYED_ROW_CANDIDATE_LIMIT = 1
_HYBRID_LOCAL_MIN_ANCHOR = 48
_HYBRID_LOCAL_ANCHOR_LIMIT = 4
_HYBRID_LOCAL_DOMINANT_PRESENCE = 0.8

def _hybrid_structural_template(
    pages: list[list[Tok]],
    urls: list[str],
    *,
    refined_gaps: frozenset[int] | None = None,
    keyed_row: bool = False,
) -> Template | None:
    """Build a fine-grained, two-sample-safe structural candidate.

    The conservative envelope intentionally treats each large gap as one rich
    value. Here the same verified common structural runs are used as outer
    anchors, while selected gaps are refined into small locally anchored
    islands. Unrefined content remains a rich hole, so two-page coincidences
    cannot become runtime anchors and the candidate still goes through the
    normal raw/serialized self-consistency checks.
    """
    if len(pages) < 2:
        return None
    token_pages = [[tok.raw for tok in page] for page in pages]
    raw_pages = ["".join(tokens) for tokens in token_pages]
    intervals = _common_reference_intervals(token_pages)
    # Reuse the conservative envelope's five certified boundaries.  Adding
    # every common tag as an outer anchor makes a two-page candidate brittle
    # on held-out pages; the gap merge below still supplies fine-grained holes.
    exact_anchors: list[_EnvelopeAnchor] = []
    reference = pages[0]
    for interval_start, interval_end in intervals:
        literal = "".join(tok.raw for tok in reference[interval_start:interval_end])
        canonical = canon_literal(literal)
        if canonical and all(page.count(literal) == 1 for page in raw_pages):
            exact_anchors.append(_EnvelopeAnchor(interval_start, interval_end, literal, canonical))
    anchors = _conservative_envelope_anchors(pages, intervals, exact_anchors, raw_pages)
    if len(anchors) < 3:
        return None

    positions: list[list[tuple[int, int]]] = []
    for page in raw_pages:
        cursor = 0
        located: list[tuple[int, int]] = []
        for anchor in anchors:
            start = page.find(anchor.literal, cursor)
            if start == -1:
                return None
            located.append((start, start + len(anchor.literal)))
            cursor = start + len(anchor.literal)
        positions.append(located)

    gap_samples = [
        tuple(
            page[page_positions[index - 1][1]:page_positions[index][0]]
            for page, page_positions in zip(raw_pages, positions, strict=True)
        )
        for index in range(1, len(anchors))
    ]
    keyed_targets: dict[int, tuple[str, ...]] = {}
    if keyed_row:
        keyed_targets = {
            index: tuple(variants)
            for index, samples in enumerate(gap_samples, 1)
            if (variants := _hybrid_keyed_row_variants(samples))
        }
        if not keyed_targets:
            return None

    namer = _Namer()
    parts: list = []

    def append(value: object) -> None:
        if isinstance(value, str) and parts and isinstance(parts[-1], str):
            parts[-1] += value
        elif value != "":
            parts.append(value)

    append(anchors[0].literal)
    for index, anchor in enumerate(anchors[1:], 1):
        samples = gap_samples[index - 1]
        if keyed_targets:
            gap_parts = (
                _hybrid_keyed_rows_gap(samples, namer, keyed_targets[index])
                if index in keyed_targets
                else _hybrid_rich_gap(samples, namer)
            )
            if gap_parts is None:
                return None
        else:
            gap_parts = (
                _hybrid_gap_parts(samples, namer)
                if refined_gaps is None or index in refined_gaps
                else _hybrid_rich_gap(samples, namer)
            )
        for gap_part in gap_parts:
            append(gap_part)
        append(anchor.literal)

    if not any(isinstance(part, Hole) for part in parts):
        return None
    return Template(
        parts=parts,
        sample_count=len(raw_pages),
        confidence=round(min(0.8, len(raw_pages) / _MIN_SAMPLES), 3),
        url_patterns=tuple(_url_patterns(urls)),
    )


def _hybrid_structural_templates(
    pages: list[list[Tok]],
    urls: list[str],
    *,
    dense: Template | None = None,
) -> list[Template]:
    """Certified dense refinement, gap variants, then one keyed-row variant."""
    proposed: list[Template | None] = []
    if len(pages) > 2:
        if dense is None:
            dense, _conservative = _anchor_envelope_templates(pages, urls)
        if dense is not None:
            refined = _refine_hybrid_envelope(dense, pages)
            if refined is not None:
                return [refined]
    proposed.append(_hybrid_structural_template(pages, urls))
    proposed.extend(
        _hybrid_structural_template(pages, urls, refined_gaps=frozenset({index}))
        for index in range(1, len(_ENVELOPE_INTERIOR_FRACTIONS) + 2)
    )
    if _HYBRID_KEYED_ROW_CANDIDATE_LIMIT:
        proposed.append(_hybrid_structural_template(pages, urls, keyed_row=True))
    return _unique_templates([template for template in proposed if template is not None])


def _refine_hybrid_envelope(
    template: Template,
    pages: list[list[Tok]],
) -> Template | None:
    """Replace independently certified rich gaps while preserving outer anchors."""
    namer = _Namer()
    namer.reserve(hole.field for hole in template.walk_holes())
    replacements: dict[int, _HybridReplacement] = {}
    for index, part in enumerate(template.parts):
        if not _refinable_hybrid_hole(part):
            continue
        local = _hybrid_local_template(part.samples)
        replacement = None
        if local is not None and _hybrid_replacement_round_trips(template, index, local):
            replacement = _HybridReplacement(index + 1, local.parts)
        if replacement is None:
            replacement = _hybrid_contextual_keyed_replacement(template, index)
        if replacement is None:
            continue
        replacement_template = Template(parts=replacement.parts)
        for hole in replacement_template.walk_holes():
            hole.field = namer.name(hole.field)
        replacements[index] = replacement
    if not replacements:
        return None

    all_indexes = set(replacements)
    combined = _compose_hybrid_refinement(template, replacements, all_indexes)
    if _candidate_round_trips(combined, pages):
        return combined

    accepted: set[int] = set()

    def admit(indexes: tuple[int, ...]) -> None:
        if not indexes:
            return
        trial_indexes = accepted | set(indexes)
        trial = _compose_hybrid_refinement(template, replacements, trial_indexes)
        if _candidate_round_trips(trial, pages):
            accepted.update(indexes)
            return
        if len(indexes) == 1:
            return
        middle = len(indexes) // 2
        admit(indexes[:middle])
        admit(indexes[middle:])

    admit(tuple(replacements))
    if not accepted:
        return None
    return _compose_hybrid_refinement(template, replacements, accepted)


def _hybrid_replacement_round_trips(
    template: Template,
    index: int,
    replacement: Template,
) -> bool:
    source = template.parts[index]
    if not isinstance(source, Hole):
        return False
    left = template.parts[index - 1] if index and isinstance(template.parts[index - 1], str) else ""
    right = (
        template.parts[index + 1]
        if index + 1 < len(template.parts) and isinstance(template.parts[index + 1], str)
        else ""
    )
    candidate = Template(
        parts=[left, *copy.deepcopy(replacement.parts), right],
        sample_count=len(source.samples),
    )
    pages = [tokenize(left + sample + right) for sample in source.samples]
    return _candidate_round_trips(candidate, pages)


def _hybrid_contextual_keyed_replacement(
    template: Template,
    index: int,
) -> _HybridReplacement | None:
    source = template.parts[index]
    if (
        not isinstance(source, Hole)
        or not index
        or index + 1 >= len(template.parts)
        or not isinstance(template.parts[index - 1], str)
        or not isinstance(template.parts[index + 1], str)
    ):
        return None
    left = template.parts[index - 1]
    right = template.parts[index + 1]
    samples = tuple(left + sample + right for sample in source.samples)
    variants = _hybrid_keyed_row_variants(samples)
    if not _hybrid_has_cross_boundary_keyed_rows(
        variants,
        source.samples,
        len(left),
    ):
        return None
    candidate = _hybrid_keyed_rows_template(samples)
    pages = [tokenize(sample) for sample in samples]
    if candidate is None or not _candidate_round_trips(candidate, pages):
        return None
    parts = copy.deepcopy(candidate.parts)
    if not parts or not isinstance(parts[0], str) or not parts[0].startswith(left):
        return None
    parts[0] = parts[0][len(left):]
    if not parts[0]:
        parts.pop(0)
    replacement = Template(parts=parts)
    if _template_literal_bytes(replacement) <= len(
        right.encode("utf-8", errors="surrogateescape")
    ):
        return None
    return _HybridReplacement(index + 2, parts)


def _hybrid_has_cross_boundary_keyed_rows(
    variants: dict[str, tuple[_HybridKeyedRow, ...]],
    gap_samples: tuple[str, ...],
    left_size: int,
) -> bool:
    varying_crosses_gap = False
    constant_starts_in_right = False
    for rows in variants.values():
        values = {row.value for row in rows}
        if len(values) > 1 and all(
            len(row.prefix) + len(row.left) <= left_size + len(sample)
            and left_size < len(row.prefix) + len(row.left) + len(row.value)
            for row, sample in zip(rows, gap_samples, strict=True)
        ):
            varying_crosses_gap = True
        if len(values) == 1 and all(
            len(row.prefix) >= left_size + len(sample)
            for row, sample in zip(rows, gap_samples, strict=True)
        ):
            constant_starts_in_right = True
    return varying_crosses_gap and constant_starts_in_right


def _compose_hybrid_refinement(
    template: Template,
    replacements: dict[int, _HybridReplacement],
    selected: set[int],
) -> Template:
    refined = copy.deepcopy(template)
    parts: list = []

    def append(value: object) -> None:
        if isinstance(value, str) and parts and isinstance(parts[-1], str):
            parts[-1] += value
        elif value != "":
            parts.append(value)

    index = 0
    while index < len(refined.parts):
        replacement = replacements.get(index) if index in selected else None
        if replacement is None:
            append(refined.parts[index])
            index += 1
            continue
        for part in copy.deepcopy(replacement.parts):
            append(part)
        index = replacement.end
    refined.parts = parts
    return refined


def _refinable_hybrid_hole(part: object) -> bool:
    return (
        isinstance(part, Hole)
        and part.kind == "var"
        and part.content_kind == "rich_html"
        and len(part.samples) >= 3
        and len(set(part.samples)) >= 2
    )


def _hybrid_local_template(
    samples: tuple[str, ...],
    *,
    defer_boundary_validation: bool = False,
) -> Template | None:
    """Build locally; optionally defer bare-edge checks to enclosing context."""
    pages = [tokenize(sample) for sample in samples]
    candidates: list[Template] = []
    for allow_iterators in (True, False):
        try:
            candidate = _build_template(
                pages,
                [],
                "region",
                allow_iterators=allow_iterators,
                lcs=_indexed_lcs,
                structural_choices=False,
            )
        except _LcsBudgetExceeded:
            candidate = _build_template(
                pages,
                [],
                "region",
                allow_iterators=allow_iterators,
                lcs=_lcs,
                structural_choices=False,
            )
        if _template_literal_bytes(candidate) > 0:
            candidates.append(candidate)
    keyed = _hybrid_keyed_rows_template(samples)
    if keyed is not None:
        candidates.append(keyed)
    candidates = _unique_templates(candidates)
    candidates.sort(key=_hybrid_candidate_key, reverse=True)
    certified = next(
        (candidate for candidate in candidates if _candidate_round_trips(candidate, pages)),
        None,
    )
    if certified is not None:
        return certified
    if defer_boundary_validation and candidates:
        return candidates[0]
    return _hybrid_structural_split_template(samples)


def _hybrid_structural_split_template(samples: tuple[str, ...]) -> Template | None:
    """Recover a varying prefix before a unique shared local DOM anchor."""
    ordered = tuple(sorted(samples))
    pages = [tokenize(sample) for sample in ordered]
    intervals = _common_reference_intervals([[token.raw for token in page] for page in pages])
    anchors: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []
    for start, end in intervals:
        literal = "".join(token.raw for token in pages[0][start:end])
        if (
            len(canon_literal(literal)) < _HYBRID_LOCAL_MIN_ANCHOR
            or not any(token.kind in {"open", "void", "close"} for token in pages[0][start:end])
            or not all(sample.count(literal) == 1 for sample in ordered)
        ):
            continue
        positions = [sample.index(literal) for sample in ordered]
        prefixes = tuple(sample[:position] for sample, position in zip(ordered, positions, strict=True))
        suffixes = tuple(
            sample[position + len(literal):]
            for sample, position in zip(ordered, positions, strict=True)
        )
        if not any(prefix.strip() for prefix in prefixes) or len(set(prefixes)) < 2:
            continue
        anchors.append((literal, prefixes, suffixes))
    anchors.sort(key=lambda item: (-len(canon_literal(item[0])), item[0]))

    candidates: list[Template] = []
    for literal, prefixes, suffixes in anchors[:_HYBRID_LOCAL_ANCHOR_LIMIT]:
        prefix_pages = [tokenize(prefix) for prefix in prefixes]
        for allow_iterators in (True, False):
            namer = _Namer()
            try:
                prefix = _build_template(
                    prefix_pages,
                    [],
                    "region-prefix",
                    allow_iterators=allow_iterators,
                    lcs=_indexed_lcs,
                    namer=namer,
                    structural_choices=False,
                )
            except _LcsBudgetExceeded:
                prefix = _build_template(
                    prefix_pages,
                    [],
                    "region-prefix",
                    allow_iterators=allow_iterators,
                    lcs=_lcs,
                    namer=namer,
                    structural_choices=False,
                )
            if not _hybrid_has_dominant_optional_value(prefix):
                continue
            parts = [*prefix.parts, literal]
            if len(set(suffixes)) == 1:
                parts.append(suffixes[0])
            elif any(suffix.strip() for suffix in suffixes):
                parts.append(Hole(
                    field=namer.name("region"),
                    kind="var",
                    content_kind="rich_html" if any("<" in suffix for suffix in suffixes) else "atomic",
                    samples=suffixes,
                    presence=_sample_presence(suffixes),
                ))
            candidate = Template(parts=parts, page_type="region", sample_count=len(ordered))
            if _candidate_round_trips(candidate, pages):
                candidates.append(candidate)
    return max(_unique_templates(candidates), key=_hybrid_candidate_key, default=None)


def _hybrid_has_dominant_optional_value(template: Template) -> bool:
    return any(
        hole.kind == "opt"
        and hole.presence >= _HYBRID_LOCAL_DOMINANT_PRESENCE
        and hole.body is not None
        and _hybrid_optional_has_identity(hole.body)
        and any(
            nested.kind == "var" and nested.content_kind == "atomic"
            for nested in hole.body.walk_holes()
        )
        for hole in template.holes()
    )


def _hybrid_optional_has_identity(template: Template) -> bool:
    prefix = next((part for part in template.parts if isinstance(part, str) and part), "")
    return bool(re.search(
        r"<[A-Za-z][^>]*\b(?:class|id|name|role)\s*=",
        prefix,
        flags=re.IGNORECASE,
    ))


def _hybrid_gap_parts(samples: tuple[str, ...], namer: _Namer) -> list:
    """Induce one gap without allowing equal text to become a literal."""
    if not samples or not any(sample.strip() for sample in samples):
        return [samples[0]] if samples else []
    optional = _hybrid_optional_gap(samples, namer)
    if optional is not None:
        return [optional]
    return _hybrid_island_parts(samples, namer)


def _hybrid_optional_gap(samples: tuple[str, ...], namer: _Namer) -> Hole | None:
    present = tuple(sample for sample in samples if sample.strip())
    if not present or len(present) == len(samples):
        return None
    if len(present) == 1:
        # A one-sample optional is intentionally frozen as maximal literal
        # evidence.  It is not a oneof arm and is not relaxed to a var without
        # cross-page variation; a future difference fails the lossless gate and
        # enters drift repair/re-induction.
        body = Template(parts=[present[0]], page_type="region", sample_count=1)
    else:
        # A bare fragment can fail only because leading/trailing bytes have no
        # enclosing anchor.  Defer that edge check: every caller certifies the
        # completed optional/keyed candidate in its full context.
        body = _hybrid_local_template(
            present,
            defer_boundary_validation=True,
        )
        if body is None:
            return None
        for hole in body.walk_holes():
            hole.field = namer.name(hole.field)
    return Hole(
        field=namer.name("region_opt"),
        kind="opt",
        body=body,
        presence=len(present) / len(samples),
        samples=samples,
    )


def _hybrid_keyed_row_variants(
    samples: tuple[str, ...],
) -> dict[str, tuple[_HybridKeyedRow, ...]]:
    if len(samples) < 2:
        return {}
    by_sample = [_hybrid_keyed_rows(sample) for sample in samples]
    labels = set(by_sample[0])
    for rows in by_sample[1:]:
        labels.intersection_update(rows)
    variants: dict[str, tuple[_HybridKeyedRow, ...]] = {}
    for label in sorted(labels, key=lambda value: (value.casefold(), value)):
        if any(len(rows_by_label[label]) != 1 for rows_by_label in by_sample):
            continue
        rows = tuple(rows_by_label[label][0] for rows_by_label in by_sample)
        if len({row.left for row in rows}) != 1 or len({row.right for row in rows}) != 1:
            continue
        variants[label] = rows
    return variants


def _hybrid_keyed_rows_template(samples: tuple[str, ...]) -> Template | None:
    variants = _hybrid_keyed_row_variants(samples)
    if not variants:
        return None
    namer = _Namer()
    parts = _hybrid_keyed_rows_gap(samples, namer, tuple(variants))
    if parts is None or not any(isinstance(part, Hole) for part in parts):
        return None
    template = Template(parts=parts, page_type="region", sample_count=len(samples))
    pages = [tokenize(sample) for sample in samples]
    return template if _candidate_round_trips(template, pages) else None


def _hybrid_keyed_rows_gap(
    samples: tuple[str, ...],
    namer: _Namer,
    labels: tuple[str, ...],
) -> list | None:
    variants = _hybrid_keyed_row_variants(samples)
    labels = tuple(label for label in labels if label in variants)
    if not labels:
        return None
    orders = [
        tuple(sorted(labels, key=lambda label: len(variants[label][sample_index].prefix)))
        for sample_index in range(len(samples))
    ]
    if any(order != orders[0] for order in orders[1:]):
        return None
    ordered_labels = orders[0]
    parts: list = []

    def append(value: object) -> None:
        if isinstance(value, str) and parts and isinstance(parts[-1], str):
            parts[-1] += value
        elif value != "":
            parts.append(value)

    cursors = [0] * len(samples)
    for label in ordered_labels:
        rows = variants[label]
        starts = [len(row.prefix) for row in rows]
        ends = [len(sample) - len(row.suffix) for sample, row in zip(samples, rows, strict=True)]
        if any(start < cursor for start, cursor in zip(starts, cursors, strict=True)):
            return None
        prefixes = tuple(
            sample[cursor:start]
            for sample, cursor, start in zip(samples, cursors, starts, strict=True)
        )
        if any(prefixes):
            for part in _hybrid_gap_parts(prefixes, namer):
                append(part)
        append(rows[0].left)
        values = tuple(row.value for row in rows)
        if len(set(values)) == 1:
            append(values[0])
        else:
            append(Hole(
                field=namer.name(label),
                kind="var",
                content_kind="atomic",
                samples=values,
                presence=_sample_presence(values),
            ))
        append(rows[0].right)
        cursors = ends
    suffixes = tuple(sample[cursor:] for sample, cursor in zip(samples, cursors, strict=True))
    if any(suffixes):
        for part in _hybrid_gap_parts(suffixes, namer):
            append(part)
    return parts


def _hybrid_keyed_rows(sample: str) -> dict[str, list[_HybridKeyedRow]]:
    tokens = tokenize(sample)
    offsets = [0]
    for token in tokens:
        offsets.append(offsets[-1] + len(token.raw))
    closes = _hybrid_matching_closes(tokens)
    parents = _parent_contexts(tokens)
    rows: dict[str, list[_HybridKeyedRow]] = defaultdict(list)
    for row_start, row_end in closes.items():
        if tokens[row_start].kind != "open" or tokens[row_start].name != "tr":
            continue
        cells: list[tuple[str, int, int]] = []
        for index in range(row_start + 1, row_end):
            token = tokens[index]
            if (
                token.kind == "open"
                and token.name in {"th", "td"}
                and parents[index]
                and parents[index][-1][0] == "tr"
                and index in closes
            ):
                cells.append((token.name, index, closes[index]))
        if len(cells) != 2 or cells[1][0] != "td":
            continue
        _label_cell, header_start, header_end = cells[0]
        _value_cell, value_start, value_end = cells[1]
        label = " ".join(
            canon_literal(
                "".join(
                    token.raw
                    for token in tokens[header_start + 1:header_end]
                    if token.kind in {"text", "rawtext"}
                )
            ).split()
        )
        interior = tokens[value_start + 1:value_end]
        if (
            not label
            or len(label) > 96
            or not interior
            or any(token.kind != "text" for token in interior)
        ):
            continue
        raw_value = "".join(token.raw for token in interior)
        value = raw_value.strip()
        if not value or len(value) > 512:
            continue
        leading = len(raw_value) - len(raw_value.lstrip())
        trailing = len(raw_value) - len(raw_value.rstrip())
        value_offset_start = offsets[value_start + 1] + leading
        value_offset_end = offsets[value_end] - trailing
        row_offset_start = offsets[row_start]
        row_offset_end = offsets[row_end + 1]
        rows[label].append(_HybridKeyedRow(
            left=sample[row_offset_start:value_offset_start],
            value=value,
            right=sample[value_offset_end:row_offset_end],
            prefix=sample[:row_offset_start],
            suffix=sample[row_offset_end:],
        ))
    return rows


def _hybrid_matching_closes(tokens: list[Tok]) -> dict[int, int]:
    stack: list[tuple[str, int]] = []
    closes: dict[int, int] = {}
    for index, token in enumerate(tokens):
        if token.kind == "open":
            stack.append((token.name, index))
            continue
        if token.kind != "close":
            continue
        match = next(
            (
                position
                for position in range(len(stack) - 1, -1, -1)
                if stack[position][0] == token.name
            ),
            None,
        )
        if match is None:
            continue
        _name, start = stack[match]
        closes[start] = index
        del stack[match:]
    return closes


def _hybrid_island_parts(samples: tuple[str, ...], namer: _Namer) -> list:
    """Refine only locally anchored, single-value islands inside a gap."""
    if len(samples) > 2:
        local = _hybrid_local_template(samples)
        if local is None:
            return _hybrid_rich_gap(samples, namer)
        for hole in local.walk_holes():
            hole.field = namer.name(hole.field)
        return local.parts
    if len(samples) < 2:
        return _hybrid_rich_gap(samples, namer)
    left, right = (tokenize(sample) for sample in samples)
    left_contexts = _alignment_contexts(left)
    right_contexts = _alignment_contexts(right)
    keys_left = [
        (_hybrid_token_key(token), left_contexts[index])
        for index, token in enumerate(left)
    ]
    keys_right = [
        (_hybrid_token_key(token), right_contexts[index])
        for index, token in enumerate(right)
    ]
    matches = [
        (block.a + offset, block.b + offset)
        for block in SequenceMatcher(None, keys_left, keys_right, autojunk=False).get_matching_blocks()
        for offset in range(block.size)
    ]
    if not matches:
        return _hybrid_rich_gap(samples, namer)

    islands: list[tuple[int, int, int, int, int, int]] = []
    for match_index, (left_index, right_index) in enumerate(matches):
        left_token, right_token = left[left_index], right[right_index]
        if left_token.kind not in {"text", "rawtext"} or right_token.kind != left_token.kind:
            continue
        if not left_token.raw.strip() or left_token.raw == right_token.raw:
            continue
        left_start = left_index
        right_start = right_index
        previous_match = match_index - 1
        while previous_match >= 0:
            pa, pb = matches[previous_match]
            if pa != left_start - 1 or pb != right_start - 1:
                break
            if not _hybrid_anchor_pair(left[pa], right[pb]):
                break
            left_start = pa
            right_start = pb
            previous_match -= 1
        left_end = left_index + 1
        right_end = right_index + 1
        next_match = match_index + 1
        while next_match < len(matches):
            na, nb = matches[next_match]
            if na != left_end or nb != right_end:
                break
            if not _hybrid_anchor_pair(left[na], right[nb]):
                break
            left_end = na + 1
            right_end = nb + 1
            next_match += 1
        if left_start == left_index or left_end == left_index + 1:
            continue
        left_literal = "".join(token.raw for token in left[left_start:left_index])
        right_literal = "".join(token.raw for token in left[left_index + 1:left_end])
        if not left_literal or not right_literal:
            continue
        if len(canon_literal(left_literal)) > 256 or len(canon_literal(right_literal)) > 256:
            continue
        if not all(page.count(left_literal) == 1 for page in samples):
            continue
        if not all(page.count(right_literal) == 1 for page in samples):
            continue
        # Only whitespace may sit beside the target token.  Nested markup or a
        # second data token belongs in the surrounding rich region.
        interior_left = left[left_start:left_end]
        if any(
            token.kind not in {"text", "rawtext", "open", "void", "close", "doctype"}
            for token in interior_left
        ):
            continue
        islands.append((left_start, left_end, right_start, right_end, left_index, right_index))

    islands.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    selected: list[tuple[int, int, int, int, int, int]] = []
    for island in islands:
        if selected and island[0] < selected[-1][1]:
            continue
        selected.append(island)
    if not selected:
        return _hybrid_rich_gap(samples, namer)

    parts: list = []
    left_cursor = right_cursor = 0

    def append(value: object) -> None:
        if isinstance(value, str) and parts and isinstance(parts[-1], str):
            parts[-1] += value
        elif value != "":
            parts.append(value)

    for left_start, left_end, right_start, right_end, left_index, right_index in selected:
        prefix = (
            "".join(token.raw for token in left[left_cursor:left_start]),
            "".join(token.raw for token in right[right_cursor:right_start]),
        )
        if any(prefix):
            parts.append(Hole(
                field=namer.name("region"),
                kind="var",
                content_kind="rich_html" if any("<" in value for value in prefix) else "atomic",
                samples=prefix,
                presence=min(_sample_presence(prefix), 0.99),
            ))
        left_anchor = "".join(token.raw for token in left[left_start:left_index])
        right_anchor = "".join(token.raw for token in left[left_index + 1:left_end])
        append(left_anchor)
        values = (left[left_index].raw.strip(), right[right_index].raw.strip())
        parts.append(Hole(
            field=namer.name(left[left_index].name or "value"),
            kind="var",
            content_kind="atomic",
            samples=values,
            presence=_sample_presence(values),
        ))
        append(right_anchor)
        left_cursor, right_cursor = left_end, right_end
    suffix = (
        "".join(token.raw for token in left[left_cursor:]),
        "".join(token.raw for token in right[right_cursor:]),
    )
    if any(suffix):
        parts.append(Hole(
            field=namer.name("region"),
            kind="var",
            content_kind="rich_html" if any("<" in value for value in suffix) else "atomic",
            samples=suffix,
            presence=min(_sample_presence(suffix), 0.99),
        ))
    return parts


def _hybrid_rich_gap(samples: tuple[str, ...], namer: _Namer) -> list:
    values = tuple(sample.strip() for sample in samples)
    return [Hole(
        field=namer.name("region"),
        kind="var",
        content_kind="rich_html" if any("<" in sample for sample in values) else "atomic",
        samples=values,
        presence=min(_sample_presence(values), 0.99),
    )]


def _hybrid_anchor_pair(left: Tok, right: Tok) -> bool:
    if left.kind != right.kind or left.raw != right.raw:
        return False
    if left.kind in {"open", "void"}:
        return all(name in _HYBRID_STRUCTURAL_ATTRS for name, _value, _quote in left.attrs)
    if left.kind == "text":
        return not left.raw.strip() or len(canon_literal(left.raw)) <= 96
    return left.kind in {"close", "doctype"}


def _hybrid_token_key(token: Tok) -> tuple:
    if token.kind in {"open", "void"}:
        return token.kind, token.name, token.classes
    if token.kind == "close":
        return "close", token.name
    if token.kind == "text":
        return "whitespace" if not token.raw.strip() else "text"
    if token.kind == "rawtext":
        return "rawtext", token.name
    return token.kind,
