from __future__ import annotations

from collections.abc import Sequence

from site_package_sdk.template_tree.lex import tokenize

_MARKUP_KINDS = frozenset({"open", "close", "void"})
_COMMON_SHAPE_LIMIT = 40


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



__all__ = ["markup_profile"]
