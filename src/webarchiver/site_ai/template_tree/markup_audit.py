from __future__ import annotations

from collections.abc import Mapping, Sequence

from webarchiver.site_ai.template_tree.lex import tokenize

_MARKUP_KINDS = frozenset({"open", "close", "void"})
SHARED_MARKUP_PAGE_SIZE = 12


def markup_profile(
    values: Sequence[object],
    *,
    excluded_reason: str | None = None,
) -> dict[str, object]:
    shapes: list[tuple[tuple[str, str], ...]] = []
    tag_sets: list[set[str]] = []
    for value in values:
        shape = tuple(
            (token.kind, token.name)
            for token in tokenize(str(value))
            if token.kind in _MARKUP_KINDS and token.name
        )
        if not shape:
            continue
        shapes.append(shape)
        tag_sets.append({name for _kind, name in shape})
    common_tags = set.intersection(*tag_sets) if tag_sets else set()
    shape_count = len(set(shapes))
    profile: dict[str, object] = {
        "profiled_values": len(values),
        "tagged_values": len(shapes),
        "shape_count": shape_count,
        "common_tags": sorted(common_tags)[:20],
        "must_lift_shared_markup": bool(
            excluded_reason is None
            and len(shapes) >= 2
            and shape_count == 1
            and common_tags
        ),
    }
    if excluded_reason is not None:
        profile["excluded_reason"] = excluded_reason
    return profile


def row_markup_profile(row: Mapping[str, object]) -> dict[str, object]:
    aggregate = row.get("markup")
    if isinstance(aggregate, Mapping):
        common_tags = aggregate.get("common_tags")
        profile = {
            "profiled_values": int(aggregate.get("profiled_values") or 0),
            "tagged_values": int(aggregate.get("tagged_values") or 0),
            "shape_count": int(aggregate.get("shape_count") or 0),
            "common_tags": (
                [str(tag) for tag in common_tags]
                if isinstance(common_tags, list)
                else []
            ),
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
