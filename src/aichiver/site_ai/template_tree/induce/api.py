"""Public orchestration for deterministic template induction."""

from __future__ import annotations

import copy
import gc
from contextlib import contextmanager
from threading import RLock
from typing import Iterable

from aichiver.site_ai.template_tree.induce.anchors import (
    _anchor_envelope_templates,
)
from aichiver.site_ai.template_tree.induce.build import _build_template
from aichiver.site_ai.template_tree.induce.certification import (
    _candidate_is_lossless,
    _candidate_is_self_consistent,
    _hybrid_candidate_key,
    _unique_templates,
)
from aichiver.site_ai.template_tree.induce.hybrid_refinement import (
    _hybrid_structural_templates,
)
from aichiver.site_ai.template_tree.induce.lcs import (
    _Lcs,
    _LcsBudgetExceeded,
    _indexed_lcs,
    _lcs,
)
from aichiver.site_ai.template_tree.induce.models import _Namer
from aichiver.site_ai.template_tree.induce.shared_markup import (
    _maximal_shared_markup_refinement,
)
from aichiver.site_ai.template_tree.induce.structure import (
    _arms_route_uniquely,
    _bisect_members,
    _component_core_shape,
    _page_dom_shape,
    _page_order_key,
    _read_samples,
    _rich_structural_envelope,
    _shape_summary,
    _stable_form_name,
    _url_patterns,
)
from aichiver.site_ai.template_tree.lex import Tok, tokenize
from aichiver.site_ai.template_tree.model import Hole, Template
from aichiver.site_ai.template_tree.relations import collapse_exact_equal_fields

_CONSERVATIVE_HOLE_THRESHOLD = 128
_INDUCTION_GC_LOCK = RLock()


@contextmanager
def _induction_gc_guard():
    """Keep cyclic GC out of deep, allocation-heavy induction stacks.

    CPython may otherwise start a collection inside nested hybrid construction
    while large tracked token graphs from earlier runs are still pending.  The
    process-global GC switch is serialized, restored exactly, and refcounting
    remains active throughout; normal collection resumes between inductions.
    """
    with _INDUCTION_GC_LOCK:
        was_enabled = gc.isenabled()
        if was_enabled:
            gc.disable()
        try:
            yield
        finally:
            if was_enabled:
                gc.enable()


def induce(samples: Iterable[dict | str]) -> list[Template]:
    """Induce one maximal template with deterministic local DOM ``oneof`` forms.

    Pages are canonicalised once and merged incrementally; no page-pair
    clustering is used.  Values and attributes relax to ordinary holes.  Only
    repeated, incompatible DOM shapes become forms, while optional/subsequence
    shapes remain optionals and unsupported structural alternatives become one
    rich value with compact review evidence.
    """
    with _induction_gc_guard():
        pages, urls = _read_samples(samples)
        if not pages:
            return []
        order = sorted(range(len(pages)), key=lambda index: _page_order_key(pages[index]))
        ordered_pages = [pages[index] for index in order]
        ordered_urls = [urls[index] for index in order]
        members = tuple(range(len(ordered_pages)))
        certified = _certified_candidates(
            ordered_pages,
            ordered_urls,
            members,
            lcs=_indexed_lcs,
            include_alternatives=False,
            allow_nway_hybrids=True,
        )
        template = _unified_certified_fallback(
            ordered_pages,
            ordered_urls,
            certified=certified,
        )
        template = _maximal_shared_markup_refinement(template, ordered_pages)
        template = _relax_standard_optional_directives(template)
        collapse_exact_equal_fields(
            template,
            ("".join(token.raw for token in page) for page in ordered_pages),
        )
        return [template]


def _relax_standard_optional_directives(template: Template) -> Template:
    """Let non-content document policy directives appear or disappear.

    A robots directive is deployment/search policy rather than reader-facing
    page structure. Sites commonly add or remove it independently of the
    underlying route. Keeping a full-sample directive as a mandatory literal
    overfits a codec even when every content-bearing node is unchanged.
    """

    relaxed = copy.deepcopy(template)
    namer = _Namer()
    namer.reserve(hole.field for hole in relaxed.walk_holes())

    def append_literal(parts: list[object], value: str) -> None:
        if not value:
            return
        if parts and isinstance(parts[-1], str):
            parts[-1] += value
        else:
            parts.append(value)

    def visit(current: Template) -> None:
        parts: list[object] = []
        for part in current.parts:
            if isinstance(part, Hole):
                for child in part.subtemplates():
                    visit(child)
                parts.append(part)
                continue
            for token in tokenize(part):
                if (
                    token.kind == "void"
                    and token.name == "meta"
                    and token.attr_map.get("name", "").casefold() == "robots"
                ):
                    parts.append(
                        Hole(
                            field=namer.name("robots_meta_opt"),
                            kind="opt",
                            body=Template(parts=[token.raw], page_type="region"),
                        )
                    )
                else:
                    append_literal(parts, token.raw)
        current.parts = parts

    visit(relaxed)
    return relaxed


def _certified_candidates(
    pages: list[list[Tok]],
    urls: list[str],
    members: tuple[int, ...],
    *,
    lcs: _Lcs = _lcs,
    include_alternatives: bool = True,
    allow_nway_hybrids: bool = False,
) -> list[tuple[tuple[int, ...], Template]]:
    member_pages = [pages[index] for index in members]
    member_urls = [urls[index] for index in members]
    try:
        template = _build_template(
            member_pages,
            member_urls,
            "pending",
            lcs=lcs,
        )
    except _LcsBudgetExceeded:
        if lcs is not _lcs:
            return _certified_candidates(
                pages,
                urls,
                members,
                lcs=_lcs,
                include_alternatives=include_alternatives,
                allow_nway_hybrids=allow_nway_hybrids,
            )
        raise
    if template is not None and _candidate_is_self_consistent(template, member_pages):
        return _with_conservative_candidate(
            members,
            template,
            member_pages,
            member_urls,
            include_alternatives=include_alternatives,
            allow_nway_hybrids=allow_nway_hybrids,
        )
    try:
        without_iterators = _build_template(
            member_pages,
            member_urls,
            "pending",
            allow_iterators=False,
            lcs=lcs,
        )
    except _LcsBudgetExceeded:
        if lcs is not _lcs:
            return _certified_candidates(
                pages,
                urls,
                members,
                lcs=_lcs,
                include_alternatives=include_alternatives,
                allow_nway_hybrids=allow_nway_hybrids,
            )
        raise
    if without_iterators is not None and _candidate_is_self_consistent(without_iterators, member_pages):
        return _with_conservative_candidate(
            members,
            without_iterators,
            member_pages,
            member_urls,
            include_alternatives=include_alternatives,
            allow_nway_hybrids=allow_nway_hybrids,
        )
    dense, conservative = _anchor_envelope_templates(member_pages, member_urls)
    if len(member_pages) == 2:
        hybrids = _hybrid_structural_templates(member_pages, member_urls, dense=dense)
        proposed_envelopes = (dense, conservative, *hybrids)
    elif allow_nway_hybrids:
        hybrids = _hybrid_structural_templates(member_pages, member_urls, dense=dense)
        proposed_envelopes = (*hybrids, dense, conservative)
    else:
        proposed_envelopes = (dense,)
    envelopes = [
        template
        for template in proposed_envelopes
        if template is not None and _candidate_is_lossless(template, member_pages)
    ]
    if envelopes:
        envelopes = _unique_templates(envelopes)
        if allow_nway_hybrids:
            envelopes.sort(key=_hybrid_candidate_key, reverse=True)
        return [(members, template) for template in envelopes]
    if len(members) == 1:
        raise RuntimeError("template induction failed self-consistency for a single sample")
    left, right = _bisect_members(pages, members)
    return [
        *_certified_candidates(
            pages,
            urls,
            left,
            lcs=lcs,
            include_alternatives=include_alternatives,
            allow_nway_hybrids=allow_nway_hybrids,
        ),
        *_certified_candidates(
            pages,
            urls,
            right,
            lcs=lcs,
            include_alternatives=include_alternatives,
            allow_nway_hybrids=allow_nway_hybrids,
        ),
    ]


def _unified_certified_fallback(
    pages: list[list[Tok]],
    urls: list[str],
    *,
    certified: list[tuple[tuple[int, ...], Template]] | None = None,
) -> Template:
    """Last-resort unification after the maximal local merge could not certify."""
    members = tuple(range(len(pages)))
    certified = certified or _certified_candidates(
        pages,
        urls,
        members,
        lcs=_lcs,
        include_alternatives=False,
        allow_nway_hybrids=True,
    )
    by_members: dict[tuple[int, ...], Template] = {}
    for candidate_members, template in certified:
        by_members.setdefault(candidate_members, template)
    if len(by_members) == 1 and members in by_members:
        template = by_members[members]
        template.page_type = "type-0"
        return template

    groups = sorted(by_members.items(), key=lambda item: item[0])
    if len(groups) >= 2 and all(len(group_members) >= 2 for group_members, _template in groups):
        proposed: list[tuple[str, Template, list[int], tuple]] = []
        for group_members, arm in groups:
            shape = _component_core_shape(
                [_page_dom_shape(pages[index]) for index in group_members],
                list(range(len(group_members))),
            )
            name = _stable_form_name(shape)
            arm.page_type = name
            proposed.append((name, arm, list(group_members), shape))
        proposed.sort(key=lambda item: item[0])
        raw_pages = ["".join(token.raw for token in page) for page in pages]
        if (
            len({name for name, _arm, _members, _shape in proposed}) == len(proposed)
            and _arms_route_uniquely(proposed, raw_pages)
        ):
            template = Template(
                parts=[Hole(
                    field="page_form",
                    kind="oneof",
                    arms=[(name, arm) for name, arm, _members, _shape in proposed],
                )],
                page_type="type-0",
                sample_count=len(pages),
                confidence=min(arm.confidence for _name, arm, _members, _shape in proposed),
                url_patterns=tuple(_url_patterns(urls)),
                meta={
                    "structural_decisions": [{
                        "field": "page_form",
                        "decision": "oneof",
                        "reason": "certified_dom_fallback",
                        "variants": [
                            {
                                "form": name,
                                "samples": len(group_members),
                                "dom": _shape_summary(shape),
                            }
                            for name, _arm, group_members, shape in proposed
                        ],
                    }],
                },
            )
            if _candidate_is_self_consistent(template, pages):
                return template

    envelope = _rich_structural_envelope(pages, urls)
    if envelope is not None and _candidate_is_self_consistent(envelope, pages):
        return envelope
    raise RuntimeError("unified template induction failed self-consistency")


def _with_conservative_candidate(
    members: tuple[int, ...],
    primary: Template,
    pages: list[list[Tok]],
    urls: list[str],
    *,
    include_alternatives: bool = True,
    allow_nway_hybrids: bool = False,
) -> list[tuple[tuple[int, ...], Template]]:
    candidates = [primary]
    if not include_alternatives:
        return [(members, primary)]
    if (
        (primary.sample_count == 2 or allow_nway_hybrids)
        and len(list(primary.walk_holes())) >= _CONSERVATIVE_HOLE_THRESHOLD
    ):
        dense, conservative = _anchor_envelope_templates(pages, urls)
        if conservative is not None and _candidate_is_lossless(conservative, pages):
            candidates.append(conservative)
        for hybrid in _hybrid_structural_templates(pages, urls, dense=dense):
            if _candidate_is_lossless(hybrid, pages):
                candidates.append(hybrid)
    return [(members, template) for template in _unique_templates(candidates)]
