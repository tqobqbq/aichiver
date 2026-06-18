"""Appendable registry for embedded structured data in <script> bodies (§8).

Detect + parse known carriers (JSON-LD, __NEXT_DATA__, init-state, generic JSON),
then ``align`` the parsed objects across pages the same way HTML is diffed:
constant leaves are template, varying leaves are data fields. Add a new carrier
by appending one ``Handler`` — the core never changes.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable

from webarchiver.site_ai.template_tree.lex import Tok


@dataclass(frozen=True)
class Handler:
    name: str
    detect: Callable[[Tok], bool]
    parse: Callable[[str], object]


def _json_text(body: str):
    try:
        return json.loads(body.strip())
    except Exception:
        return None


def _assigned_json(body: str):
    m = re.search(r"=\s*(\{.*\}|\[.*\])\s*;?\s*$", body.strip(), re.S)
    return _json_text(m.group(1)) if m else None


def _attr(tok: Tok, name: str) -> str:
    return tok.attr_map.get(name, "")


# Ordered; first match wins. Append new carriers here — nothing else changes.
HANDLERS: list[Handler] = [
    Handler("ld+json", lambda t: t.name == "script" and "ld+json" in _attr(t, "type"), _json_text),
    Handler("__NEXT_DATA__", lambda t: t.name == "script" and _attr(t, "id") == "__NEXT_DATA__", _json_text),
    Handler("init-state", lambda t: t.name == "script" and "application/json" in _attr(t, "type"), _json_text),
    Handler("generic-json", lambda t: t.name == "script" and not _attr(t, "src"), _assigned_json),
]


def match(tok: Tok) -> Handler | None:
    return next((h for h in HANDLERS if h.detect(tok)), None)


def parse(tok: Tok, body: str) -> tuple[str, object] | None:
    h = match(tok)
    if h is None:
        return None
    obj = h.parse(body)
    return (h.name, obj) if obj is not None else None


def parse_named(name: str, body: str) -> object | None:
    h = next((h for h in HANDLERS if h.name == name), None)
    return h.parse(body) if h else None


def flatten(obj) -> list[tuple[str, object]]:
    """Leaf (json-path, value) pairs — the embedded data fields folded into a record."""
    return list(_flatten(obj))


def align(objs: list[object]) -> dict:
    """JSON analog of the HTML diff: which leaf paths vary (data) vs are constant."""
    leaves = [dict(_flatten(o)) for o in objs]
    paths = {p for d in leaves for p in d}
    varying, constant = [], {}
    for p in sorted(paths):
        vals = [d.get(p) for d in leaves]
        if len({json.dumps(v, sort_keys=True) for v in vals}) > 1:
            varying.append(p)
        elif all(p in d for d in leaves):
            constant[p] = vals[0]
    return {"data_paths": varying, "constant": constant}


def _flatten(obj, prefix: str = "", depth: int = 0):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _flatten(v, f"{prefix}.{k}" if prefix else str(k), depth)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _flatten(v, f"{prefix}[{i}]", depth)
    elif isinstance(obj, str) and depth < 2 and obj[:1] in "{[":   # double-encoded JSON: decode chain, ≤2 (§2)
        inner = _json_text(obj)
        if isinstance(inner, (dict, list)):
            yield from _flatten(inner, f"{prefix}~", depth + 1)    # '~' marks a decode boundary in the path
        else:
            yield prefix, obj
    else:
        yield prefix, obj
