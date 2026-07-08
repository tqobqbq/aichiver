"""Assert + extract over the canonical page (§4 / §5.2, R7/R8).

The FIXED literals are anchors matched on the canonical (whitespace-folded) form;
whatever sits between consecutive anchors is a hole's value, sliced from the
*original* bytes via the offset map (§4.2). The hot path first builds the
canonical run/depth side table, then assertion and extraction share one anchor
scan over that indexed page: a missing anchor is recorded as drift and resynced
past; K consecutive misses mean the page is not this template (route_mismatch,
§3.1). Iterators re-split their block by the item's own lead anchor; optionals
are present iff their lead anchor is found. No DOM object tree, no second
validation walk.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from webarchiver.site_ai.template_tree import embedded
from webarchiver.site_ai.template_tree.canon import Canon, canon_literal, canonicalize
from webarchiver.site_ai.template_tree.derive import enforce, matches, resolve
from webarchiver.site_ai.template_tree.lex import tokenize
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.plan import Plan
from webarchiver.site_ai.template_tree.render import RenderedSpan, render
from webarchiver.site_ai.template_tree.residual import (
    Residual,
    ResidualMask,
    residual_quality,
    text_byte_len,
    validate_residual_masks,
)

_K_MISS = 4          # K consecutive anchor misses ⇒ route_mismatch + abort (perf fuse, §3.1)


@dataclass(slots=True)
class DriftItem:
    field: str
    kind: str            # anchor | slot | iterator | route
    reason: str
    observed: object = None
    expected: object = None

    def to_json(self) -> dict:
        return {"field": self.field, "kind": self.kind, "reason": self.reason,
                "observed": self.observed, "expected": self.expected}


@dataclass(slots=True)
class AssertResult:
    status: str          # ok | drift | extract_incomplete | route_mismatch | unrouted
    drift: list[DriftItem] = field(default_factory=list)
    extracted: dict = field(default_factory=dict)
    residual: Residual = field(default_factory=list)
    masks: list[ResidualMask] = field(default_factory=list)
    residual_breakdown: dict[str, int] = field(default_factory=dict)
    quality: dict[str, object] = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "status": self.status,
            "drift": [d.to_json() for d in self.drift],
            "extracted": self.extracted,
            "residual": self.residual,
            "masks": [mask.to_json() for mask in self.masks],
            "residual_breakdown": self.residual_breakdown,
            "quality": self.quality,
        }


@dataclass(slots=True)
class _ResidualState:
    canon: Canon
    ops: Residual = field(default_factory=list)
    replaced_byte_lengths: list[int] = field(default_factory=list)
    spans: list[RenderedSpan] = field(default_factory=list)
    masks: list[ResidualMask] = field(default_factory=list)
    emit: bool = True

    def fork(self, *, emit: bool | None = None) -> "_ResidualState":
        return _ResidualState(self.canon, emit=self.emit if emit is None else emit)

    def merge(self, other: "_ResidualState") -> None:
        if not self.emit:
            return
        self.ops.extend(other.ops)
        self.replaced_byte_lengths.extend(other.replaced_byte_lengths)
        self.spans.extend(other.spans)
        self.masks.extend(other.masks)

    def op(self, start: int, end: int, original: str, *, rendered: str | None = None) -> None:
        if not self.emit:
            return
        if start == end and original == "":
            return
        if start != end and rendered is not None and original == rendered:
            return
        self.ops.append((start, end, original))
        self.replaced_byte_lengths.append(text_byte_len(rendered) if rendered is not None else max(0, end - start))

    def span(self, field: str, kind: str, start: int, end: int) -> None:
        if self.emit:
            self.spans.append(RenderedSpan(field, kind, start, end))

    def mask(self, field: str, kind: str, rendered_start: int, rendered_end: int, page_start: int, page_end: int) -> None:
        if self.emit:
            self.masks.append(ResidualMask(field, kind, rendered_start, rendered_end, page_start, page_end))


def assert_extract(template: Template | Plan, html: str) -> AssertResult:
    """Build the page index, then match anchors, extract values, and report drift in one scan."""
    plan = template if isinstance(template, Plan) else None
    template = _template(template)
    canon = canonicalize(html)
    gate = _route_gate(template, plan, canon)
    if gate is not None:
        return _empty_result("route_mismatch", [gate], {})
    drift: list[DriftItem] = []
    state = _ResidualState(canon)
    record, _, routed, rendered_len = _extract(template.parts, state, 0, len(canon), drift, template.meta, plan=plan, rpos=0)
    if routed:
        _check_relations(template.meta, record, drift, plan=plan)
    return _result(state, rendered_len, "route_mismatch" if not routed else _status(drift), drift, record)


def extract(template: Template | Plan, html: str) -> dict:
    """Backward reading of the one artifact — just the record."""
    plan = template if isinstance(template, Plan) else None
    template = _template(template)
    canon = canonicalize(html)
    state = _ResidualState(canon, emit=False)
    record, _, _, _ = _extract(template.parts, state, 0, len(canon), [], template.meta, plan=plan, rpos=0)
    return record


def _template(value: Template | Plan) -> Template:
    return value.template if isinstance(value, Plan) else value


def _route_gate(template: Template, plan: Plan | None, canon: Canon) -> DriftItem | None:
    """Root route check (§3.1/§4.3-⑤): the first top-level anchor must be on the page.

    A template opening with a oneof generalizes the check to *any arm lead present*;
    all leads absent means the page shape is entirely unknown — a routing signal,
    not template drift."""
    for p in template.parts:
        if isinstance(p, str):
            lit = _literal_anchor(p, plan)
            if not lit:
                continue
            if _find_anchor(p, plan, canon, 0, len(canon)) == -1:
                return DriftItem(template.page_type, "route", "root_anchor_absent", expected=lit[:48])
            return None
        if p.kind == "oneof":
            leads = [_first_anchor(arm.parts, plan) or "" for _name, arm in p.arms or ()]
            if any(lead and _find_anchor_text(lead, canon, 0, len(canon)) != -1 for lead in leads):
                return None
            return DriftItem(p.field, "route", "no_form_anchor", expected=[lead[:48] for lead in leads])
    return None


def _empty_result(status: str, drift: list[DriftItem], record: dict) -> AssertResult:
    return AssertResult(status, drift, record, [], [], _empty_residual_breakdown(), _empty_residual_quality())


def _result(state: _ResidualState, rendered_len: int, status: str, drift: list[DriftItem], record: dict) -> AssertResult:
    if status == "route_mismatch" and not record:
        return _empty_result(status, drift, record)
    validate_residual_masks(
        state.ops,
        state.masks,
        rendered_len=rendered_len,
        page_len=len(state.canon.html),
    )
    breakdown, quality = residual_quality(
        state.ops,
        page_bytes=text_byte_len(state.canon.html),
        replaced_byte_lengths=state.replaced_byte_lengths,
        spans=state.spans,
    )
    ops = state.ops
    return AssertResult(status, drift, record, ops, list(state.masks), breakdown, quality)


def _empty_residual_breakdown() -> dict[str, int]:
    return {
        "declared_count": 0,
        "declared_bytes": 0,
        "declared_replaced_bytes": 0,
        "unexplained_count": 0,
        "unexplained_bytes": 0,
        "unexplained_replaced_bytes": 0,
        "replaced_bytes": 0,
    }


def _empty_residual_quality() -> dict[str, object]:
    return {
        "residual_bytes": 0,
        "residual_spans": 0,
        "residual_ratio": 0.0,
        "has_unexplained_residual": False,
    }


def _status(drift: list[DriftItem]) -> str:
    kinds = {d.kind for d in drift}
    if kinds & {"anchor", "iterator", "json", "equal", "route", "volatile", "derive", "oneof"}:
        return "drift"                       # structure / invariant-JSON / cross-field relation changed
    if "slot" in kinds:
        return "extract_incomplete"          # structure ok, a required value is missing
    return "ok"


def _check_relations(meta: dict, record: dict, drift: list[DriftItem], *, plan: Plan | None = None) -> None:
    """Cross-field relation asserts (§3.3b): the LLM declares two extracted values must be equal."""
    if plan is not None:
        for relation in plan.record_asserts:
            missing = [field for field in relation.fields if field not in record]
            if missing:
                drift.append(DriftItem(relation.label, "equal", "assert_field_missing", missing))
                continue
            vals = [str(record[field]) for field in relation.fields]
            if not all(matches(vals[0], value, mode=relation.tol) for value in vals[1:]):
                drift.append(DriftItem(relation.label, "equal", "values_differ", vals))
        return
    for spec in meta.get("record_asserts", []) or []:
        if spec.get("assert") != "equal":
            continue
        fields = spec.get("fields", [])
        missing = [f for f in fields if f not in record]
        if missing:                          # a declared field never extracted is a failure, not a vacuous pass
            drift.append(DriftItem("=".join(fields), "equal", "assert_field_missing", missing))
            continue
        vals = [str(record[f]) for f in fields]
        tol = spec.get("tol", "exact")
        if len(vals) >= 2 and not all(matches(vals[0], v, mode=tol) for v in vals[1:]):
            drift.append(DriftItem("=".join(fields), "equal", "values_differ", vals))


def _fold_embedded(p, obj, record: dict, drift: list[DriftItem], name: str, meta: dict, *, store: bool = True, align: dict | None = None, plan: Plan | None = None) -> None:
    """Assert the carrier's constant JSON paths and project only its variable paths (§4.3).
    Double-encoded leaves (align's ``decode`` set) are decoded one more level (§2)."""
    align = align if align is not None else p.embedded_align
    decode = frozenset(align.get("decode", ())) if align else frozenset()
    leaves = dict(embedded.flatten(obj, decode))
    _fold_embedded_leaves(p, leaves, record, drift, name, meta, store=store, align=align, plan=plan)


def _fold_embedded_leaves(p, leaves: dict[str, object], record: dict, drift: list[DriftItem], name: str, meta: dict, *, store: bool = True, align: dict | None = None, plan: Plan | None = None) -> None:
    align = align if align is not None else p.embedded_align
    if not align:
        drift.append(DriftItem(name, "json", "json_alignment_missing"))
        return
    for path, expected in align.get("constant", {}).items():
        if path not in leaves or leaves[path] != expected:     # invariant JSON changed or disappeared → drift, not silent
            drift.append(DriftItem(f"{name}.{path}", "json", "json_path_changed", leaves.get(path, "<missing>"), expected))
    volatile_paths = align.get("volatile_paths") if isinstance(align.get("volatile_paths"), dict) else {}
    for path, volatile_name in volatile_paths.items():
        if path not in leaves:
            drift.append(DriftItem(f"{name}.{path}", "volatile", "volatile_absent", observed="<missing>"))
            continue
        _assert_volatile(str(volatile_name), str(leaves[path]), meta, drift, f"{name}.{path}", plan)
    for path in align.get("data_paths", ()):
        if store and path in leaves:         # projection: only the variable paths enter the record
            _store_json_path(p, path, leaves[path], record, align, drift, name)


def _store_json_path(p, path: str, value: object, record: dict, align: dict, drift: list[DriftItem], name: str) -> None:
    path_fields = align.get("path_fields") if isinstance(align.get("path_fields"), dict) else {}
    if path in path_fields:
        record[str(path_fields[path])] = value
        return
    string_parts = align.get("string_parts") if isinstance(align.get("string_parts"), dict) else {}
    spec = string_parts.get(path)
    if isinstance(spec, dict):
        extracted = _split_json_string_value(str(value), spec)
        if extracted is None:
            drift.append(DriftItem(f"{name}.{path}", "json", "json_string_boundary_mismatch", value, spec))
            return
        for field_name, item in extracted.items():
            record[field_name] = item
        return
    record[f"{p.field}.{path}"] = value


def _split_json_string_value(value: str, spec: dict) -> dict[str, str] | None:
    chunks = spec.get("chunks")
    if not isinstance(chunks, list):
        return None
    out: dict[str, str] = {}
    pos = 0
    for index, chunk in enumerate(chunks):
        if not isinstance(chunk, dict):
            return None
        if "lit" in chunk:
            lit = str(chunk.get("lit") or "")
            if lit and not value.startswith(lit, pos):
                return None
            pos += len(lit)
            continue
        field = str(chunk.get("field") or "")
        next_lit = _next_literal_chunk(chunks, index + 1)
        if next_lit:
            end = value.find(next_lit, pos)
            if end == -1:
                return None
        else:
            end = len(value)
        out[field] = value[pos:end]
        pos = end
    return out if pos == len(value) else None


def _next_literal_chunk(chunks: list, start: int) -> str:
    for chunk in chunks[start:]:
        if isinstance(chunk, dict) and "lit" in chunk:
            lit = str(chunk.get("lit") or "")
            if lit:
                return lit
    return ""


def _extract(
    parts: list,
    state: _ResidualState,
    pos: int,
    end: int,
    drift: list[DriftItem],
    meta: dict,
    path: str = "",
    mode=None,
    *,
    plan: Plan | None,
    rpos: int,
):
    """Returns (record, end_pos, routed); ``routed`` flips False once K anchors miss in a row.

    ``mode`` (set by an enclosing scope, §3.4): None = normal; "no_store" =
    assert normally but do not write values into the record (extract=false tier)."""
    canon = state.canon
    record: dict = {}
    miss = 0
    for i, p in enumerate(parts):
        if isinstance(p, str):
            rstart = rpos
            rend = rpos + len(p)
            lit = _literal_anchor(p, plan)
            if not lit:                      # whitespace-only literal asserts nothing (§4.1)
                rpos = rend
                continue
            idx = _find_anchor(p, plan, canon, pos, end)
            if idx == -1:
                drift.append(DriftItem(path or "*", "anchor", "anchor_missing", expected=lit[:48]))
                miss += 1
                rpos = rend
                if miss >= _K_MISS:
                    return record, end, False, rpos
                continue                     # first miss already recorded; resync on a later anchor
            if idx > pos:
                state.op(rstart, rstart, canon.raw(pos, idx))
            raw_literal = canon.raw(idx, idx + len(lit))
            state.op(rstart, rend, raw_literal, rendered=p)
            miss = 0
            pos = idx + len(lit)
            rpos = rend
            continue
        if p.opaque:                         # §3.4/R5: skip the whole subtree to its *matching* close
            stop = canon.depth.close_start_after(pos) or _next_anchor(parts, i + 1, canon, pos, end, plan)
            state.span(p.field, "opaque", rpos, rpos)
            state.mask(p.field, "opaque", rpos, rpos, canon.raw_offset(pos), canon.raw_offset(stop))
            pos = stop
            continue                         # asserted by its boundary literals; content ignored, not stored
        nb = _next_anchor(parts, i + 1, canon, pos, end, plan)
        name = path + p.field
        if p.kind == "scope":               # §3.4 R5 ladder: structure | none | self | extract=false
            nb = _scope_node_end(p, canon, pos, end, plan) or nb
            lead = _first_anchor(p.body.parts, plan)
            if not p.extract:
                rendered = render(p.body, record)
                rstart = rpos
                rend = rpos + len(rendered)
                dry = state.fork(emit=False)
                _, _, routed, _ = _extract(p.body.parts, dry, pos, nb, drift, meta, name + ".", "no_store", plan=plan, rpos=rpos)
                if not routed:
                    return record, end, False, rpos
                state.span(name, "scope", rstart, rend)
                state.op(rstart, rend, canon.raw(pos, nb), rendered=rendered)
                pos = nb
                rpos = rend
                continue
            if p.assert_depth == "none":
                rendered = render(p.body, record)
                rstart = rpos
                rend = rpos + len(rendered)
                state.span(name, "scope", rstart, rend)
                state.mask(name, "scope", rstart, rend, canon.raw_offset(pos), canon.raw_offset(nb))
                pos = nb
                rpos = rend
                continue                     # this subtree is fully declared-ignored
            if p.assert_depth == "self":     # assert the boundary node exists; ignore everything inside
                if lead and _find_anchor_text(lead, canon, pos, nb) == -1:
                    drift.append(DriftItem(name, "anchor", "anchor_missing", expected=lead[:48]))
                rendered = render(p.body, record)
                rstart = rpos
                rend = rpos + len(rendered)
                state.span(name, "scope", rstart, rend)
                state.mask(name, "scope", rstart, rend, canon.raw_offset(pos), canon.raw_offset(nb))
                pos = nb
                rpos = rend
                continue
            if p.assert_depth == "structure":
                _assert_structure_scope(p, canon, pos, nb, drift, name, plan)
                rendered = render(p.body, record)
                rstart = rpos
                rend = rpos + len(rendered)
                state.span(name, "scope", rstart, rend)
                state.mask(name, "scope", rstart, rend, canon.raw_offset(pos), canon.raw_offset(nb))
                pos = nb
                rpos = rend
                continue
            rstart = rpos
            sub, _, routed, rpos = _extract(p.body.parts, state, pos, nb, drift, meta, name + ".", mode, plan=plan, rpos=rpos)
            if not routed:
                return record, end, False, rpos
            record.update(sub)               # scope is transparent: inner values merge into the parent record
            if p.assert_depth != "deep":
                state.span(name, "scope", rstart, rpos)
        elif p.kind == "iter":
            items, rpos, routed = _items(p.item, state, pos, nb, drift, meta, name, mode, plan=plan, rpos=rpos)
            if not routed:
                return record, end, False, rpos
            if mode != "no_store":
                record[p.field] = items
            low = p.min_count if p.min_count is not None else (p.count[0] if p.count else 1)
            if len(items) < low:
                drift.append(DriftItem(name, "iterator", "too_few_items", len(items), low))
            high = p.max_count
            if high is not None and len(items) > high:
                drift.append(DriftItem(name, "iterator", "too_many_items", len(items), high))
        elif p.kind == "opt":
            lead = _first_anchor(p.body.parts, plan)
            if lead and _find_anchor_text(lead, canon, pos, nb) != -1:
                child = state.fork()
                sub, _, routed, child_rpos = _extract(p.body.parts, child, pos, nb, drift, meta, name + ".", mode, plan=plan, rpos=rpos)
                if not routed:
                    return record, end, False, rpos
                if mode != "no_store":
                    state.merge(child)
                    record[p.field] = sub
                    rpos = child_rpos
            elif mode != "no_store":
                record[p.field] = None
        elif p.kind == "oneof":              # §4.3-③: declaration order = priority, first clean arm wins
            attempts: list[dict] = []
            for arm_name, arm in p.arms or ():
                lead = _first_anchor(arm.parts, plan)
                if lead and _find_anchor_text(lead, canon, pos, nb) == -1:
                    attempts.append({"form": arm_name, "reason": "form_anchor_absent", "expected": lead[:48]})
                    continue
                sub_drift: list[DriftItem] = []       # probe buffer — a losing arm's drift is not page drift
                child = state.fork()
                sub, _, routed, child_rpos = _extract(arm.parts, child, pos, nb, sub_drift, meta, f"{name}.{arm_name}.", mode, plan=plan, rpos=rpos)
                if routed and not sub_drift:          # arm-local status ok: structure held, required slots filled
                    state.merge(child)
                    if mode != "no_store":
                        record[p.field] = {"form": arm_name, **sub}
                    rpos = child_rpos
                    break
                first = sub_drift[0].to_json() if sub_drift else {"reason": "form_route_lost"}
                attempts.append({"form": arm_name, **first})
            else:
                drift.append(DriftItem(name, "oneof", "no_form_matched", observed=attempts))
        elif p.content_kind == "rich_html":
            chunk = canon.raw(pos, nb)
            rstart = rpos
            if p.volatile:
                _assert_volatile(p.field, chunk.strip(), meta, drift, name, plan)
                rendered = ""
                state.span(name, "volatile", rstart, rstart)
                state.op(rstart, rstart, chunk)
            elif p.embedded:
                folded = False
                carrier_plan = plan.json_carrier_for(p) if plan is not None else None
                carrier_align = carrier_plan.align_dict() if carrier_plan is not None else p.embedded_align
                if carrier_align:
                    leaves = embedded.project_named(
                        p.embedded,
                        chunk,
                        carrier_align,
                        projection_targets=carrier_plan.projection_targets if carrier_plan is not None else None,
                        decoded_projection_targets=carrier_plan.decoded_projection_targets if carrier_plan is not None else None,
                    )
                    if leaves is not None:
                        _fold_embedded_leaves(p, leaves, record, drift, name, meta, store=(mode != "no_store"), align=carrier_align, plan=plan)
                        folded = True
                if not folded:
                    obj = embedded.parse_named(p.embedded, chunk)
                    if obj is not None:
                        _fold_embedded(p, obj, record, drift, name, meta, store=(mode != "no_store"), align=carrier_align, plan=plan)
                        folded = True
                if not folded and mode is None:
                    drift.append(DriftItem(name, "json", "json_carrier_unparseable"))
                rendered = ""
                state.span(name, "embedded", rstart, rstart)
                state.op(rstart, rstart, chunk)
            elif mode != "no_store":
                record[p.field] = chunk
                rendered = chunk
            else:
                rendered = ""
                state.op(rstart, rstart, chunk)
            if p.stored and not chunk.strip():
                drift.append(DriftItem(name, "slot", "slot_absent"))
            rpos += len(rendered)
        else:
            raw = canon.raw(pos, nb)
            value = raw.strip()
            rstart = rpos
            if p.default:
                rendered = _default_value(meta, p.field)
                state.span(name, "default", rstart, rstart + len(rendered))
            elif p.derive is not None:
                _assert_derived(p, value, record, meta, drift, name, store=(mode != "no_store"), plan=plan)
                rendered = resolve(p, record)
            elif p.volatile:
                _assert_volatile(p.field, value, meta, drift, name, plan)
                rendered = ""
                state.span(name, "volatile", rstart, rstart)
            elif mode != "no_store":
                record[p.field] = value
                rendered = value
            else:
                rendered = ""
            if p.volatile:
                state.op(rstart, rstart, raw)
            else:
                state.op(rstart, rstart + len(rendered), raw, rendered=rendered)
            rpos += len(rendered)
            if p.stored and not value:
                drift.append(DriftItem(name, "slot", "slot_absent"))
        pos = nb
    return record, pos, True, rpos


def _items(
    item: Template,
    state: _ResidualState,
    start: int,
    end: int,
    drift: list[DriftItem],
    meta: dict,
    base: str,
    mode=None,
    *,
    plan: Plan | None,
    rpos: int,
) -> tuple[list[dict], int, bool]:
    lead = _first_anchor(item.parts, plan)
    if not lead:                             # unanchored item: cannot split safely (§4.4)
        return [], rpos, True
    out: list[dict] = []
    pos = start
    while True:
        idx = _find_anchor_text(lead, state.canon, pos, end)
        if idx == -1:
            break
        item_token = _anchor_token_at(state.canon, idx)
        nxt = _find_item_lead(lead, state.canon, idx + len(lead), end, item_token)
        item_end = nxt if nxt != -1 else end
        rec, _, routed, rpos = _extract(item.parts, state, idx, item_end, drift, meta, f"{base}[{len(out)}].", mode, plan=plan, rpos=rpos)
        if not routed:
            return out, rpos, False
        out.append(rec)
        if nxt == -1:
            break
        pos = nxt
    return out, rpos, True


def _find_item_lead(lead: str, canon: Canon, pos: int, end: int, current_token) -> int:
    """Find the next iterator item lead at the current item depth.

    Nested iterators may legitimately reuse the same lead literal (for example
    nested ``<li>`` lists). The next outer item is the next same-depth lead; a
    deeper occurrence belongs to a child iterator and must not terminate the
    parent item.
    """
    idx = _find_anchor_text(lead, canon, pos, end)
    if current_token is None or current_token.matching_close_start is None:
        return idx
    while idx != -1:
        token = _anchor_token_at(canon, idx)
        if token is not None and token.depth == current_token.depth:
            return idx
        idx = _find_anchor_text(lead, canon, idx + len(lead), end)
    return -1


def _anchor_token_at(canon: Canon, start: int):
    for token in canon.depth.tokens:
        if token.canon_start == start and token.kind in {"open", "void"}:
            return token
    return None


def _assert_structure_scope(scope: object, canon: Canon, start: int, end: int, drift: list[DriftItem], name: str, plan: Plan | None) -> None:
    expected = plan.structure_skeleton_for(scope) if plan is not None else None
    if expected is None:
        expected = tuple(_tag_skeleton(_literal_html(scope.body.parts)))
    if not expected:
        return
    observed = tuple(_tag_skeleton(canon.raw(start, end)))
    if observed != expected:
        drift.append(DriftItem(name, "anchor", "structure_skeleton_mismatch", observed=observed, expected=expected))


def _literal_html(parts: list) -> str:
    out: list[str] = []
    for part in parts:
        if isinstance(part, str):
            out.append(part)
            continue
        for child in part.subtemplates():
            out.append(_literal_html(child.parts))
    return "".join(out)


def _tag_skeleton(html: str) -> list[tuple]:
    return [tok.key for tok in tokenize(html) if tok.kind in {"open", "close", "void"}]


def _scope_node_end(scope: object, canon: Canon, pos: int, end: int, plan: Plan | None) -> int | None:
    """End of the live node wrapped by a data-wa-- scope, using the depth index (§5.0).

    Scope markers are inserted before the scoped node's opening tag. If that node is
    present at the current position, jump to its matching close instead of looking
    for the next outer anchor, which may appear inside the ignored subtree.
    """
    lead = _first_anchor(scope.body.parts, plan)
    if not lead or not canon.startswith(lead, pos, end):
        return None
    first_tag = next((tok for tok in tokenize(lead) if tok.kind == "open"), None)
    if first_tag is None:
        return None
    return canon.depth.close_end_after(pos + len(first_tag.raw))


def _assert_volatile(field: str, value: str, meta: dict, drift: list[DriftItem], name: str, plan: Plan | None) -> None:
    compiled = plan.volatile_for(field) if plan is not None else None
    spec = compiled.spec if compiled is not None else _volatile_spec(meta, field)
    if not value:
        drift.append(DriftItem(name, "volatile", "volatile_absent", observed=value, expected=spec or {"present": True}))
        return
    reason = compiled.shape_error(value) if compiled is not None else _volatile_shape_error(value, spec)
    if reason is not None:
        drift.append(DriftItem(name, "volatile", reason, observed=value, expected=spec))


def _assert_derived(p, observed: str, record: dict, meta: dict, drift: list[DriftItem], name: str, *, store: bool = True, plan: Plan | None = None) -> None:
    compiled = plan.derive_for_hole(p) if plan is not None else None
    if compiled is not None:
        expected = compiled.evaluate(record)
        action = "ok" if matches(expected, observed, mode=compiled.match) else compiled.policy
        spec = {"fn": compiled.fn, "match": compiled.match, "on_fail": compiled.policy}
    else:
        expected = None
        spec = _derive_rule(meta, p.field)
        action = enforce(p, record, observed, mode=str(spec.get("match") or "exact"), policy=str(spec.get("on_fail") or "hard_fail"))
    if action not in {"ok", "hard_fail", "fallback_store", "warn", "re_derive"}:
        action = "hard_fail"
    if action == "ok":
        return
    if action == "fallback_store" and store:
        record[p.field] = observed
        return
    if action == "fallback_store":
        return
    if action == "warn":
        return
    drift.append(DriftItem(name, "derive", "derive_mismatch", observed=observed, expected=expected if expected is not None else spec.get("fn") or p.derive))

def _derive_rule(meta: dict, field: str) -> dict[str, object]:
    derives = meta.get("derives") if isinstance(meta, dict) else None
    spec = derives.get(field) if isinstance(derives, dict) else None
    if isinstance(spec, dict):
        return spec
    return {"match": "exact", "on_fail": "hard_fail"}


def _volatile_spec(meta: dict, field: str) -> dict[str, object]:
    specs = meta.get("volatiles") if isinstance(meta, dict) else None
    spec = specs.get(field) if isinstance(specs, dict) else None
    return dict(spec) if isinstance(spec, dict) else {"type": "string"}


def _volatile_shape_error(value: str, spec: dict[str, object]) -> str | None:
    typ = str(spec.get("type") or "string")
    if typ == "number":
        if _number(value) is None:
            return "volatile_shape_mismatch"
        rng = spec.get("range", spec.get("value_range"))
        if isinstance(rng, list) and len(rng) == 2:
            number = _number(value)
            low = _number(rng[0])
            high = _number(rng[1])
            if number is not None and low is not None and high is not None and not (low <= number <= high):
                return "volatile_shape_mismatch"
        digits = spec.get("digits")
        if isinstance(digits, int) and digits >= 0 and len(re.sub(r"\D", "", value)) != digits:
            return "volatile_shape_mismatch"
        return None
    if typ != "string":
        return "volatile_shape_mismatch"
    min_len = spec.get("min_len")
    max_len = spec.get("max_len")
    if isinstance(min_len, int) and len(value) < min_len:
        return "volatile_shape_mismatch"
    if isinstance(max_len, int) and len(value) > max_len:
        return "volatile_shape_mismatch"
    charset = str(spec.get("charset") or "")
    if charset == "hex" and re.fullmatch(r"[0-9A-Fa-f]+", value) is None:
        return "volatile_shape_mismatch"
    if charset in {"token", "base64"} and re.fullmatch(r"[A-Za-z0-9_\-+/=.:]+", value) is None:
        return "volatile_shape_mismatch"
    if charset in {"digit", "digits"} and re.fullmatch(r"[0-9]+", value) is None:
        return "volatile_shape_mismatch"
    return None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def _default_value(meta: dict, field: str) -> str:
    defaults = meta.get("defaults") if isinstance(meta, dict) else None
    if not isinstance(defaults, dict):
        return ""
    value = defaults.get(field, "")
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "" if value is None else str(value)


def _next_anchor(parts: list, start: int, canon: Canon, pos: int, end: int, plan: Plan | None) -> int:
    """Canonical index of the first subsequent present literal — the hole's right boundary."""
    checked = 0
    for p in parts[start:]:
        if isinstance(p, str):
            lit = _literal_anchor(p, plan)
            if lit:
                checked += 1
                idx = _find_scoped_boundary_anchor(p, lit, canon, pos, end, plan)
                if idx != -1:
                    return idx
                if checked >= _K_MISS:
                    return end
    return end


def _find_scoped_boundary_anchor(literal: str, anchor: str, canon: Canon, pos: int, end: int, plan: Plan | None) -> int:
    if anchor.startswith("</"):
        close = canon.depth.close_start_after(pos)
        if close is not None and close >= pos and close < end and canon.startswith(anchor, close, end):
            return close
    return _find_anchor(literal, plan, canon, pos, end)


def _first_anchor(parts: list, plan: Plan | None = None) -> str | None:
    literal = _first_literal(parts, plan)
    return _literal_anchor(literal, plan) if literal is not None else None


def _first_literal(parts: list, plan: Plan | None = None) -> str | None:
    for p in parts:
        if isinstance(p, str):
            lit = _literal_anchor(p, plan)
            if lit:
                return p
    return None


def _literal_anchor(literal: str, plan: Plan | None) -> str:
    return plan.anchor_for(literal).canonical if plan is not None else canon_literal(literal)


def _find_anchor(literal: str, plan: Plan | None, canon: Canon, pos: int, end: int) -> int:
    if len(literal) >= 4096:
        raw_start = canon.raw_offset(pos)
        raw_end = canon.raw_offset(end)
        if raw_start + len(literal) <= raw_end and canon.html.startswith(literal, raw_start):
            return pos
    if plan is None:
        return _find_anchor_text(canon_literal(literal), canon, pos, end)
    anchor = plan.anchor_for(literal)
    if not anchor.unique_in_scope or not anchor.prefix or anchor.prefix == anchor.canonical:
        return _find_anchor_text(anchor.canonical, canon, pos, end)
    idx = canon.find(anchor.prefix, pos, end)
    while idx != -1:
        if canon.startswith(anchor.canonical, idx, end):
            return idx
        idx = canon.find(anchor.prefix, idx + 1, end)
    return -1


def _find_anchor_text(anchor: str, canon: Canon, pos: int, end: int) -> int:
    return canon.find(anchor, pos, end)
