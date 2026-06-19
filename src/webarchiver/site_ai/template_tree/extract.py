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
from webarchiver.site_ai.template_tree.derive import matches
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
    if routed:
        _check_relations(template.meta, record, drift)
    return AssertResult("route_mismatch" if not routed else _status(drift), drift, record)


def extract(template: Template, html: str) -> dict:
    """Backward reading of the one artifact — just the record."""
    canon = canonicalize(html)
    record, _, _ = _extract(template.parts, canon, 0, len(canon.text), [])
    return record


def _status(drift: list[DriftItem]) -> str:
    kinds = {d.kind for d in drift}
    if kinds & {"anchor", "iterator", "json", "equal", "route"}:
        return "drift"                       # structure / invariant-JSON / cross-field relation changed
    if "slot" in kinds:
        return "extract_incomplete"          # structure ok, a required value is missing
    return "ok"


def _check_relations(meta: dict, record: dict, drift: list[DriftItem]) -> None:
    """Cross-field relation asserts (§3.3b): the LLM declares two extracted values must be equal."""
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


def _fold_embedded(p, obj, record: dict, drift: list[DriftItem], name: str) -> None:
    """Assert the carrier's constant JSON paths and project only its variable paths (§4.3).
    Double-encoded leaves (align's ``decode`` set) are decoded one more level (§2)."""
    align = p.embedded_align
    decode = frozenset(align.get("decode", ())) if align else frozenset()
    leaves = dict(embedded.flatten(obj, decode))
    if not align:                            # no induced split → fold everything (back-compat)
        for path, val in leaves.items():
            record[f"{p.field}.{path}"] = val
        return
    for path, expected in align.get("constant", {}).items():
        if leaves.get(path) != expected:     # an invariant JSON value changed → drift, not silent
            drift.append(DriftItem(f"{name}.{path}", "json", "json_path_changed", leaves.get(path), expected))
    for path in align.get("data_paths", ()):
        if path in leaves:                   # projection: only the variable paths enter the record
            record[f"{p.field}.{path}"] = leaves[path]


def _extract(parts: list, canon: Canon, pos: int, end: int, drift: list[DriftItem], path: str = "", mode=None):
    """Returns (record, end_pos, routed); ``routed`` flips False once K anchors miss in a row.

    ``mode`` (set by an enclosing scope, §3.4): None = normal; "no_assert" = assert tag literals
    but don't require values (structure tier); "no_store" = assert structure but don't keep values
    (extract=false tier)."""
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
            pos = canon.close_at[pos] if pos in canon.close_at else _next_anchor(parts, i + 1, text, pos, end)
            continue                         # asserted by its boundary literals; content ignored, not stored
        nb = _next_anchor(parts, i + 1, text, pos, end)
        name = path + p.field
        if p.kind == "scope":               # §3.4 R5 ladder: structure | none | self | extract=false
            lead = _first_anchor(p.body.parts)
            if p.assert_depth == "none":
                if not lead or text.find(lead, pos, nb) == -1:
                    pos = nb
                    continue                 # optional & absent → fine, no drift
            if p.assert_depth == "self":     # assert the boundary node exists; ignore everything inside
                if lead and text.find(lead, pos, nb) == -1:
                    drift.append(DriftItem(name, "anchor", "anchor_missing", expected=lead[:48]))
                pos = nb
                continue
            submode = "no_store" if not p.extract else ("no_assert" if p.assert_depth == "structure" else mode)
            sub, _, _ = _extract(p.body.parts, canon, pos, nb, drift, name + ".", submode)
            if submode != "no_store":
                record.update(sub)           # scope is transparent: inner values merge into the parent record
        elif p.kind == "iter":
            items = _items(p.item, canon, pos, nb, drift, name, mode)
            record[p.field] = items
            low = p.count[0] if p.count else 1
            if mode is None and len(items) < low:
                drift.append(DriftItem(name, "iterator", "too_few_items", len(items), low))
        elif p.kind == "opt":
            lead = _first_anchor(p.body.parts)
            if lead and text.find(lead, pos, nb) != -1:
                sub, _, _ = _extract(p.body.parts, canon, pos, nb, drift, name + ".", mode)
                if mode != "no_store":
                    record[p.field] = sub or None
            elif mode != "no_store":
                record[p.field] = None
        elif p.content_kind == "rich_html":
            chunk = canon.raw(pos, nb)
            if mode != "no_store":
                record[p.field] = chunk
                if p.embedded:               # §4.3/§8: structured JSON carrier
                    obj = embedded.parse_named(p.embedded, chunk)
                    if obj is not None:
                        _fold_embedded(p, obj, record, drift, name)
            if mode is None and p.stored and not chunk.strip():
                drift.append(DriftItem(name, "slot", "slot_absent"))
        else:
            value = canon.raw(pos, nb).strip()
            if mode != "no_store":
                record[p.field] = value
            if mode is None and p.stored and not value:
                drift.append(DriftItem(name, "slot", "slot_absent"))
        pos = nb
    return record, pos, True


def _items(item: Template, canon: Canon, start: int, end: int, drift: list[DriftItem], base: str, mode=None) -> list[dict]:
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
        nxt = text.find(lead, idx + len(lead), end)   # bound this item by the NEXT item's lead, not the block end
        item_end = nxt if nxt != -1 else end
        rec, _, _ = _extract(item.parts, canon, idx, item_end, drift, f"{base}[{len(out)}].", mode)
        out.append(rec)
        if nxt == -1:
            break
        pos = nxt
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
