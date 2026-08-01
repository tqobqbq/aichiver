"""Exact field relations shared by induction and the review tools.

Only observed, byte-exact relations are handled here.  Semantic transforms stay
in the LLM-facing relation scanner; deterministic induction may safely collapse
an exact equality because the later value remains asserted by an ``identity``
derive and any future inequality is preserved as drift plus residual.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Iterable, Sequence

from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_template


def aligned_scalar_fields(
    per_sample: list[dict[str, list[str]]],
) -> dict[str, tuple[str, ...]]:
    """Return varying, non-blank scalar columns present in every observation."""
    if len(per_sample) < 2:
        return {}
    out: dict[str, tuple[str, ...]] = {}
    for name in {name for values in per_sample for name in values}:
        columns = [values.get(name, []) for values in per_sample]
        if all(len(column) == 1 and column[0].strip() for column in columns):
            aligned = tuple(column[0] for column in columns)
            if len(set(aligned)) > 1:
                out[name] = aligned
    return out


def exact_equal_pairs(
    per_sample: list[dict[str, list[str]]],
) -> tuple[tuple[str, str], ...]:
    """Pairs whose varying scalar values are exactly equal on every observation."""
    aligned = aligned_scalar_fields(per_sample)
    names = sorted(aligned)
    return tuple(
        (left, right)
        for index, left in enumerate(names)
        for right in names[index + 1 :]
        if aligned[left] == aligned[right]
    )


@dataclass(frozen=True, slots=True)
class _FieldCandidate:
    hole: Hole
    can_derive: bool


@dataclass(frozen=True, slots=True)
class _ScopeObservation:
    sample_index: int
    record: dict


@dataclass(frozen=True, slots=True)
class IdentityRelationScope:
    """One identity relation that the runtime can evaluate in one record frame."""

    root: Template
    frame: Template
    source: Hole
    target: Hole


def resolve_identity_relation_scope(
    template: Template,
    source: Hole,
    target: Hole,
    *,
    target_must_be_stored: bool = True,
) -> IdentityRelationScope:
    """Resolve a requested source/target pair to the target's execution frame.

    The derive DSL reads ``record.get(field)`` at the point where the target is
    extracted.  Final stored addresses are therefore insufficient: a deep scope
    extracts into a child record and merges it only after that scope completes.
    This resolver mirrors that execution order and deliberately rejects any
    relation that cannot be represented by the current bare-field derive DSL.
    """

    if source is target:
        raise ValueError("identity relation source and target must differ")
    target_frames: list[tuple[Template, list[_FieldCandidate]]] = []
    for frame in _active_template_frames(template):
        candidates = _relation_scope_candidates(frame)
        if any(candidate.hole is target and candidate.can_derive for candidate in candidates):
            target_frames.append((frame, candidates))
    if len(target_frames) != 1:
        raise ValueError(
            "identity relation target must be an active ordinary atomic leaf"
        )

    frame, candidates = target_frames[0]
    target_index = next(
        index
        for index, candidate in enumerate(candidates)
        if candidate.hole is target and candidate.can_derive
    )
    source_indexes = [
        index
        for index, candidate in enumerate(candidates)
        if candidate.hole is source
    ]
    if len(source_indexes) != 1 or source_indexes[0] >= target_index:
        raise ValueError(
            "identity relation source must be an earlier field in the target execution scope"
        )
    if not _stored_leaf(source):
        raise ValueError(
            "identity relation source must be an active stored ordinary atomic leaf"
        )
    if target_must_be_stored and not _stored_leaf(target):
        raise ValueError(
            "identity relation target must currently be a stored ordinary atomic leaf"
        )

    name_counts = Counter(candidate.hole.field for candidate in candidates)
    ambiguous = sorted(
        field
        for field in {source.field, target.field}
        if name_counts[field] != 1
    )
    if ambiguous:
        raise ValueError(
            "identity relation fields are ambiguous in the target execution scope: "
            + ", ".join(ambiguous)
        )
    return IdentityRelationScope(
        root=template,
        frame=frame,
        source=source,
        target=target,
    )


def verify_exact_identity_relation(
    relation: IdentityRelationScope,
    extracted_rows: Sequence[dict],
    sample_ids: Sequence[object],
) -> int:
    """Verify equality in every execution-frame occurrence of every sample.

    Values are intentionally never included in errors: callers may expose the
    message to an LLM, while capture IDs and occurrence indexes are sufficient
    to select the next bounded diagnostic action.
    """

    if len(extracted_rows) != len(sample_ids):
        raise ValueError("identity relation evidence is incomplete")
    scopes: dict[int, tuple[Template, list[_ScopeObservation]]] = {}
    for sample_index, record in enumerate(extracted_rows):
        _collect_scope_records(relation.root, record, sample_index, scopes)
    observations = scopes.get(id(relation.frame))
    by_sample: dict[int, list[_ScopeObservation]] = defaultdict(list)
    if observations is not None:
        for observation in observations[1]:
            by_sample[observation.sample_index].append(observation)

    verified = 0
    for sample_index, sample_id in enumerate(sample_ids):
        current = by_sample.get(sample_index, [])
        if not current:
            raise ValueError(
                f"identity relation target scope is absent from capture {sample_id}"
            )
        for occurrence, observation in enumerate(current, 1):
            record = observation.record
            if (
                relation.source.field not in record
                or relation.target.field not in record
                or not _is_scalar(record.get(relation.source.field))
                or not _is_scalar(record.get(relation.target.field))
            ):
                raise ValueError(
                    "identity relation fields are absent or non-scalar in "
                    f"capture {sample_id} occurrence {occurrence}"
                )
            if record[relation.source.field] != record[relation.target.field]:
                raise ValueError(
                    "identity relation is not exact in "
                    f"capture {sample_id} occurrence {occurrence}"
                )
            verified += 1
    return verified


def collapse_exact_equal_fields(template: Template, html_samples: Iterable[str]) -> int:
    """Replace proven-redundant later stored leaves with identity derives.

    The proof is deliberately narrow:

    * every input page must cleanly extract with the unmodified template;
    * candidates are ordinary stored leaves in one executable record scope;
    * both columns are non-blank, varying, and exactly equal on every scope
      instance; and
    * the source occurs first and the derive target name is globally unique.

    Literals, structure, field names, and induction are untouched.  A final
    extraction pass certifies the modified template; failure rolls back only the
    proposed derives.
    """
    pages = tuple(html_samples)
    if len(pages) < 2:
        return 0
    try:
        plan = compile_template(template)
    except ValueError:
        return 0

    extracted: list[dict] = []
    for html in pages:
        result = assert_extract(plan, html)
        if result.status != "ok":
            return 0
        extracted.append(result.extracted)

    scopes: dict[int, tuple[Template, list[_ScopeObservation]]] = {}
    for sample_index, record in enumerate(extracted):
        _collect_scope_records(template, record, sample_index, scopes)

    field_counts = Counter(hole.field for hole in template.walk_holes())
    changed: list[Hole] = []
    visited: set[int] = set()
    _collapse_template_scopes(template, scopes, field_counts, changed, visited)
    if not changed:
        return 0

    try:
        collapsed = compile_template(template)
    except ValueError:
        _rollback(changed)
        return 0
    if any(assert_extract(collapsed, html).status != "ok" for html in pages):
        _rollback(changed)
        return 0
    return len(changed)


def _collect_scope_records(
    template: Template,
    record: dict,
    sample_index: int,
    scopes: dict[int, tuple[Template, list[_ScopeObservation]]],
) -> None:
    if not isinstance(record, dict):
        return
    entry = scopes.setdefault(id(template), (template, []))
    entry[1].append(_ScopeObservation(sample_index, record))
    for hole in template.holes():
        if hole.opaque:
            continue
        value = record.get(hole.field)
        if hole.kind == "scope":
            if hole.body is not None and hole.extract and hole.assert_depth == "deep":
                _collect_scope_records(hole.body, record, sample_index, scopes)
        elif hole.kind == "iter" and hole.item is not None and isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    _collect_scope_records(hole.item, item, sample_index, scopes)
        elif hole.kind == "opt" and hole.body is not None and isinstance(value, dict):
            _collect_scope_records(hole.body, value, sample_index, scopes)
        elif hole.kind == "oneof" and isinstance(value, dict):
            form = value.get("form")
            for name, arm in hole.arms or ():
                if name == form:
                    _collect_scope_records(arm, value, sample_index, scopes)
                    break


def _active_template_frames(template: Template):
    """Yield execution frames that can store/assert values at runtime."""

    yield template
    for hole in template.holes():
        if hole.opaque:
            continue
        if hole.kind == "scope":
            if (
                hole.body is not None
                and hole.extract
                and hole.assert_depth == "deep"
            ):
                yield from _active_template_frames(hole.body)
        elif hole.kind == "iter" and hole.item is not None:
            yield from _active_template_frames(hole.item)
        elif hole.kind == "opt" and hole.body is not None:
            yield from _active_template_frames(hole.body)
        elif hole.kind == "oneof":
            for _name, arm in hole.arms or ():
                yield from _active_template_frames(arm)


def _relation_scope_candidates(template: Template) -> list[_FieldCandidate]:
    """Fields visible while one template frame executes, in execution order."""

    out: list[_FieldCandidate] = []
    for hole in template.holes():
        if _ordinary_atomic_leaf(hole):
            out.append(_FieldCandidate(hole, can_derive=True))
        elif (
            hole.kind == "scope"
            and not hole.opaque
            and hole.body is not None
            and hole.extract
            and hole.assert_depth == "deep"
        ):
            # Values from a completed deep scope are merged into the parent
            # record and are legal sources for later parent targets.  A target
            # inside that scope, however, executes before the merge and must be
            # resolved against the scope body's own frame.
            out.extend(
                _FieldCandidate(candidate.hole, can_derive=False)
                for candidate in _relation_scope_candidates(hole.body)
            )
    return out


def _collapse_template_scopes(
    template: Template,
    scopes: dict[int, tuple[Template, list[_ScopeObservation]]],
    field_counts: Counter[str],
    changed: list[Hole],
    visited: set[int],
) -> None:
    if id(template) in visited:
        return
    visited.add(id(template))
    for hole in template.holes():
        if hole.kind == "scope":
            if hole.body is not None and hole.extract and hole.assert_depth == "deep":
                _collapse_template_scopes(hole.body, scopes, field_counts, changed, visited)
        elif hole.kind == "iter" and hole.item is not None:
            _collapse_template_scopes(hole.item, scopes, field_counts, changed, visited)
        elif hole.kind == "opt" and hole.body is not None:
            _collapse_template_scopes(hole.body, scopes, field_counts, changed, visited)
        elif hole.kind == "oneof":
            for _name, arm in hole.arms or ():
                _collapse_template_scopes(arm, scopes, field_counts, changed, visited)

    observations = scopes.get(id(template))
    if (
        observations is None
        or len({observation.sample_index for observation in observations[1]}) < 2
    ):
        return
    candidates = _scope_candidates(template)
    name_counts = Counter(candidate.hole.field for candidate in candidates)
    candidates = [
        candidate
        for candidate in candidates
        if name_counts[candidate.hole.field] == 1
    ]
    if len(candidates) < 2:
        return

    legal_sources = _derive_scope_fields(template)
    per_sample = [
        {
            candidate.hole.field: [str(observation.record[candidate.hole.field])]
            if _is_scalar(observation.record.get(candidate.hole.field))
            else []
            for candidate in candidates
        }
        for observation in observations[1]
    ]
    aligned = aligned_scalar_fields(per_sample)
    equal_groups: dict[tuple[str, ...], list[_FieldCandidate]] = defaultdict(list)
    for candidate in candidates:
        values = aligned.get(candidate.hole.field)
        if values is not None:
            equal_groups[values].append(candidate)

    for group in equal_groups.values():
        if len(group) < 2:
            continue
        source = next(
            (
                candidate
                for candidate in group
                if candidate.hole.stored
                and candidate.hole.field in legal_sources
            ),
            None,
        )
        if source is None:
            continue
        for target in group[group.index(source) + 1 :]:
            if (
                not target.can_derive
                or not target.hole.stored
                or field_counts[target.hole.field] != 1
            ):
                continue
            target.hole.derive = ["identity", {"field": source.hole.field}]
            changed.append(target.hole)


def _scope_candidates(template: Template) -> list[_FieldCandidate]:
    return [
        candidate
        for candidate in _relation_scope_candidates(template)
        if candidate.hole.stored
    ]


def _ordinary_atomic_leaf(hole: Hole) -> bool:
    return (
        hole.kind == "var"
        and hole.content_kind == "atomic"
        and not hole.volatile
        and not hole.opaque
        and not hole.default
        and hole.embedded is None
        and not any(hole.subtemplates())
    )


def _stored_leaf(hole: Hole) -> bool:
    return _ordinary_atomic_leaf(hole) and hole.stored


def _is_scalar(value: object) -> bool:
    return value is not None and not isinstance(value, (dict, list, tuple, set))


def _derive_scope_fields(template: Template) -> set[str]:
    # Local import avoids the template_tree package initialisation cycle while
    # keeping induction and production governance on the same scope semantics.
    from webarchiver.site_ai.codec_governance_meta import _codec_record_fields

    return _codec_record_fields(template)


def _rollback(changed: list[Hole]) -> None:
    for hole in changed:
        hole.derive = None


__all__ = [
    "IdentityRelationScope",
    "aligned_scalar_fields",
    "collapse_exact_equal_fields",
    "exact_equal_pairs",
    "resolve_identity_relation_scope",
    "verify_exact_identity_relation",
]
