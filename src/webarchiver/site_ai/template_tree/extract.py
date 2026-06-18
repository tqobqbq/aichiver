"""Extract a record from a page by anchor-splitting on the template literals (§4).

Backward reading of the one artifact: the FIXED literals are anchors; whatever
sits between consecutive anchors is a hole's value. A missing anchor resyncs on
the next findable one (so an absent optional doesn't derail the rest). Iterators
re-split their block by the item's own anchors; optionals are present iff their
lead anchor is found. Token-native, no DOM, no regex group-name clashes.
"""

from __future__ import annotations

from webarchiver.site_ai.template_tree import embedded
from webarchiver.site_ai.template_tree.model import Template


def extract(template: Template, html: str) -> dict:
    record, _ = _extract(template.parts, html, 0)
    return record


def _extract(parts: list, text: str, pos: int) -> tuple[dict, int]:
    record: dict = {}
    for i, p in enumerate(parts):
        if isinstance(p, str):
            idx = text.find(p, pos)
            if idx != -1:                       # missing anchor → skip, resync on a later one
                pos = idx + len(p)
            continue
        end = _next_anchor(parts, i + 1, text, pos)
        chunk = text[pos:end]
        if p.kind == "iter":
            record[p.field] = _items(p.item, chunk)
        elif p.kind == "opt":
            lead = _first_literal(p.body.parts)
            if lead and lead in chunk:
                sub, _ = _extract(p.body.parts, chunk, 0)
                record[p.field] = sub or None
            else:
                record[p.field] = None
        elif p.content_kind == "rich_html":
            record[p.field] = chunk
            if p.embedded:                       # §8: fold embedded JSON data into the record
                obj = embedded.parse_named(p.embedded, chunk)
                if obj is not None:
                    for path, val in embedded.flatten(obj):
                        record[f"{p.field}.{path}"] = val
        else:
            record[p.field] = chunk.strip()
        pos = end
    return record, pos


def _items(item: Template, block: str) -> list[dict]:
    lead = _first_literal(item.parts)
    if not lead:                                # unanchored item: cannot split safely (§4.4)
        return []
    out: list[dict] = []
    pos = 0
    while True:
        start = block.find(lead, pos)
        if start == -1:
            break
        rec, newpos = _extract(item.parts, block, start)
        if newpos <= start:
            break
        out.append(rec)
        pos = newpos
    return out


def _next_anchor(parts: list, start: int, text: str, pos: int) -> int:
    """Index of the first subsequent literal that is actually present (resync point)."""
    for p in parts[start:]:
        if isinstance(p, str) and p:
            idx = text.find(p, pos)
            if idx != -1:
                return idx
    return len(text)


def _first_literal(parts: list) -> str | None:
    return next((p for p in parts if isinstance(p, str) and p), None)
