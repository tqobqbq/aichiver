"""Drift contract over the wrapper template (§4 / §12).

A page is aligned to the template by anchor-split extraction; divergence is
reported per field. The template doubles as the contract: same artifact, drift
reading. Extraction values come back for free in ``AssertResult.extracted``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from webarchiver.site_ai.template_tree.extract import extract, _first_literal
from webarchiver.site_ai.template_tree.model import Template

LOW_CONFIDENCE = 0.6


@dataclass(slots=True)
class DriftItem:
    field: str
    kind: str
    reason: str
    observed: object = None
    expected: object = None

    def to_json(self) -> dict:
        return {"field": self.field, "kind": self.kind, "reason": self.reason,
                "observed": self.observed, "expected": self.expected}


@dataclass(slots=True)
class AssertResult:
    status: str                       # ok | drift | route_mismatch | low_confidence
    drift: list[DriftItem] = field(default_factory=list)
    extracted: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {"status": self.status, "drift": [d.to_json() for d in self.drift], "extracted": self.extracted}


def assert_page(template: Template, html: str) -> AssertResult:
    if template.confidence < LOW_CONFIDENCE:
        return AssertResult(status="low_confidence")
    lead = _first_literal(template.parts)
    if lead and lead not in html:
        return AssertResult(status="route_mismatch",
                            drift=[DriftItem(template.page_type, "route", "root_anchor_absent")])
    record = extract(template, html)
    drift: list[DriftItem] = []
    for hole in template.holes():
        if hole.kind == "var" and hole.stored:
            value = record.get(hole.field)
            if not value:
                drift.append(DriftItem(hole.field, "slot", "slot_absent"))
        elif hole.kind == "iter":
            items = record.get(hole.field) or []
            low = hole.count[0] if hole.count else 1
            if len(items) < low:
                drift.append(DriftItem(hole.field, "iterator", "too_few_items", len(items), low))
    return AssertResult(status="ok" if not drift else "drift", drift=drift, extracted=record)
