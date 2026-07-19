from __future__ import annotations

from collections.abc import Mapping, Sequence

from webarchiver.site_ai.template_tree.lex import tokenize

_MARKUP_KINDS = frozenset({"open", "close", "void"})
_COMMON_SHAPE_LIMIT = 40
SHARED_MARKUP_PAGE_SIZE = 12


def markup_profile(
    values: Sequence[object],
    *,
    excluded_reason: str | None = None,
) -> dict[str, object]:
    all_shapes: list[tuple[tuple[str, str], ...]] = []
    for value in values:
        shape = tuple(
            (token.kind, token.name)
            for token in tokenize(str(value))
            if token.kind in _MARKUP_KINDS and token.name
        )
        all_shapes.append(shape)
    shapes = [shape for shape in all_shapes if shape]
    shape_count = len(set(shapes))
    common_shape = (
        shapes[0]
        if shapes and len(shapes) == len(all_shapes) and shape_count == 1
        else _common_balanced_block(all_shapes)
    )
    common_tags = {name for _kind, name in common_shape}
    profile: dict[str, object] = {
        "profiled_values": len(values),
        "tagged_values": len(shapes),
        "shape_count": shape_count,
        "common_tags": sorted(common_tags)[:20],
        "common_shape": [
            {"kind": kind, "tag": name}
            for kind, name in common_shape[:_COMMON_SHAPE_LIMIT]
        ],
        "common_shape_total": len(common_shape),
        "common_shape_truncated": len(common_shape) > _COMMON_SHAPE_LIMIT,
        "must_lift_shared_markup": bool(
            excluded_reason is None
            and len(shapes) >= 2
            and common_shape
        ),
    }
    if excluded_reason is not None:
        profile["excluded_reason"] = excluded_reason
    return profile


def _common_balanced_block(
    shapes: Sequence[tuple[tuple[str, str], ...]],
) -> tuple[tuple[str, str], ...]:
    """Longest reliable balanced block from the canonical shortest shape.

    Contiguity and tag balance keep ``common_shape`` structural rather than a
    loose ordered lower bound. Equal prefix or suffix offsets must also align it,
    so shifted repeated patterns cannot become false mandatory work.
    """
    if not shapes or any(not shape for shape in shapes):
        return ()
    reference = min(shapes, key=lambda shape: (len(shape), shape))
    candidates: list[tuple[int, tuple[tuple[str, str], ...]]] = []
    for mask in (_prefix_match_mask(shapes, reference), _suffix_match_mask(shapes, reference)):
        for start, end in _true_runs(mask):
            block = _longest_balanced_chain(reference, start, end)
            if block:
                candidates.append((start, block))
    if not candidates:
        return ()
    _start, common = min(
        candidates,
        key=lambda item: (-len(item[1]), item[1], item[0]),
    )
    return common


def _prefix_match_mask(
    shapes: Sequence[tuple[tuple[str, str], ...]],
    reference: tuple[tuple[str, str], ...],
) -> tuple[bool, ...]:
    return tuple(
        all(index < len(shape) and shape[index] == token for shape in shapes)
        for index, token in enumerate(reference)
    )


def _suffix_match_mask(
    shapes: Sequence[tuple[tuple[str, str], ...]],
    reference: tuple[tuple[str, str], ...],
) -> tuple[bool, ...]:
    length = len(reference)
    return tuple(
        all(
            offset <= len(shape)
            and shape[len(shape) - offset] == token
            for shape in shapes
        )
        for index, token in enumerate(reference)
        for offset in (length - index,)
    )


def _true_runs(mask: Sequence[bool]) -> tuple[tuple[int, int], ...]:
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for index, value in enumerate((*mask, False)):
        if value and start is None:
            start = index
        elif not value and start is not None:
            runs.append((start, index))
            start = None
    return tuple(runs)


def _longest_balanced_chain(
    reference: tuple[tuple[str, str], ...],
    start: int,
    end: int,
) -> tuple[tuple[str, str], ...]:
    """Find the longest concatenation of balanced units inside ``[start, end)``."""
    unit_end: dict[int, int] = {}
    stack: list[tuple[str, int]] = []
    for index in range(start, end):
        kind, name = reference[index]
        if kind == "open":
            stack.append((name, index))
        elif kind == "close":
            if not stack or stack[-1][0] != name:
                stack.clear()
            else:
                _open_name, open_index = stack.pop()
                unit_end[open_index] = index + 1
        elif kind == "void":
            unit_end[index] = index + 1

    chain_end: dict[int, int] = {}
    for index in range(end - 1, start - 1, -1):
        unit = unit_end.get(index)
        if unit is None:
            continue
        chain_end[index] = chain_end.get(unit, unit)
    candidates = [
        (index, finish)
        for index, finish in chain_end.items()
        if finish > index
    ]
    if not candidates:
        return ()
    block_start, block_end = max(
        candidates,
        key=lambda item: (item[1] - item[0], -item[0]),
    )
    return reference[block_start:block_end]


def row_markup_profile(row: Mapping[str, object]) -> dict[str, object]:
    aggregate = row.get("markup")
    if isinstance(aggregate, Mapping):
        common_tags = aggregate.get("common_tags")
        raw_common_shape = aggregate.get("common_shape")
        common_shape = (
            [dict(item) for item in raw_common_shape if isinstance(item, Mapping)]
            if isinstance(raw_common_shape, list)
            else []
        )
        common_shape_total = int(
            aggregate.get("common_shape_total") or len(common_shape)
        )
        profile = {
            "profiled_values": int(aggregate.get("profiled_values") or 0),
            "tagged_values": int(aggregate.get("tagged_values") or 0),
            "shape_count": int(aggregate.get("shape_count") or 0),
            "common_tags": (
                [str(tag) for tag in common_tags]
                if isinstance(common_tags, list)
                else []
            ),
            "common_shape": common_shape,
            "common_shape_total": common_shape_total,
            "common_shape_truncated": bool(
                aggregate.get("common_shape_truncated")
            ) or common_shape_total > len(common_shape),
            "must_lift_shared_markup": bool(
                aggregate.get("must_lift_shared_markup")
            ),
        }
        excluded_reason = aggregate.get("excluded_reason")
        if isinstance(excluded_reason, str) and excluded_reason:
            profile["excluded_reason"] = excluded_reason
        return profile
    values = row.get("values")
    return markup_profile(values if isinstance(values, list) else [])


def shared_markup_candidate(
    row: Mapping[str, object],
) -> dict[str, object] | None:
    markup = row_markup_profile(row)
    if int(markup["tagged_values"]) < 2 or markup.get("excluded_reason"):
        return None
    return {
        "field": str(row.get("field") or ""),
        "present_on": int(row.get("present_on") or 0),
        "occurrences": int(row.get("occurrences") or 0),
        "distinct": int(row.get("distinct") or 0),
        "markup_values": int(markup["tagged_values"]),
        "shape_count": int(markup["shape_count"]),
        "common_tags": list(markup["common_tags"]),
        "common_shape": list(markup["common_shape"]),
        "common_shape_total": int(markup["common_shape_total"]),
        "common_shape_truncated": bool(markup["common_shape_truncated"]),
        "must_lift_shared_markup": bool(markup["must_lift_shared_markup"]),
    }


def shared_markup_candidates(
    rows: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    return [
        candidate
        for row in rows
        if (candidate := shared_markup_candidate(row)) is not None
    ]


def shared_markup_candidate_page(
    candidates: Sequence[dict[str, object]],
    *,
    offset: int,
    limit: int,
) -> tuple[list[dict[str, object]], int | None]:
    if offset < 0:
        raise ValueError("shared markup offset must be non-negative")
    if limit < 1:
        raise ValueError("shared markup page size must be positive")
    end = min(offset + limit, len(candidates))
    page = list(candidates[offset:end])
    return page, end if end < len(candidates) else None


def audit_shared_markup_rows(
    rows: Sequence[Mapping[str, object]],
    *,
    page_size: int,
) -> dict[str, object]:
    """Traverse the same deterministic candidate pages exposed to the agent."""
    candidates = shared_markup_candidates(rows)
    must_lift: list[dict[str, object]] = []
    offsets: list[int] = []
    offset = 0
    while offset < len(candidates):
        offsets.append(offset)
        page, next_offset = shared_markup_candidate_page(
            candidates,
            offset=offset,
            limit=page_size,
        )
        must_lift.extend(
            candidate
            for candidate in page
            if candidate["must_lift_shared_markup"] is True
        )
        if next_offset is None:
            break
        offset = next_offset
    return {
        "candidate_count": len(candidates),
        "markup_offsets_scanned": offsets,
        "must_lift_count": len(must_lift),
        "must_lift_shared_markup": must_lift,
    }


__all__ = [
    "SHARED_MARKUP_PAGE_SIZE",
    "audit_shared_markup_rows",
    "markup_profile",
    "row_markup_profile",
    "shared_markup_candidate",
    "shared_markup_candidate_page",
    "shared_markup_candidates",
]
