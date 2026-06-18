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
    _drift(template, record, drift)
    return AssertResult(status="ok" if not drift else "drift", drift=drift, extracted=record)


def _drift(template: Template, record: dict, drift: list[DriftItem], prefix: str = "") -> None:
    """Drift at every depth: descend opt bodies (when present) and iter items."""
    for hole in template.holes():
        name = prefix + hole.field
        if hole.kind == "var" and hole.stored:
            if not record.get(hole.field):
                drift.append(DriftItem(name, "slot", "slot_absent"))
        elif hole.kind == "iter":
            items = record.get(hole.field) or []
            low = hole.count[0] if hole.count else 1
            if len(items) < low:
                drift.append(DriftItem(name, "iterator", "too_few_items", len(items), low))
            for idx, item in enumerate(items):
                _drift(hole.item, item, drift, f"{name}[{idx}].")
        elif hole.kind == "opt":
            sub = record.get(hole.field)
            if isinstance(sub, dict):            # present optional → its body must hold; absent is fine
                _drift(hole.body, sub, drift, f"{name}.")
