"""Render a record back into HTML by filling the template's holes (§5).

Forward reading of the one artifact: literals emit verbatim, holes take their
value from the record (derived holes are computed here, §9). This layer is
byte-faithful: public-view sanitization belongs at the service boundary.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from webarchiver.site_ai.template_tree.derive import resolve
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.plan import Plan, RenderStep


@dataclass(frozen=True, slots=True)
class RenderedSpan:
    field: str
    kind: str
    start: int
    end: int


def render(template: Template | Plan, record: dict) -> str:
    return render_with_spans(template, record)[0]


def render_with_spans(template: Template | Plan, record: dict) -> tuple[str, list[RenderedSpan]]:
    if isinstance(template, Plan):
        out: list[str] = []
        spans: list[RenderedSpan] = []
        _render_plan_into(template, template.render_ops, record or {}, out, spans, 0)
        return "".join(out), spans
    template = template.template if isinstance(template, Plan) else template
    out: list[str] = []
    spans: list[RenderedSpan] = []
    _render_into(template, record or {}, out, spans, 0)
    return "".join(out), spans


def _render_plan_into(plan: Plan, ops: tuple[RenderStep, ...], record: dict, out: list[str], spans: list[RenderedSpan], pos: int) -> int:
    for step in ops:
        if step.kind == "literal":
            out.append(step.value)
            pos += len(step.value)
            continue
        if step.kind == "opaque":
            spans.append(RenderedSpan(step.field, "opaque", pos, pos))
            continue
        if step.kind == "iter":
            for index, item in enumerate(record.get(step.field) or []):
                if index:
                    pos = _render_plan_into(plan, step.separator, {}, out, spans, pos)
                pos = _render_plan_into(plan, step.child, item if isinstance(item, dict) else {}, out, spans, pos)
        elif step.kind == "opt":
            sub = record.get(step.field)
            if step.field in record and sub is not None:
                pos = _render_plan_into(plan, step.child, sub if isinstance(sub, dict) else record, out, spans, pos)
        elif step.kind == "oneof":
            sub = record.get(step.field)
            sub = sub if isinstance(sub, dict) else {}
            for arm_name, child in step.arms:      # §5: the record's form key selects the arm
                if arm_name == sub.get("form"):
                    pos = _render_plan_into(plan, child, sub, out, spans, pos)
                    break
        elif step.kind == "scope":
            start = pos
            pos = _render_plan_into(plan, step.child, record, out, spans, pos)
            if step.assert_depth != "deep" or not step.extract:
                spans.append(RenderedSpan(step.field, "scope", start, pos))
        elif step.kind == "field":
            start = pos
            if step.span_kind in {"embedded", "volatile"}:
                value = ""
            else:
                derive_plan = plan.derives_by_hole.get(step.hole_id)
                if step.span_kind == "default":
                    value = _default_value(plan.meta, step.field)
                else:
                    value = derive_plan.evaluate(record) if derive_plan is not None else str(record.get(step.field, ""))
                out.append(value)
                pos += len(value)
            spans.append(RenderedSpan(step.field, step.span_kind, start, pos))
    return pos


def _render_into(template: Template, record: dict, out: list[str], spans: list[RenderedSpan], pos: int) -> int:
    for p in template.parts:
        if isinstance(p, str):
            out.append(p)
            pos += len(p)
            continue
        if p.opaque:
            spans.append(RenderedSpan(p.field, "opaque", pos, pos))
            continue                       # §3.4/R5: opaque content is declared-ignored, not reproduced
        if p.kind == "iter":
            for index, item in enumerate(record.get(p.field) or []):
                if index and p.separator is not None:
                    pos = _render_into(p.separator, {}, out, spans, pos)
                pos = _render_into(p.item, item if isinstance(item, dict) else {}, out, spans, pos)
        elif p.kind == "opt":
            sub = record.get(p.field)
            if p.field in record and sub is not None:
                pos = _render_into(p.body, sub if isinstance(sub, dict) else record, out, spans, pos)
        elif p.kind == "oneof":
            sub = record.get(p.field)
            sub = sub if isinstance(sub, dict) else {}
            for arm_name, arm in p.arms or ():     # §5: the record's form key selects the arm
                if arm_name == sub.get("form"):
                    pos = _render_into(arm, sub, out, spans, pos)
                    break
        elif p.kind == "scope":
            start = pos
            pos = _render_into(p.body, record, out, spans, pos)   # transparent wrapper: render its body against the same record
            if p.assert_depth != "deep" or not p.extract:
                spans.append(RenderedSpan(p.field, "scope", start, pos))
        else:
            start = pos
            if getattr(p, "embedded", None) or getattr(p, "volatile", False):
                rendered = ""
            else:
                value = _default_value(template.meta, p.field) if getattr(p, "default", False) else resolve(p, record)
                rendered = str(value)
                out.append(rendered)
                pos += len(rendered)
            spans.append(RenderedSpan(p.field, _span_kind(p), start, pos))
    return pos


def _span_kind(hole) -> str:
    if getattr(hole, "embedded", None):
        return "embedded"
    if getattr(hole, "volatile", False):
        return "volatile"
    if getattr(hole, "default", False):
        return "default"
    if getattr(hole, "derive", None) is not None:
        return "derive"
    return "hole"


def _default_value(meta: dict, field: str) -> str:
    defaults = meta.get("defaults") if isinstance(meta, dict) else None
    if not isinstance(defaults, dict):
        return ""
    value = defaults.get(field, "")
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "" if value is None else str(value)
