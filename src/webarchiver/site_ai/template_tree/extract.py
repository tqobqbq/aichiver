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
from webarchiver.site_ai.template_tree.canon import (
    AnchorMatch,
    Canon,
    TagAnchor,
    anchor_pattern,
    canon_literal,
    canonicalize,
)
from webarchiver.site_ai.template_tree.derive import enforce, matches, resolve
from webarchiver.site_ai.template_tree.lex import tokenize
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.plan import (
    AnchorPlan,
    DynamicAnchorPlan,
    DynamicTagPattern,
    Plan,
    compile_template,
)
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


@dataclass(frozen=True, slots=True)
class _DynamicAnchorMatch:
    start: int
    end: int
    captures: tuple[str, ...]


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
        if rendered is not None:
            # Canonical matching may accept a literal with byte-level spelling differences;
            # retain only that exact delta, never the shared stable literal around it.
            prefix = 0
            shared = min(len(original), len(rendered))
            while prefix < shared and original[prefix] == rendered[prefix]:
                prefix += 1
            suffix = 0
            shared -= prefix
            while suffix < shared and original[-suffix - 1] == rendered[-suffix - 1]:
                suffix += 1
            if prefix or suffix:
                original_end = len(original) - suffix if suffix else len(original)
                rendered_end = len(rendered) - suffix if suffix else len(rendered)
                start += prefix
                end -= suffix
                original = original[prefix:original_end]
                rendered = rendered[prefix:rendered_end]
        if start == end and original == "":
            return
        if rendered is not None and original == rendered:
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
    plan = template if isinstance(template, Plan) else compile_template(template)
    template = plan.template
    canon = canonicalize(html)
    gate = _route_gate(template, plan, canon)
    if gate is not None:
        return _empty_result("route_mismatch", [gate], {})
    drift: list[DriftItem] = []
    state = _ResidualState(canon)
    record, page_pos, routed, rendered_len = _extract(
        template.parts,
        state,
        0,
        len(canon),
        drift,
        template.meta,
        plan=plan,
        rpos=0,
    )
    if routed and page_pos < len(canon):
        state.op(rendered_len, rendered_len, canon.raw(page_pos, len(canon)))
    if routed:
        _check_relations(template.meta, record, drift, plan=plan)
    return _result(state, rendered_len, "route_mismatch" if not routed else _status(drift), drift, record)


def extract(template: Template | Plan, html: str) -> dict:
    """Backward reading of the one artifact — just the record."""
    plan = template if isinstance(template, Plan) else compile_template(template)
    template = plan.template
    canon = canonicalize(html)
    state = _ResidualState(canon, emit=False)
    record, _, _, _ = _extract(template.parts, state, 0, len(canon), [], template.meta, plan=plan, rpos=0)
    return record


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
            lead_literals = [_first_literal(arm.parts, plan) for _name, arm in p.arms or ()]
            if any(lead and _find_anchor(lead, plan, canon, 0, len(canon)) != -1 for lead in lead_literals):
                return None
            expected = [_literal_anchor(lead, plan)[:48] for lead in lead_literals if lead]
            return DriftItem(p.field, "route", "no_form_anchor", expected=expected)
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


def _drift_field(path: str) -> str:
    return path.rstrip(".") or "*"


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
    skipped = 0
    for i, p in enumerate(parts):
        if skipped:
            skipped -= 1
            continue
        if isinstance(p, str):
            dynamic = plan.dynamic_anchor_for(p) if plan is not None else None
            if dynamic is not None:
                rstart = rpos
                match = _match_dynamic_anchor(dynamic, canon, pos, end)
                skipped = dynamic.part_count - 1
                if match is None:
                    lit = _literal_anchor(p, plan)
                    drift.append(
                        DriftItem(
                            _drift_field(path),
                            "anchor",
                            "anchor_missing",
                            expected=lit[:48],
                        )
                    )
                    miss += 1
                    rendered = _render_dynamic_anchor(dynamic, record, meta, mode, plan)
                    rend = rpos + len(rendered)
                    state.op(rpos, rend, "", rendered=rendered)
                    rpos = rend
                    if miss >= _K_MISS:
                        return record, end, False, rpos
                    continue
                if match.start > pos:
                    state.op(rstart, rstart, canon.raw(pos, match.start))
                rpos = _consume_dynamic_anchor(
                    dynamic,
                    match,
                    state,
                    record,
                    drift,
                    meta,
                    path,
                    mode,
                    plan,
                    rpos,
                )
                miss = 0
                pos = match.end
                continue
            rstart = rpos
            rend = rpos + len(p)
            lit = _literal_anchor(p, plan)
            if not lit:                      # whitespace-only literal asserts nothing (§4.1)
                rpos = rend
                continue
            match = _match_anchor(p, plan, canon, pos, end)
            if match is None:
                drift.append(
                    DriftItem(
                        _drift_field(path),
                        "anchor",
                        "anchor_missing",
                        expected=lit[:48],
                    )
                )
                miss += 1
                state.op(rstart, rend, "", rendered=p)
                rpos = rend
                if miss >= _K_MISS:
                    return record, end, False, rpos
                continue                     # first miss already recorded; resync on a later anchor
            if match.start > pos:
                state.op(rstart, rstart, canon.raw(pos, match.start))
            raw_literal = canon.raw(match.start, match.end)
            state.op(rstart, rend, raw_literal, rendered=p)
            miss = 0
            pos = match.end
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
            lead = _first_literal(p.body.parts, plan)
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
                if lead and _find_anchor(lead, plan, canon, pos, nb) == -1:
                    drift.append(DriftItem(name, "anchor", "anchor_missing", expected=_literal_anchor(lead, plan)[:48]))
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
            items, rpos, routed = _items(
                p.item,
                p.separator,
                state,
                pos,
                nb,
                drift,
                meta,
                name,
                mode,
                plan=plan,
                rpos=rpos,
            )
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
            lead = _first_literal(p.body.parts, plan)
            if lead and _find_anchor(lead, plan, canon, pos, nb) != -1:
                child = state.fork()
                sub, child_pos, routed, child_rpos = _extract(
                    p.body.parts,
                    child,
                    pos,
                    nb,
                    drift,
                    meta,
                    name + ".",
                    mode,
                    plan=plan,
                    rpos=rpos,
                )
                if not routed:
                    return record, end, False, rpos
                if mode != "no_store":
                    if child_pos < nb:
                        child.op(child_rpos, child_rpos, canon.raw(child_pos, nb))
                    state.merge(child)
                    record[p.field] = sub
                    rpos = child_rpos
            else:
                if mode != "no_store":
                    record[p.field] = None
                if nb > pos:
                    raw = canon.raw(pos, nb)
                    state.op(rpos, rpos, raw)
                    observed = re.sub(r"\s+", " ", raw).strip()
                    if observed:
                        drift.append(DriftItem(
                            name,
                            "anchor",
                            "unexpected_content_before_next_anchor",
                            observed=observed[:48],
                        ))
        elif p.kind == "oneof":              # §4.3-③: declaration order = priority, first clean arm wins
            attempts: list[dict] = []
            for arm_name, arm in p.arms or ():
                lead = _first_literal(arm.parts, plan)
                if lead and _find_anchor(lead, plan, canon, pos, nb) == -1:
                    attempts.append({
                        "form": arm_name,
                        "reason": "form_anchor_absent",
                        "expected": _literal_anchor(lead, plan)[:48],
                    })
                    continue
                sub_drift: list[DriftItem] = []       # probe buffer — a losing arm's drift is not page drift
                child = state.fork()
                sub, child_pos, routed, child_rpos = _extract(
                    arm.parts,
                    child,
                    pos,
                    nb,
                    sub_drift,
                    meta,
                    f"{name}.{arm_name}.",
                    mode,
                    plan=plan,
                    rpos=rpos,
                )
                if routed and not sub_drift:          # arm-local status ok: structure held, required slots filled
                    if child_pos < nb:
                        child.op(child_rpos, child_rpos, canon.raw(child_pos, nb))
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
                folded = not chunk.strip() and not _requires_present_value(p)
                carrier_plan = plan.json_carrier_for(p) if plan is not None else None
                carrier_align = carrier_plan.align_dict() if carrier_plan is not None else p.embedded_align
                if not folded and carrier_align:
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
                rendered = _stable_record_text(record, p.field, chunk, drift, name)
                state.op(rstart, rstart + len(rendered), chunk, rendered=rendered)
            else:
                rendered = ""
                state.op(rstart, rstart, chunk)
            if _requires_present_value(p) and not chunk.strip():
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
                state.span(name, "source_spelling", rstart, rstart + len(rendered))
            elif p.volatile:
                _assert_volatile(p.field, value, meta, drift, name, plan)
                rendered = ""
                state.span(name, "volatile", rstart, rstart)
            elif mode != "no_store":
                rendered = _stable_record_text(record, p.field, value, drift, name)
                state.span(name, "source_spelling", rstart, rstart + len(rendered))
            else:
                rendered = ""
            if p.volatile:
                state.op(rstart, rstart, raw)
            else:
                state.op(rstart, rstart + len(rendered), raw, rendered=rendered)
            rpos += len(rendered)
            if _requires_present_value(p) and not value:
                drift.append(DriftItem(name, "slot", "slot_absent"))
        pos = nb
    return record, pos, True, rpos


def _consume_dynamic_anchor(
    anchor: DynamicAnchorPlan,
    match: _DynamicAnchorMatch,
    state: _ResidualState,
    record: dict,
    drift: list[DriftItem],
    meta: dict,
    path: str,
    mode,
    plan: Plan,
    rpos: int,
) -> int:
    start = rpos
    rendered_parts: list[str] = []
    observed_parts: list[str] = []
    hole_ops: list[tuple[int, int, str, str]] = []
    capture_index = 0
    for part in anchor.parts:
        if isinstance(part, str):
            rendered_parts.append(part)
            observed_parts.append(part)
            rpos += len(part)
            continue
        observed = match.captures[capture_index]
        capture_index += 1
        rendered = _consume_dynamic_value(part, observed, state, record, drift, meta, path, mode, plan, rpos)
        rendered_parts.append(rendered)
        observed_parts.append(observed)
        hole_ops.append((rpos, rpos + len(rendered), observed, rendered))
        rpos += len(rendered)

    raw_anchor = state.canon.raw(match.start, match.end)
    rendered_anchor = "".join(rendered_parts)
    if raw_anchor == "".join(observed_parts):
        for hole_start, hole_end, observed, rendered in hole_ops:
            state.op(hole_start, hole_end, observed, rendered=rendered)
    else:
        state.op(start, rpos, raw_anchor, rendered=rendered_anchor)
    return rpos


def _consume_dynamic_value(
    hole,
    observed: str,
    state: _ResidualState,
    record: dict,
    drift: list[DriftItem],
    meta: dict,
    path: str,
    mode,
    plan: Plan,
    rpos: int,
) -> str:
    value = observed.strip()
    name = path + hole.field
    if hole.default:
        rendered = _default_value(meta, hole.field)
        state.span(name, "default", rpos, rpos + len(rendered))
    elif hole.derive is not None:
        _assert_derived(hole, value, record, meta, drift, name, store=(mode != "no_store"), plan=plan)
        rendered = resolve(hole, record)
        state.span(name, "source_spelling", rpos, rpos + len(rendered))
    elif hole.volatile:
        _assert_volatile(hole.field, value, meta, drift, name, plan)
        rendered = ""
        state.span(name, "volatile", rpos, rpos)
    elif mode != "no_store":
        rendered = _stable_record_text(record, hole.field, value, drift, name)
        state.span(name, "source_spelling", rpos, rpos + len(rendered))
    else:
        rendered = ""
    if _requires_present_value(hole) and not value:
        drift.append(DriftItem(name, "slot", "slot_absent"))
    return rendered


def _requires_present_value(hole) -> bool:
    return hole.stored and hole.presence >= 1.0


def _stable_record_text(
    record: dict,
    field: str,
    observed: str,
    drift: list[DriftItem],
    name: str,
) -> str:
    """Keep repeated field occurrences in one rendered coordinate system.

    A codec may intentionally reuse one field for an attribute and its visible
    text.  The page spellings can differ (for example, a shortened link label),
    but render has only one record value for every occurrence.  The first
    observation therefore owns the record; later differences are represented
    by the same-pass residual instead of shifting earlier rendered offsets.  A
    mismatch remains explicit drift because one stored field cannot faithfully
    describe two different observed values.
    """
    if field in record:
        expected = str(record[field])
        if observed != expected:
            drift.append(DriftItem(
                name,
                "equal",
                "repeated_field_values_differ",
                observed=observed,
                expected=expected,
            ))
        return expected
    record[field] = observed
    return observed


def _render_dynamic_anchor(
    anchor: DynamicAnchorPlan,
    record: dict,
    meta: dict,
    mode,
    plan: Plan,
) -> str:
    out: list[str] = []
    for part in anchor.parts:
        if isinstance(part, str):
            out.append(part)
        elif part.default:
            out.append(_default_value(meta, part.field))
        elif part.derive is not None:
            compiled = plan.derive_for_hole(part)
            out.append(compiled.evaluate(record) if compiled is not None else resolve(part, record))
        elif not part.volatile and mode != "no_store":
            out.append(str(record.get(part.field, "")))
    return "".join(out)


def _items(
    item: Template,
    separator: Template | None,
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
    lead = _first_literal(item.parts, plan)
    if not lead:                             # unanchored item: cannot split safely (§4.4)
        if end > start:
            state.op(rpos, rpos, state.canon.raw(start, end))
        return [], rpos, True
    if separator is not None:
        return _separated_items(
            item,
            separator,
            lead,
            state,
            start,
            end,
            drift,
            meta,
            base,
            mode,
            plan=plan,
            rpos=rpos,
        )
    out: list[dict] = []
    pos = start
    while True:
        match = _match_anchor(lead, plan, state.canon, pos, end)
        if match is None:
            if not out and end > pos:
                state.op(rpos, rpos, state.canon.raw(pos, end))
            break
        if match.start > pos:
            state.op(rpos, rpos, state.canon.raw(pos, match.start))
        item_token = _anchor_token_at(state.canon, match.start)
        nxt = _find_item_lead(lead, plan, state.canon, match.end, end, item_token)
        item_end = nxt.start if nxt is not None else end
        rec, item_pos, routed, rpos = _extract(
            item.parts,
            state,
            match.start,
            item_end,
            drift,
            meta,
            f"{base}[{len(out)}].",
            mode,
            plan=plan,
            rpos=rpos,
        )
        if not routed:
            return out, rpos, False
        if item_pos < item_end:
            state.op(rpos, rpos, state.canon.raw(item_pos, item_end))
        out.append(rec)
        if nxt is None:
            break
        pos = nxt.start
    return out, rpos, True


def _separated_items(
    item: Template,
    separator: Template,
    lead: str,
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
    separator_lead = _first_literal(separator.parts, plan)
    if not separator_lead:
        if end > start:
            state.op(rpos, rpos, state.canon.raw(start, end))
        return [], rpos, True
    out: list[dict] = []
    pos = start
    while True:
        match = _match_anchor(lead, plan, state.canon, pos, end)
        if match is None:
            if not out and end > pos:
                state.op(rpos, rpos, state.canon.raw(pos, end))
            break
        if match.start > pos:
            state.op(rpos, rpos, state.canon.raw(pos, match.start))
        item_token = _anchor_token_at(state.canon, match.start)
        next_item = _find_item_lead(lead, plan, state.canon, match.end, end, item_token)
        separator_match = _find_peer_anchor(
            separator_lead,
            plan,
            state.canon,
            match.end,
            end,
            item_token,
        )
        has_separator = separator_match is not None and (
            next_item is None or separator_match.start < next_item.start
        )
        item_end = separator_match.start if has_separator else (
            next_item.start if next_item is not None else end
        )
        rec, item_pos, routed, rpos = _extract(
            item.parts,
            state,
            match.start,
            item_end,
            drift,
            meta,
            f"{base}[{len(out)}].",
            mode,
            plan=plan,
            rpos=rpos,
        )
        if not routed:
            return out, rpos, False
        if item_pos < item_end:
            state.op(rpos, rpos, state.canon.raw(item_pos, item_end))
        out.append(rec)
        if has_separator:
            following = _find_item_lead(
                lead,
                plan,
                state.canon,
                separator_match.end,
                end,
                item_token,
            )
            if following is None:
                dry = state.fork(emit=False)
                _, _, routed, _ = _extract(
                    separator.parts,
                    dry,
                    separator_match.start,
                    end,
                    drift,
                    meta,
                    f"{base}.separator[{len(out) - 1}].",
                    "no_store",
                    plan=plan,
                    rpos=rpos,
                )
                if not routed:
                    return out, rpos, False
                state.op(rpos, rpos, state.canon.raw(separator_match.start, end))
                drift.append(DriftItem(base, "iterator", "separator_without_following_item"))
                break
            _, separator_pos, routed, rpos = _extract(
                separator.parts,
                state,
                separator_match.start,
                following.start,
                drift,
                meta,
                f"{base}.separator[{len(out) - 1}].",
                "no_store",
                plan=plan,
                rpos=rpos,
            )
            if not routed:
                return out, rpos, False
            if separator_pos < following.start:
                state.op(rpos, rpos, state.canon.raw(separator_pos, following.start))
            pos = following.start
            continue
        if next_item is None:
            break
        rendered_separator = render(separator, {})
        state.op(rpos, rpos + len(rendered_separator), "", rendered=rendered_separator)
        rpos += len(rendered_separator)
        drift.append(DriftItem(
            base,
            "iterator",
            "separator_missing",
            expected=_literal_anchor(separator_lead, plan)[:48],
        ))
        pos = next_item.start
    return out, rpos, True


def _find_item_lead(lead: str, plan: Plan | None, canon: Canon, pos: int, end: int, current_token) -> AnchorMatch | None:
    """Find the next iterator item lead at the current item depth.

    Nested iterators may legitimately reuse the same lead literal (for example
    nested ``<li>`` lists). The next outer item is the next same-depth lead; a
    deeper occurrence belongs to a child iterator and must not terminate the
    parent item.
    """
    return _find_peer_anchor(lead, plan, canon, pos, end, current_token)


def _find_peer_anchor(
    lead: str,
    plan: Plan | None,
    canon: Canon,
    pos: int,
    end: int,
    current_token,
) -> AnchorMatch | None:
    match = _match_anchor(lead, plan, canon, pos, end)
    if current_token is None or current_token.matching_close_start is None:
        return match
    while match is not None:
        token = _anchor_token_at(canon, match.start)
        if token is not None and token.depth == current_token.depth:
            return match
        match = _match_anchor(lead, plan, canon, match.end, end)
    return None


def _anchor_token_at(canon: Canon, start: int):
    token = canon.depth.token_at(start)
    return token if token is not None and token.kind in {"open", "void"} else None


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
    lead = _first_literal(scope.body.parts, plan)
    if not lead:
        return None
    match = _match_anchor(lead, plan, canon, pos, end)
    if match is None or match.start != pos:
        return None
    first_tag = next((token for token in canon.depth.iter_tokens(match.start, match.end) if token.kind == "open"), None)
    return first_tag.matching_close_end if first_tag is not None else None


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
    """Canonical index of the next present literal or structured-hole lead."""
    checked = 0
    for p in parts[start:]:
        if isinstance(p, str):
            lit = _literal_anchor(p, plan)
            if not lit:
                continue
            indices = (_find_scoped_boundary_anchor(p, lit, canon, pos, end, plan),)
        else:
            leads = _structured_leads(p, plan)
            if not leads:
                continue
            indices = tuple(_find_anchor(lead, plan, canon, pos, end) for lead in leads)
        checked += 1
        present = [index for index in indices if index != -1]
        if present:
            return min(present)
        if checked >= _K_MISS:
            return end
    return end


def _structured_leads(hole, plan: Plan | None) -> tuple[str, ...]:
    if hole.kind == "oneof":
        return tuple(
            lead
            for _name, arm in hole.arms or ()
            if (lead := _first_literal(arm.parts, plan)) is not None
        )
    child = hole.item if hole.kind == "iter" else hole.body if hole.kind in {"opt", "scope"} else None
    if child is None:
        return ()
    lead = _first_literal(child.parts, plan)
    return (lead,) if lead is not None else ()


def _find_scoped_boundary_anchor(literal: str, anchor: str, canon: Canon, pos: int, end: int, plan: Plan | None) -> int:
    if anchor.startswith("</"):
        close = canon.depth.close_start_after(pos)
        if close is not None and close >= pos and close < end:
            match = _match_anchor(literal, plan, canon, close, end)
            if match is not None and match.start == close:
                return close
    return _find_anchor(literal, plan, canon, pos, end)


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
    match = _match_anchor(literal, plan, canon, pos, end)
    return match.start if match is not None else -1


def _match_anchor(
    literal: str,
    plan: Plan | None,
    canon: Canon,
    pos: int,
    end: int,
) -> AnchorMatch | _DynamicAnchorMatch | None:
    dynamic = plan.dynamic_anchor_for(literal) if plan is not None else None
    if dynamic is not None:
        return _match_dynamic_anchor(dynamic, canon, pos, end)
    compiled = plan.anchor_for(literal) if plan is not None else None
    canonical = compiled.canonical if compiled is not None else canon_literal(literal)
    if len(literal) >= 4096:
        raw_start = canon.raw_offset(pos)
        raw_end = canon.raw_offset(end)
        if raw_start + len(literal) <= raw_end and canon.html.startswith(literal, raw_start):
            return AnchorMatch(pos, pos + len(canonical))
    idx = _find_exact_anchor(canonical, compiled, canon, pos, end)
    if idx != -1:
        return AnchorMatch(idx, idx + len(canonical))
    pattern = compiled.pattern if compiled is not None else anchor_pattern(literal)
    return canon.find_equivalent(pattern, pos, end) if pattern is not None else None


def _match_dynamic_anchor(
    anchor: DynamicAnchorPlan,
    canon: Canon,
    pos: int,
    end: int,
) -> _DynamicAnchorMatch | None:
    first = anchor.pattern[0]
    if isinstance(first, str):
        candidate = canon.find(first, pos, end)
        while candidate != -1:
            match = _match_dynamic_anchor_at(anchor, canon, candidate, end)
            if match is not None:
                return match
            candidate = canon.find(first, candidate + 1, end)
        return None
    for token in canon.depth.iter_tokens(pos, end):
        if not _dynamic_pattern_tag_matches(first, token, canon):
            continue
        match = _match_dynamic_anchor_at(anchor, canon, token.canon_start, end)
        if match is not None:
            return match
    return None


def _match_dynamic_anchor_at(
    anchor: DynamicAnchorPlan,
    canon: Canon,
    start: int,
    end: int,
) -> _DynamicAnchorMatch | None:
    captures: list[str | None] = [None] * len(anchor.holes)
    cursor = start
    for part in anchor.pattern:
        if isinstance(part, str):
            if not canon.startswith(part, cursor, end):
                return None
            cursor += len(part)
            continue
        token = canon.depth.token_at(cursor)
        if token is None or token.canon_end > end:
            return None
        if isinstance(part, TagAnchor):
            if not _static_tag_matches(part, token):
                return None
        else:
            observed = _match_dynamic_tag(part, token, canon)
            if observed is None:
                return None
            for capture, value in observed.items():
                captures[capture] = value
        cursor = token.canon_end
    if any(value is None for value in captures):
        return None
    return _DynamicAnchorMatch(start, cursor, tuple(value for value in captures if value is not None))


def _dynamic_pattern_tag_matches(pattern, token, canon: Canon) -> bool:
    if isinstance(pattern, TagAnchor):
        return _static_tag_matches(pattern, token)
    return _match_dynamic_tag(pattern, token, canon) is not None


def _static_tag_matches(expected: TagAnchor, observed) -> bool:
    return (
        observed.attrs is not None
        and observed.kind == expected.kind
        and observed.name == expected.name
        and observed.attrs == expected.attrs
    )


def _match_dynamic_tag(
    expected: DynamicTagPattern,
    observed,
    canon: Canon,
) -> dict[int, str] | None:
    if observed.attrs is None or observed.kind != expected.kind or observed.name != expected.name:
        return None
    raw = canon.html[observed.raw_start:observed.raw_end]
    lexical = tokenize(raw)
    if len(lexical) != 1:
        return None
    attrs = lexical[0].attrs
    if len({name for name, _value, _quote in attrs}) != len(attrs):
        return None
    values = {name: value for name, value, _quote in attrs}
    if set(values) != {attr.name for attr in expected.attrs}:
        return None
    captures: dict[int, str] = {}
    for attr in expected.attrs:
        value = values[attr.name]
        if attr.pattern is None:
            if value != attr.fixed_value:
                return None
            continue
        match = attr.pattern.fullmatch(value)
        if match is None:
            return None
        for capture, captured in zip(attr.captures, match.groups()):
            captures[capture] = captured
    return captures


def _find_exact_anchor(canonical: str, compiled: AnchorPlan | None, canon: Canon, pos: int, end: int) -> int:
    if compiled is None or not compiled.unique_in_scope or not compiled.prefix or compiled.prefix == canonical:
        return _find_anchor_text(canonical, canon, pos, end)
    idx = canon.find(compiled.prefix, pos, end)
    while idx != -1:
        if canon.startswith(canonical, idx, end):
            return idx
        idx = canon.find(compiled.prefix, idx + 1, end)
    return -1


def _find_anchor_text(anchor: str, canon: Canon, pos: int, end: int) -> int:
    return canon.find(anchor, pos, end)
