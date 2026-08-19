"""Slot merging and token-stream emission into template parts."""

from __future__ import annotations

import re
import statistics
from typing import Callable
from urllib.parse import urlparse

import aichiver.site_ai.template_tree.embedded as embedded
from aichiver.site_ai.template_tree.induce.certification import (
    _candidate_is_self_consistent,
)
from aichiver.site_ai.template_tree.induce.lcs import _Lcs, _lcs
from aichiver.site_ai.template_tree.induce.models import (
    _Iter,
    _Namer,
    _Node,
    _Slot,
    _StructuralChoice,
    _StructuralVar,
)
from aichiver.site_ai.template_tree.induce.repeat_candidates import (
    _LINK_RESOURCE_RELATIONS,
    _alignment_contexts,
    _candidate_patterns,
    _collapse,
    _html_space_tokens,
)
from aichiver.site_ai.template_tree.induce.structure import (
    _arms_route_uniquely,
    _compatible_shape_components,
    _component_core_shape,
    _dom_token_key,
    _run_token_pages,
    _sample_presence,
    _shape_evidence,
    _shape_similarity,
    _shape_summary,
    _stable_form_name,
    _url_patterns,
)
from aichiver.site_ai.template_tree.lex import Tok
from aichiver.site_ai.template_tree.model import Hole, Template

_MIN_SAMPLES = 5
_RESOURCE_PATH_COMPONENTS = frozenset(
    {"_next", "asset", "assets", "build", "chunk", "chunks", "dist", "static"}
)
_RESOURCE_FINGERPRINT_RE = re.compile(r"(?i)(?:^|[._/-])[0-9a-f]{8,}(?=[._/-]|$)")

def _iter_raw(item: _Iter) -> str:
    out: list[str] = []
    for index, unit in enumerate(item.units):
        if index and len(item.separators) == len(item.units) - 1:
            out.extend(token.raw for token in item.separators[index - 1])
        out.extend(token.raw for token in unit)
    return "".join(out)


def _slot(node: _Node, page_index: int) -> _Slot:
    x = node.item
    s = _Slot(
        item=x,
        align_key=node.key,
        present_on={page_index},
        page_items={page_index: x},
    )
    if isinstance(x, _Iter):
        s.units = list(x.units)
        s.separators = list(x.separators)
        s.counts = [len(x.units)]
        s.blocks = [_iter_raw(x)]
    else:
        s.raws = [x.raw]
        if x.kind in ("open", "void"):
            s.attrsets = [x.attrs]
    return s


def _absorb(s: _Slot, node: _Node, page_index: int) -> None:
    x = node.item
    s.present_on.add(page_index)
    s.page_items[page_index] = x
    if isinstance(x, _Iter):
        s.units.extend(x.units)
        s.separators.extend(x.separators)
        s.counts.append(len(x.units))
        s.blocks.append(_iter_raw(x))
    else:
        s.raws.append(x.raw)
        if x.kind in ("open", "void"):
            s.attrsets.append(x.attrs)


def _merge_page(
    slots: list[_Slot],
    page: list[_Node],
    page_index: int,
    *,
    lcs: _Lcs = _lcs,
) -> list[_Slot]:
    matches = dict(lcs([s.key for s in slots], [node.key for node in page]))
    out: list[_Slot] = []
    bi = 0
    for ai, s in enumerate(slots):
        if ai in matches:
            j = matches[ai]
            while bi < j:                       # page-only tokens before the match → new optional slots
                out.append(_slot(page[bi], page_index))
                bi += 1
            _absorb(s, page[bi], page_index)
            out.append(s)
            bi += 1
        else:
            out.append(s)                       # template-only token (missing this page)
    while bi < len(page):
        out.append(_slot(page[bi], page_index))
        bi += 1
    return out


def _build_template(
    pages: list[list[Tok]],
    urls: list[str],
    page_type: str,
    *,
    allow_iterators: bool = True,
    lcs: _Lcs = _lcs,
    namer: _Namer | None = None,
    decision_sink: list[dict[str, object]] | None = None,
    structural_choices: bool = True,
) -> Template:
    patterns = _candidate_patterns(pages) if allow_iterators else set()
    seqs = [_collapse(page, patterns) for page in pages]
    slots = [_slot(node, 0) for node in seqs[0]]
    for page_index, seq in enumerate(seqs[1:], 1):
        slots = _merge_page(slots, seq, page_index, lcs=lcs)
    total = len(pages)
    namer = namer or _Namer()
    decisions = decision_sink if decision_sink is not None else []
    parts = _to_parts(
        slots,
        total,
        namer,
        lcs=lcs,
        decision_sink=decisions,
        structural_choices=structural_choices,
    )
    tmpl = Template(
        parts=parts,
        page_type=page_type,
        sample_count=total,
        url_patterns=tuple(_url_patterns(urls)),
    )
    tmpl.confidence = _confidence(slots, total)
    if decision_sink is None and decisions:
        tmpl.meta["structural_decisions"] = decisions
    return tmpl


def _to_parts(
    slots: list[_Slot],
    total: int,
    namer: _Namer,
    *,
    lcs: _Lcs = _lcs,
    decision_sink: list[dict[str, object]] | None = None,
    structural_choices: bool = True,
) -> list:
    parts: list = []
    stack: list[Tok] = []
    lit: list[str] = []

    def flush() -> None:
        if lit:
            parts.append("".join(lit))
            lit.clear()

    def ctx() -> str:
        for t in reversed(stack):
            if t.classes:
                return t.classes[-1]
            if t.name:
                return t.name
        return "field"

    i = 0
    while i < len(slots):
        s = slots[i]
        if s.present < total and _ignorable_optional(s):
            i += 1
            continue
        if s.present < total and structural_choices:
            j = i
            while j < len(slots) and slots[j].present < total:
                j += 1
            promoted = _promote_structural_choice(
                slots[i:j],
                total,
                lcs=lcs,
                decision_sink=decision_sink,
            )
            if isinstance(promoted, _StructuralChoice):
                flush()
                field = namer.name(ctx() + "_form")
                parts.append(Hole(
                    field=field,
                    kind="oneof",
                    arms=promoted.arms,
                    presence=1.0,
                ))
                if decision_sink is not None:
                    decision_sink.append({
                        "field": field,
                        "decision": "oneof",
                        "reason": "repeated_incompatible_dom",
                        "variants": promoted.evidence,
                    })
                i = j
                continue
            if isinstance(promoted, _StructuralVar):
                flush()
                field = namer.name(ctx() + "_structure")
                parts.append(Hole(
                    field=field,
                    kind="var",
                    content_kind="rich_html",
                    samples=promoted.samples,
                    presence=_sample_presence(promoted.samples),
                ))
                if decision_sink is not None:
                    decision_sink.append({
                        "field": field,
                        "decision": "review",
                        "fallback": "var",
                        "reason": promoted.reason,
                        "variants": promoted.evidence,
                        "prompt": "DOM differs; keep var unless these are stable repeated forms.",
                    })
                i = j
                continue
        # group a maximal run of present-in-some, non-iter slots into one OPTIONAL block
        if s.present < total and not isinstance(s.item, _Iter):
            j = i
            while (
                j < len(slots)
                and slots[j].present_on == s.present_on
                and not isinstance(slots[j].item, _Iter)
            ):
                j += 1
            run = [slot for slot in slots[i:j] if not _ignorable_optional(slot)]
            if not run:
                i = j
                continue
            flush()
            body = Template(parts=_to_parts(
                run,
                len(s.present_on),
                namer,
                lcs=lcs,
                decision_sink=decision_sink,
                structural_choices=False,
            ))
            if not body.parts:
                i = j
                continue
            parts.append(Hole(
                field=namer.name(ctx() + "_opt"), kind="opt",
                body=body,
                presence=len(s.present_on) / total,
            ))
            i = j
            continue
        if isinstance(s.item, _Iter):
            flush()
            counts = s.counts + [0] * (total - len(s.counts))
            field_name = namer.name(ctx() + "_items")
            iterator = Hole(
                field=field_name, kind="iter",
                item=_build_template(list(s.units), [], "item", lcs=lcs),
                separator=(
                    _build_template(
                        list(s.separators),
                        [],
                        "separator",
                        lcs=lcs,
                        structural_choices=False,
                    )
                    if s.item.pattern.separator_sig is not None and s.separators
                    else None
                ),
                count=(min(counts), int(statistics.median(counts)), max(counts)),
                min_count=min(counts),
                presence=s.present / total,
                samples=tuple(s.blocks),
            )
            parts.append(iterator)
            i += 1
            continue
        tok = s.item
        if tok.kind == "open":
            stack.append(tok)
            _emit_tag(tok, s.raws, s.attrsets, lit, parts, namer, flush)
        elif tok.kind == "void":
            _emit_tag(tok, s.raws, s.attrsets, lit, parts, namer, flush)
        elif tok.kind == "close":
            if stack and stack[-1].name == tok.name:
                stack.pop()
            lit.append(tok.raw)
        elif tok.kind in ("text", "rawtext", "comment", "doctype"):
            if len({r.strip() for r in s.raws}) <= 1:
                lit.append(tok.raw)              # cross-page constant → verbatim literal
            else:                                # varying text / script body / comment / doctype → a hole
                flush()
                eh = embedded.match(stack[-1]) if stack and stack[-1].name == "script" else None
                align = _embedded_align(eh, s.raws) if eh else None
                is_embedded = eh is not None and align is not None
                samples = tuple(r.strip() for r in s.raws)
                if all(not sample for sample in samples):
                    i += 1
                    continue
                _append_varying_hole(
                    parts,
                    Hole(
                        field=namer.name(ctx()),
                        kind="var",
                        content_kind="rich_html" if eh else "atomic",
                        embedded=eh.name if is_embedded else None,
                        embedded_align=align if is_embedded else None,
                        samples=samples,
                        presence=_sample_presence(samples),
                    ),
                )
        i += 1
    flush()
    return parts


def _promote_structural_choice(
    slots: list[_Slot],
    total: int,
    *,
    lcs: _Lcs,
    decision_sink: list[dict[str, object]] | None,
) -> _StructuralChoice | _StructuralVar | None:
    """Classify one replacement gap using DOM evidence only.

    Scalar/text/attribute changes never arrive here as distinct shapes: aligned
    tokens stay on the common backbone and become normal ``var`` holes.  A
    ``oneof`` requires at least two incompatible non-empty DOM components, each
    supported by two pages.  Optional/subsequence shapes stay on the ordinary
    optional path.  Ambiguous incompatible singletons are one rich value plus a
    compact review hint; they are never promoted into one-page forms.
    """
    token_pages, raw_pages = _run_token_pages(slots, total)
    if total < 4 or any(not raw.strip() for raw in raw_pages):
        return None
    shapes = [
        tuple(key for token in page if (key := _dom_token_key(token)) is not None)
        for page in token_pages
    ]
    if any(not shape for shape in shapes) or len(set(shapes)) < 2:
        return None

    components = _compatible_shape_components(shapes)
    if len(components) < 2:
        return None
    stable = [component for component in components if len(component) >= 2]
    evidence = [_shape_evidence(shapes, component) for component in components]
    if len(stable) < 2:
        return _StructuralVar(
            samples=tuple(raw_pages),
            reason="insufficient_repeated_dom_evidence",
            evidence=evidence,
        )

    assigned = [list(component) for component in stable]
    rare = [component for component in components if len(component) < 2]
    stable_shapes = [_component_core_shape(shapes, component) for component in stable]
    for component in rare:
        for page_index in component:
            target = max(
                range(len(stable)),
                key=lambda index: (
                    _shape_similarity(shapes[page_index], stable_shapes[index]),
                    -index,
                ),
            )
            assigned[target].append(page_index)

    proposed: list[tuple[str, Template, list[int], tuple]] = []
    nested_decisions: list[dict[str, object]] = []
    for members, core_shape in zip(assigned, stable_shapes, strict=True):
        members.sort()
        form_name = _stable_form_name(core_shape)
        arm_decisions: list[dict[str, object]] = []
        arm = _build_template(
            [token_pages[index] for index in members],
            [],
            form_name,
            lcs=lcs,
            decision_sink=arm_decisions,
        )
        if not _candidate_is_self_consistent(arm, [token_pages[index] for index in members]):
            return _StructuralVar(
                samples=tuple(raw_pages),
                reason="arm_self_consistency_failed",
                evidence=evidence,
            )
        nested_decisions.extend(
            {**decision, "within_form": form_name} for decision in arm_decisions
        )
        proposed.append((form_name, arm, members, core_shape))

    proposed.sort(key=lambda item: item[0])
    if len({name for name, _arm, _members, _shape in proposed}) != len(proposed):
        return _StructuralVar(
            samples=tuple(raw_pages),
            reason="form_identity_collision",
            evidence=evidence,
        )
    if not _arms_route_uniquely(proposed, raw_pages):
        return _StructuralVar(
            samples=tuple(raw_pages),
            reason="arm_routing_ambiguous",
            evidence=evidence,
        )
    if decision_sink is not None:
        decision_sink.extend(nested_decisions)
    arm_evidence = [
        {
            "form": name,
            "samples": len(members),
            "dom": _shape_summary(core_shape),
        }
        for name, _arm, members, core_shape in proposed
    ]
    return _StructuralChoice(
        arms=[(name, arm) for name, arm, _members, _shape in proposed],
        evidence=arm_evidence,
    )


def _ignorable_optional(slot: _Slot) -> bool:
    return (
        isinstance(slot.item, Tok)
        and slot.item.kind == "text"
        and all(not raw.strip() for raw in slot.raws)
    )


def _append_varying_hole(parts: list, hole: Hole) -> None:
    if not parts or hole.embedded or hole.content_kind != "atomic":
        parts.append(hole)
        return
    prev = parts[-1]
    if not (
        isinstance(prev, Hole)
        and prev.kind == "var"
        and prev.content_kind == "atomic"
        and prev.embedded is None
        and prev.derive is None
        and not prev.volatile
        and not prev.opaque
        and not prev.default
        and len(prev.samples) == len(hole.samples)
    ):
        parts.append(hole)
        return
    prev.samples = tuple(a + b for a, b in zip(prev.samples, hole.samples, strict=True))
    prev.presence = _sample_presence(prev.samples)


def _embedded_align(handler, raws: list[str]) -> dict | None:
    """Split a varying JSON carrier across samples into constant paths (assert) vs data paths (§4.3)."""
    objs = [handler.parse(raw) for raw in raws]
    if not objs or any(obj is None for obj in objs):
        return None
    return embedded.align(objs)


def _emit_tag(
    tok: Tok,
    raws: list[str],
    attrsets: list[tuple],
    lit: list[str],
    parts: list,
    namer: _Namer,
    flush,
) -> None:
    """Re-serialise a tag faithfully across pages. Identical-on-every-page → verbatim; a
    value that varies (with a stable name, order and quote) → an attr hole; if attribute
    names/order *or* quote chars differ across pages the whole attribute region becomes one
    hole (keeps ``<tag`` / ``>`` as stable anchors). Nothing is dropped or judged (U11):
    marking a varying value volatile is the LLM's call, made from profile_codec_holes
    evidence (§5.5)."""
    dynamic_resource = _fingerprinted_resource_attribute(tok)
    if len(set(raws)) == 1 and dynamic_resource is not None:
        name, value, quote = dynamic_resource
        split = _split_attribute_value(tok.raw, name=name, value=value, quote=quote)
        if split is not None:
            before, after = split
            lit.append(before)
            flush()
            base = tok.classes[-1] if tok.classes else tok.name
            parts.append(
                Hole(
                    field=namer.name(f"{base}_{name}_asset"),
                    kind="var",
                    samples=(value,) * max(1, len(raws)),
                    volatile=True,
                )
            )
            lit.append(after)
            flush()
            return
    if len(attrsets) <= 1 or len(set(raws)) == 1:
        lit.append(tok.raw)
        return
    disp = _attr_disposition(attrsets)
    order = _compatible_attr_order(attrsets)
    structured = order is not None and not _mixed_quotes(attrsets)
    tails = {_tag_tail(raw) for raw in raws}
    if len(tails) > 1:
        structured = False
    if structured and all(disposition == "fixed" for disposition in disp.values()):
        structured = False
    base = tok.classes[-1] if tok.classes else tok.name
    end = "/>" if all("/" in tail for tail in tails) else ">"
    if not structured:                               # incompatible attr order/quotes → one coarse attrs hole
        lit.append(_tag_prefix(tok.raw, tok.name))
        flush()
        samples = tuple(_attrs_text(attrs) for attrs in attrsets)
        parts.append(Hole(
            field=namer.name(f"{base}_attrs"),
            kind="var",
            samples=samples,
            presence=_sample_presence(samples),
        ))
        lit.append(end)
        flush()
        return
    lit.append(_tag_prefix(tok.raw, tok.name))
    dynamic = False
    source_names = _source_attr_names(tok)
    for name in order:                               # compatible → per-attr structured emit
        entries = [(value, quote) for attrs in attrsets for attr, value, quote in attrs if attr == name]
        value, quote = entries[0]
        source_name = source_names.get(name, name)
        disposition = disp[name]
        if disposition == "fixed":
            lit.append(_attr_text(source_name, value, quote))
            continue
        if disposition.startswith("optional"):
            dynamic = True
            flush()
            body_parts: list = []
            if disposition == "optional_fixed":
                body_parts.append(_attr_text(source_name, value, quote))
            else:
                body_parts.append(f" {source_name}={quote}")
                body_parts.append(Hole(
                    field=namer.name(f"{base}_{name}"),
                    samples=tuple(item for item, _quote in entries),
                    presence=_sample_presence(tuple(item for item, _quote in entries)),
                ))
                body_parts.append(quote)
            parts.append(Hole(
                field=namer.name(f"{base}_{name}_opt"),
                kind="opt",
                body=Template(parts=body_parts),
                presence=len(entries) / len(attrsets),
            ))
            continue
        lit.append(f" {source_name}={quote}")        # quote is consistent across pages (else coarse)
        dynamic = True
        flush()
        samples = tuple(item for item, _quote in entries)
        parts.append(Hole(
            field=namer.name(f"{base}_{name}"),
            kind="var",
            samples=samples,
            presence=_sample_presence(samples),
        ))
        lit.append(quote)
    lit.append(end)
    if dynamic:
        flush()


def _fingerprinted_resource_attribute(tok: Tok) -> tuple[str, str, str] | None:
    candidate_name = ""
    if tok.name == "script":
        candidate_name = "src"
    elif tok.name == "link":
        rel_tokens = _html_space_tokens(tok.attr_map.get("rel", ""))
        if rel_tokens & _LINK_RESOURCE_RELATIONS:
            candidate_name = "href"
    if not candidate_name:
        return None
    entry = next((entry for entry in tok.attrs if entry[0] == candidate_name), None)
    if entry is None or not entry[1]:
        return None
    _name, value, quote = entry
    path = urlparse(value).path
    components = {part.casefold() for part in path.split("/") if part}
    if not components.intersection(_RESOURCE_PATH_COMPONENTS):
        return None
    if _RESOURCE_FINGERPRINT_RE.search(path) is None:
        return None
    return candidate_name, value, quote


def _split_attribute_value(
    raw: str,
    *,
    name: str,
    value: str,
    quote: str,
) -> tuple[str, str] | None:
    name_pattern = re.escape(name)
    value_pattern = re.escape(value)
    if quote:
        pattern = re.compile(
            rf"(?i)(?:^|\s){name_pattern}\s*=\s*{re.escape(quote)}({value_pattern}){re.escape(quote)}"
        )
    else:
        pattern = re.compile(rf"(?i)(?:^|\s){name_pattern}\s*=\s*({value_pattern})(?=\s|/?>)")
    match = pattern.search(raw)
    if match is None:
        return None
    return raw[: match.start(1)], raw[match.end(1) :]


def _attr_text(name: str, value: str, quote: str) -> str:
    """One attribute, byte-faithful: ``name`` / ``name=value`` / ``name="value"`` per source quoting."""
    return f" {name}={quote}{value}{quote}" if (value or quote) else f" {name}"


def _tag_tail(raw: str) -> str:
    matched = re.search(r"\s*/?\s*>\Z", raw)
    return matched.group(0) if matched is not None else ">"


def _tag_prefix(raw: str, fallback: str) -> str:
    matched = re.match(r"<[^\s/>]+", raw)
    return matched.group(0) if matched is not None else f"<{fallback}"


def _source_attr_names(tok: Tok) -> dict[str, str]:
    prefix = _tag_prefix(tok.raw, tok.name)
    names = re.findall(
        r'''([^\s/=>]+)(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?''',
        tok.raw[len(prefix):],
    )
    return {
        normalized: source
        for (normalized, _value, _quote), source in zip(tok.attrs, names)
    }


def _attr_value(attrs: tuple, name: str) -> str:
    return next((v for n, v, _ in attrs if n == name), "")


def _attrs_text(attrs: tuple) -> str:
    return "".join(_attr_text(n, v, q) for n, v, q in attrs)


def _mixed_quotes(attrsets: list[tuple]) -> bool:
    """True if some attribute uses different quote chars across pages (no stable anchor)."""
    names = {n for a in attrsets for n, _, _ in a}
    return any(len({q for a in attrsets for n, _, q in a if n == k}) > 1 for k in names)


def _compatible_attr_order(attrsets: list[tuple]) -> tuple[str, ...] | None:
    shapes = [tuple(name for name, _value, _quote in attrs) for attrs in attrsets]
    order = min(shapes, key=lambda shape: (-len(shape), shape), default=())
    if all(tuple(name for name in order if name in shape) == shape for shape in shapes):
        return order
    return None


def _attr_disposition(attrsets: list[tuple]) -> dict[str, str]:
    """Classify each attribute as fixed, varying, or optional across pages."""
    if len(attrsets) <= 1:
        return {}
    disp: dict[str, str] = {}
    for k in {n for a in attrsets for n, _, _ in a}:
        present = [a for a in attrsets if any(n == k for n, _, _ in a)]
        vals = [_attr_value(a, k) for a in present]
        if len(present) == len(attrsets):
            disp[k] = "fixed" if len(set(vals)) <= 1 else "hole"
        else:
            disp[k] = "optional_fixed" if len(set(vals)) <= 1 else "optional_hole"
    return disp


def _confidence(slots: list[_Slot], total: int) -> float:
    if not slots:
        return 0.0
    mean_presence = statistics.mean(s.present / total for s in slots)
    return round(mean_presence * min(1.0, total / _MIN_SAMPLES), 3)
