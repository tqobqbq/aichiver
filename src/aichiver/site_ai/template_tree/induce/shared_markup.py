"""Maximal shared-markup refinement behind certification gates."""

from __future__ import annotations

import copy

from aichiver.site_ai.template_tree.induce.build import _build_template
from aichiver.site_ai.template_tree.induce.certification import (
    _candidate_is_lossless,
    _candidate_is_self_consistent,
    _hybrid_candidate_key,
    _template_literal_bytes,
)
from aichiver.site_ai.template_tree.induce.hybrid_refinement import (
    _hybrid_local_template,
)
from aichiver.site_ai.template_tree.induce.lcs import (
    _LcsBudgetExceeded,
    _indexed_lcs,
    _lcs,
)
from aichiver.site_ai.template_tree.induce.models import (
    _Namer,
    _SharedMarkupReplacement,
)
from aichiver.site_ai.template_tree.lex import Tok, tokenize
from aichiver.site_ai.template_tree.model import Hole, Template

def _maximal_shared_markup_refinement(
    template: Template,
    pages: list[list[Tok]],
) -> Template:
    """Lift same-shape markup out of rich values behind a lossless hard gate.

    The broad incremental merge intentionally keeps uncertain regions as one
    rich value.  Some of those values nevertheless share an exact DOM shape:
    tags and full-sample constants can then become stable template literals,
    while changing leaves remain vars.  Missing values wrap the refined
    fragment in an optional.  Every accepted step must strictly increase the
    literal template and preserve assert + byte-exact round-trip on every page.
    """
    current = template
    rejected: set[tuple[int, ...]] = set()
    while True:
        proposal = _next_shared_markup_refinement(current, rejected=rejected)
        if proposal is None:
            return current
        path, candidate = proposal
        if (
            _template_literal_bytes(candidate) > _template_literal_bytes(current)
            and _candidate_is_lossless(candidate, pages)
        ):
            current = candidate
            continue
        rejected.add(path)


def _next_shared_markup_refinement(
    template: Template,
    *,
    rejected: set[tuple[int, ...]],
) -> tuple[tuple[int, ...], Template] | None:
    namer = _Namer()
    namer.reserve(hole.field for hole in template.walk_holes())
    return _refine_first_shared_markup(
        template,
        root=template,
        namer=namer,
        rejected=rejected,
        path=(),
    )


def _refine_first_shared_markup(
    template: Template,
    *,
    root: Template,
    namer: _Namer,
    rejected: set[tuple[int, ...]],
    path: tuple[int, ...],
) -> tuple[tuple[int, ...], Template] | None:
    for index, part in enumerate(template.parts):
        part_path = (*path, index)
        if part_path not in rejected:
            replacement = _shared_markup_replacement(part, namer=namer)
            if replacement is not None:
                return part_path, _replace_template_part(root, part_path, replacement)
        if not isinstance(part, Hole):
            continue
        children: list[tuple[int, Template]] = []
        if part.item is not None:
            children.append((0, part.item))
        if part.separator is not None:
            children.append((1, part.separator))
        if part.body is not None:
            children.append((2, part.body))
        children.extend((3 + arm_index, arm) for arm_index, (_name, arm) in enumerate(part.arms or ()))
        for child_index, child in children:
            proposal = _refine_first_shared_markup(
                child,
                root=root,
                namer=namer,
                rejected=rejected,
                path=(*part_path, child_index),
            )
            if proposal is not None:
                return proposal
    return None


def _shared_markup_replacement(
    part: object,
    *,
    namer: _Namer,
) -> _SharedMarkupReplacement | None:
    if not _refinable_shared_markup_hole(part):
        return None
    values = tuple(value for value in part.samples if value.strip())
    if not values:
        return None
    value_pages = [tokenize(value) for value in values]
    candidates = [
        _build_shared_markup_template(value_pages),
        _hybrid_local_template(values),
    ]
    valid = [
        candidate
        for candidate in candidates
        if candidate is not None
        and _template_literal_bytes(candidate) > 0
        and _candidate_is_self_consistent(candidate, value_pages)
    ]
    if not valid:
        return None
    local = copy.deepcopy(max(valid, key=_hybrid_candidate_key))
    renamed_fields: dict[str, str] = {}
    for hole in local.walk_holes():
        old_field = hole.field
        hole.field = namer.name(old_field)
        renamed_fields[old_field] = hole.field
    decisions = _renamed_structural_decisions(local, renamed_fields)
    if len(values) == len(part.samples):
        return _SharedMarkupReplacement(list(local.parts), decisions)
    return _SharedMarkupReplacement(
        parts=[
            Hole(
                field=part.field,
                kind="opt",
                body=Template(
                    parts=list(local.parts),
                    sample_count=len(values),
                    confidence=local.confidence,
                ),
                presence=len(values) / len(part.samples),
            )
        ],
        structural_decisions=decisions,
    )


def _build_shared_markup_template(pages: list[list[Tok]]) -> Template:
    try:
        return _build_template(
            pages,
            [""] * len(pages),
            "region",
            lcs=_indexed_lcs,
        )
    except _LcsBudgetExceeded:
        return _build_template(
            pages,
            [""] * len(pages),
            "region",
            lcs=_lcs,
        )


def _renamed_structural_decisions(
    template: Template,
    renamed_fields: dict[str, str],
) -> list[dict[str, object]]:
    raw = template.meta.get("structural_decisions")
    if not isinstance(raw, list):
        return []
    decisions: list[dict[str, object]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        decision = copy.deepcopy(item)
        field_name = decision.get("field")
        if isinstance(field_name, str) and field_name in renamed_fields:
            decision["field"] = renamed_fields[field_name]
        decisions.append(decision)
    return decisions


def _refinable_shared_markup_hole(part: object) -> bool:
    """Broad maximality candidate; the all-page lossless gate is authoritative."""
    return (
        isinstance(part, Hole)
        and part.kind == "var"
        and part.content_kind == "rich_html"
        and part.stored
        and part.embedded is None
        and part.embedded_align is None
        and not part.volatile
        and not part.opaque
        and part.assert_depth == "deep"
        and part.extract
        and len(part.samples) >= 2
        and any(_standalone_markup_fragment(sample) for sample in part.samples)
    )


def _standalone_markup_fragment(value: str) -> bool:
    tokens = [
        token
        for token in tokenize(value)
        if not (token.kind in {"text", "rawtext"} and not token.raw.strip())
    ]
    markup = {"open", "close", "void"}
    return bool(
        tokens
        and tokens[0].kind in markup
        and tokens[-1].kind in markup
        and tokens[0].name
        and tokens[-1].name
    )


def _replace_template_part(
    root: Template,
    path: tuple[int, ...],
    replacement: _SharedMarkupReplacement | list[object],
) -> Template:
    replacement_parts = (
        replacement.parts
        if isinstance(replacement, _SharedMarkupReplacement)
        else replacement
    )
    replacement_decisions = (
        replacement.structural_decisions
        if isinstance(replacement, _SharedMarkupReplacement)
        else []
    )
    refined = copy.deepcopy(root)
    current = refined
    cursor = 0
    while cursor + 1 < len(path):
        part = current.parts[path[cursor]]
        if not isinstance(part, Hole):
            raise AssertionError("shared-markup refinement path crossed a literal")
        child = path[cursor + 1]
        if child == 0:
            current = part.item  # type: ignore[assignment]
        elif child == 1:
            current = part.separator  # type: ignore[assignment]
        elif child == 2:
            current = part.body  # type: ignore[assignment]
        else:
            current = (part.arms or ())[child - 3][1]
        if current is None:
            raise AssertionError("shared-markup refinement path crossed a missing child")
        cursor += 2
    index = path[-1]
    source = current.parts[index]
    current.parts = _merged_parts(
        [
            *current.parts[:index],
            *copy.deepcopy(replacement_parts),
            *current.parts[index + 1:],
        ]
    )
    source_field = source.field if isinstance(source, Hole) else None
    raw_decisions = refined.meta.get("structural_decisions")
    existing = (
        [copy.deepcopy(item) for item in raw_decisions if isinstance(item, dict)]
        if isinstance(raw_decisions, list)
        else []
    )
    decisions = [
        item
        for item in existing
        if source_field is None or item.get("field") != source_field
    ]
    decisions.extend(copy.deepcopy(replacement_decisions))
    if decisions:
        refined.meta["structural_decisions"] = decisions
    else:
        refined.meta.pop("structural_decisions", None)
    return refined


def _merged_parts(parts: list[object]) -> list[object]:
    merged: list[object] = []
    for part in parts:
        if isinstance(part, str) and merged and isinstance(merged[-1], str):
            merged[-1] += part
        elif part != "":
            merged.append(part)
    return merged
