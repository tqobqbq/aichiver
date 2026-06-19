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
        # numbers come back as their ORIGINAL token (1.0 vs 1 vs 1e3 preserved) — faithful projection (§4.3)
        return json.loads(body.strip(), parse_int=str, parse_float=str)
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


def flatten(obj, decode_paths: frozenset[str] = frozenset()) -> list[tuple[str, object]]:
    """Leaf (json-path, value) pairs. ``decode_paths`` are string leaves known (from the
    cross-sample align gate) to be double-encoded JSON — they are decoded one more level and
    their inner leaves folded under a ``~`` boundary (§2 decode chain, ≤2)."""
    return list(_flatten_decoding(obj, decode_paths))


_MISSING = object()


def _looks_json(v: object) -> bool:
    return isinstance(v, str) and v[:1] in "{["


def align(objs: list[object]) -> dict:
    """JSON analog of the HTML diff: which leaf paths vary (data) vs are constant.

    A path present in some samples but not all is a (optional) data path, never silently
    dropped; JSON null is distinguished from absence via a sentinel. A string leaf that
    parses as JSON in EVERY sample is a double-encoded carrier (gated cross-sample, so a
    value that is merely *sometimes* JSON-shaped is not decoded): it is decoded one level
    and aligned recursively, its inner paths reported under ``<path>~<inner>``.
    """
    leaves = [dict(_flatten(o)) for o in objs]
    paths = {p for d in leaves for p in d}
    varying, constant, decode = [], {}, []
    for p in sorted(paths):
        vals = [d.get(p, _MISSING) for d in leaves]
        present = [v for v in vals if v is not _MISSING]
        if len(present) == len(objs) and present and all(_looks_json(v) for v in present):
            inner = [_json_text(v) for v in present]
            if all(isinstance(o, (dict, list)) for o in inner):     # consistently double-encoded → decode chain
                sub = align(inner)
                decode.append(p)
                varying += [f"{p}~{ip}" for ip in sub["data_paths"]]
                constant.update({f"{p}~{ip}": v for ip, v in sub["constant"].items()})
                continue
        if any(v is _MISSING for v in vals):
            varying.append(p)                                # present in some-but-not-all → optional data path
        elif len({json.dumps(v, sort_keys=True) for v in vals}) > 1:
            varying.append(p)
        else:
            constant[p] = vals[0]
    return {"data_paths": varying, "constant": constant, "decode": decode}


def _flatten_decoding(obj, decode_paths: frozenset[str], depth: int = 0):
    for p, v in _flatten(obj):
        if depth < 2 and p in decode_paths and isinstance(v, str):
            inner = _json_text(v)
            if isinstance(inner, (dict, list)):
                yield from ((f"{p}~{ip}", iv) for ip, iv in _flatten_decoding(inner, decode_paths, depth + 1))
                continue
        yield p, v


def _flatten(obj, prefix: str = ""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _flatten(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _flatten(v, f"{prefix}[{i}]")
    else:
        yield prefix, obj
