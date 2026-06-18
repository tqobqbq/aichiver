"""Single-pass assert + extract over the canonical page (§4 / §5.2, R7).

The FIXED literals are anchors matched on the canonical (whitespace-folded) form;
whatever sits between consecutive anchors is a hole's value, sliced from the
*original* bytes via the offset map (§4.2). Assertion and extraction are one
traversal: a missing anchor is recorded as drift and resynced past; K consecutive
misses mean the page is not this template (route_mismatch, §3.1). Iterators
re-split their block by the item's own lead anchor; optionals are present iff their
lead anchor is found. No DOM, no regex, no second validation walk.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from webarchiver.site_ai.template_tree import embedded
from webarchiver.site_ai.template_tree.canon import Canon, canon_literal, canonicalize
from webarchiver.site_ai.template_tree.model import Template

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

    def to_json(self) -> dict:
        return {"status": self.status, "drift": [d.to_json() for d in self.drift], "extracted": self.extracted}


def assert_extract(template: Template, html: str) -> AssertResult:
    """The one traversal: match anchors, extract values, report drift — same pass (R7)."""
    canon = canonicalize(html)
    lead = _first_anchor(template.parts)
    if lead and lead not in canon.text:
        return AssertResult("route_mismatch", [DriftItem(template.page_type, "route", "root_anchor_absent")])
    drift: list[DriftItem] = []
    record, _, routed = _extract(template.parts, canon, 0, len(canon.text), drift)
    return AssertResult("route_mismatch" if not routed else _status(drift), drift, record)


def extract(template: Template, html: str) -> dict:
    """Backward reading of the one artifact — just the record."""
    canon = canonicalize(html)
    record, _, _ = _extract(template.parts, canon, 0, len(canon.text), [])
    return record


def _status(drift: list[DriftItem]) -> str:
    kinds = {d.kind for d in drift}
    if "anchor" in kinds or "iterator" in kinds:
        return "drift"                       # structure changed
    if "slot" in kinds:
        return "extract_incomplete"          # structure ok, a required value is missing
    return "ok"


def _extract(parts: list, canon: Canon, pos: int, end: int, drift: list[DriftItem], path: str = ""):
    """Returns (record, end_pos, routed); ``routed`` flips False once K anchors miss in a row."""
    text = canon.text
    record: dict = {}
    miss = 0
    for i, p in enumerate(parts):
        if isinstance(p, str):
            lit = canon_literal(p)
            if not lit:                      # whitespace-only literal asserts nothing (§4.1)
                continue
            idx = text.find(lit, pos, end)
            if idx == -1:
                drift.append(DriftItem(path or "*", "anchor", "anchor_missing", expected=lit[:48]))
                miss += 1
                if miss >= _K_MISS:
                    return record, end, False
                continue                     # first miss already recorded; resync on a later anchor
            miss = 0
            pos = idx + len(lit)
            continue
        if p.opaque:                         # §3.4/R5: skip the whole subtree to its *matching* close
            pos = canon.close_at.get(pos) or _next_anchor(parts, i + 1, text, pos, end)
            continue                         # asserted by its boundary literals; content ignored, not stored
        nb = _next_anchor(parts, i + 1, text, pos, end)
        name = path + p.field
        if p.kind == "iter":
            items = _items(p.item, canon, pos, nb, drift, name)
            record[p.field] = items
            low = p.count[0] if p.count else 1
            if len(items) < low:
                drift.append(DriftItem(name, "iterator", "too_few_items", len(items), low))
        elif p.kind == "opt":
            lead = _first_anchor(p.body.parts)
            if lead and text.find(lead, pos, nb) != -1:
                sub, _, _ = _extract(p.body.parts, canon, pos, nb, drift, name + ".")
                record[p.field] = sub or None
            else:
                record[p.field] = None
        elif p.content_kind == "rich_html":
            chunk = canon.raw(pos, nb)
            record[p.field] = chunk
            if p.embedded:                   # §8: fold embedded JSON data into the record
                obj = embedded.parse_named(p.embedded, chunk)
                if obj is not None:
                    for jpath, val in embedded.flatten(obj):
                        record[f"{p.field}.{jpath}"] = val
            if p.stored and not chunk.strip():
                drift.append(DriftItem(name, "slot", "slot_absent"))
        else:
            value = canon.raw(pos, nb).strip()
            record[p.field] = value
            if p.stored and not value:
                drift.append(DriftItem(name, "slot", "slot_absent"))
        pos = nb
    return record, pos, True


def _items(item: Template, canon: Canon, start: int, end: int, drift: list[DriftItem], base: str) -> list[dict]:
    lead = _first_anchor(item.parts)
    if not lead:                             # unanchored item: cannot split safely (§4.4)
        return []
    text = canon.text
    out: list[dict] = []
    pos = start
    while True:
        idx = text.find(lead, pos, end)
        if idx == -1:
            break
        rec, newpos, _ = _extract(item.parts, canon, idx, end, drift, f"{base}[{len(out)}].")
        if newpos <= idx:
            break
        out.append(rec)
        pos = newpos
    return out


def _next_anchor(parts: list, start: int, text: str, pos: int, end: int) -> int:
    """Canonical index of the first subsequent present literal — the hole's right boundary."""
    for p in parts[start:]:
        if isinstance(p, str):
            lit = canon_literal(p)
            if lit:
                idx = text.find(lit, pos, end)
                if idx != -1:
                    return idx
    return end


def _first_anchor(parts: list) -> str | None:
    for p in parts:
        if isinstance(p, str):
            lit = canon_literal(p)
            if lit:
                return lit
    return None
