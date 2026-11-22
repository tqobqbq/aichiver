"""Render a record back into HTML by filling the template's holes (§5).

Forward reading of the one artifact: literals emit verbatim, holes take their
value from the record (derived holes are computed here, §9). This layer is
byte-faithful: public-view sanitization belongs at the service boundary.
"""

from __future__ import annotations

from site_package_sdk.template_tree.model import default_value

from dataclasses import dataclass
from site_package_sdk.template_tree.model import Template
from site_package_sdk.template_tree.plan import Plan, RenderStep, compile_template


@dataclass(frozen=True, slots=True)
class RenderedSpan:
    field: str
    kind: str
    start: int
    end: int


def render(template: Template | Plan, record: dict) -> str:
    plan = template if isinstance(template, Plan) else compile_template(template)
    out: list[str] = []
    _render_plan_into(plan, plan.render_ops, record or {}, out, None, 0)
    return "".join(out)


def render_with_spans(template: Template | Plan, record: dict) -> tuple[str, list[RenderedSpan]]:
    plan = template if isinstance(template, Plan) else compile_template(template)
    out: list[str] = []
    spans: list[RenderedSpan] = []
    _render_plan_into(plan, plan.render_ops, record or {}, out, spans, 0)
    return "".join(out), spans


def _render_plan_into(plan: Plan, ops: tuple[RenderStep, ...], record: dict, out: list[str], spans: list[RenderedSpan] | None, pos: int) -> int:
    for step in ops:
        if step.kind == "literal":
            out.append(step.value)
            pos += len(step.value)
            continue
        if step.kind == "opaque":
            if spans is not None:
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
            stores = step.assert_depth == "deep" and step.extract
            pos = _render_plan_into(plan, step.child, record if stores else {}, out, spans, pos)
            if spans is not None and not stores:
                spans.append(RenderedSpan(step.field, "scope", start, pos))
        elif step.kind == "field":
            start = pos
            if step.span_kind in {"embedded", "volatile"}:
                value = ""
            else:
                derive_plan = plan.derives_by_hole.get(step.hole_id)
                if step.span_kind == "default":
                    value = default_value(plan.meta, step.field)
                else:
                    value = derive_plan.evaluate(record) if derive_plan is not None else str(record.get(step.field, ""))
                out.append(value)
                pos += len(value)
            if spans is not None:
                spans.append(RenderedSpan(step.field, step.span_kind, start, pos))
    return pos
