"""Public orchestration for deterministic template induction."""

from __future__ import annotations

import copy
import gc
from contextlib import contextmanager
from threading import RLock
from typing import Iterable

from site_package_sdk.template_tree.induce.anchors import _anchor_envelope_templates
from site_package_sdk.template_tree.induce.build import _build_template
from site_package_sdk.template_tree.induce.certification import (
    _candidate_is_lossless,
    _candidate_is_self_consistent,
    _hybrid_candidate_key,
    _unique_templates,
)
from site_package_sdk.template_tree.induce.hybrid_refinement import _hybrid_structural_templates
from site_package_sdk.template_tree.induce.lcs import (
    _Lcs,
    _LcsBudgetExceeded,
    _indexed_lcs,
    _lcs,
)
from site_package_sdk.template_tree.induce.models import _Namer
from site_package_sdk.template_tree.induce.shared_markup import _maximal_shared_markup_refinement
from site_package_sdk.template_tree.induce.structure import (
    _bisect_members,
    _certified_forms,
    _component_core_shape,
    _page_dom_shape,
    _page_order_key,
    _read_samples,
    _rich_structural_envelope,
    _stable_form_name,
    _url_patterns,
)
from site_package_sdk.template_tree.lex import Tok, tokenize
from site_package_sdk.template_tree.model import Hole, Template, append_part
from site_package_sdk.template_tree.plan import _tag_fragment_state
from site_package_sdk.template_tree.relations import collapse_exact_equal_fields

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
        )
        template = _unified_certified_fallback(
            ordered_pages,
            ordered_urls,
            certified=certified,
        )
        template = _maximal_shared_markup_refinement(template, ordered_pages)
        template = _relax_standard_optional_directives(template, ordered_pages)
        collapse_exact_equal_fields(
            template,
            ("".join(token.raw for token in page) for page in ordered_pages),
        )
        return [template]


def _relax_standard_optional_directives(template: Template, pages: list[list[Tok]]) -> Template:
    """Let whole robots directives appear or disappear behind a consistency gate."""
    relaxed = copy.deepcopy(template)
    namer = _Namer()
    namer.reserve(hole.field for hole in relaxed.walk_holes())
    wrapped = False

    def emit_tag(parts: list, tag_parts: list) -> None:
        nonlocal wrapped
        tokens = tokenize("".join(part for part in tag_parts if isinstance(part, str)))
        if (
            tokens
            and tokens[0].kind == "void"
            and tokens[0].name == "meta"
            and tokens[0].attr_map.get("name", "").casefold() == "robots"
        ):
            parts.append(Hole(
                field=namer.name("robots_meta_opt"),
                kind="opt",
                body=Template(parts=tag_parts, page_type="region"),
            ))
            wrapped = True
        else:
            for part in tag_parts:
                append_part(parts, part)

    def visit(current: Template) -> None:
        parts: list = []
        pending: list = []
        state = (False, "")
        for part in current.parts:
            if isinstance(part, Hole):
                if pending:
                    pending.append(part)
                else:
                    for child in part.subtemplates():
                        visit(child)
                    parts.append(part)
                continue
            if pending:
                for offset, char in enumerate(part):
                    state = _tag_fragment_state(char, state)
                    if not state[0]:
                        append_part(pending, part[:offset + 1])
                        emit_tag(parts, pending)
                        pending = []
                        part = part[offset + 1:]
                        break
                else:
                    append_part(pending, part)
                    continue
            for token in tokenize(part):
                if token.kind in {"open", "void"}:
                    state = _tag_fragment_state(token.raw, (False, ""))
                    if state[0]:
                        pending = [token.raw]
                    else:
                        emit_tag(parts, [token.raw])
                else:
                    append_part(parts, token.raw)
        for part in pending:
            append_part(parts, part)
        current.parts = parts

    visit(relaxed)
    if wrapped and not _candidate_is_self_consistent(relaxed, pages):
        return template
    return relaxed


def _certified_candidates(
    pages: list[list[Tok]],
    urls: list[str],
    members: tuple[int, ...],
    *,
    lcs: _Lcs = _lcs,
) -> list[tuple[tuple[int, ...], Template]]:
    member_pages = [pages[index] for index in members]
    member_urls = [urls[index] for index in members]
    try:
        for allow_iterators in (True, False):
            template = _build_template(
                member_pages,
                member_urls,
                "pending",
                allow_iterators=allow_iterators,
                lcs=lcs,
            )
            if _candidate_is_self_consistent(template, member_pages):
                return [(members, template)]
    except _LcsBudgetExceeded:
        if lcs is _lcs:
            raise
        return _certified_candidates(pages, urls, members, lcs=_lcs)
    dense, conservative = _anchor_envelope_templates(member_pages, member_urls)
    hybrids = _hybrid_structural_templates(member_pages, member_urls, dense=dense)
    proposed = (dense, conservative, *hybrids) if len(member_pages) == 2 else (*hybrids, dense, conservative)
    candidates = _unique_templates([template for template in proposed if template is not None])
    candidates.sort(key=_hybrid_candidate_key, reverse=True)
    envelope = next((candidate for candidate in candidates if _candidate_is_lossless(candidate, member_pages)), None)
    if envelope is not None:
        return [(members, envelope)]
    if len(members) == 1:
        raise RuntimeError("template induction failed self-consistency for a single sample")
    left, right = _bisect_members(pages, members)
    return [
        *_certified_candidates(pages, urls, left, lcs=lcs),
        *_certified_candidates(pages, urls, right, lcs=lcs),
    ]


def _unified_certified_fallback(
    pages: list[list[Tok]],
    urls: list[str],
    *,
    certified: list[tuple[tuple[int, ...], Template]],
) -> Template:
    """Last-resort unification after the maximal local merge could not certify."""
    members = tuple(range(len(pages)))
    by_members = dict(certified)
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
        raw_pages = ["".join(token.raw for token in page) for page in pages]
        choice = _certified_forms(proposed, raw_pages)
        if not isinstance(choice, str):
            template = Template(
                parts=[Hole(
                    field="page_form",
                    kind="oneof",
                    arms=choice.arms,
                )],
                page_type="type-0",
                sample_count=len(pages),
                confidence=min(arm.confidence for _name, arm in choice.arms),
                url_patterns=tuple(_url_patterns(urls)),
                meta={
                    "structural_decisions": [{
                        "field": "page_form",
                        "decision": "oneof",
                        "reason": "certified_dom_fallback",
                        "variants": choice.evidence,
                    }],
                },
            )
            if _candidate_is_self_consistent(template, pages):
                return template

    envelope = _rich_structural_envelope(pages, urls)
    if envelope is not None and _candidate_is_self_consistent(envelope, pages):
        return envelope
    raise RuntimeError("unified template induction failed self-consistency")
