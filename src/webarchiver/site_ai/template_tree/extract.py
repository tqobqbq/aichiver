"""Extract a record from a page by anchor-splitting on the template literals (§4).

Backward reading of the one artifact: the FIXED literals are anchors; whatever
sits between consecutive anchors is a hole's value. Iterators re-split their
block by the item's own anchors; optionals are present iff their lead anchor is
found. Token-native, no DOM, no regex group-name clashes.
"""

from __future__ import annotations

from webarchiver.site_ai.template_tree.model import Template


def extract(template: Template, html: str) -> dict:
    record, _ = _extract(template.parts, html, 0)
    return record


def _extract(parts: list, text: str, pos: int) -> tuple[dict, int]:
    record: dict = {}
    i = 0
    while i < len(parts):
        p = parts[i]
        if isinstance(p, str):
            idx = text.find(p, pos)
            if idx == -1:
                return record, pos          # anchor missing → stop (caller treats as drift/absent)
            pos = idx + len(p)
            i += 1
            continue
        nxt = _next_literal(parts, i + 1)
        if nxt:
            end = text.find(nxt, pos)
            end = len(text) if end == -1 else end
        else:
            end = len(text)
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
        else:
            record[p.field] = chunk.strip()
        pos = end
        i += 1
    return record, pos


def _items(item: Template, block: str) -> list[dict]:
    lead = _first_literal(item.parts)
    out: list[dict] = []
    pos = 0
    while True:
        start = block.find(lead, pos) if lead else pos
        if start == -1:
            break
        rec, newpos = _extract(item.parts, block, start)
        if newpos <= start:
            break
        out.append(rec)
        pos = newpos
    return out


def _next_literal(parts: list, i: int) -> str | None:
    for p in parts[i:]:
        if isinstance(p, str) and p:
            return p
    return None


def _first_literal(parts: list) -> str | None:
    return _next_literal(parts, 0)
