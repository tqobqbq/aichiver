"""LLM-callable surface for the codec engine (§7.2).

``induce_page_codec`` returns the codec.html artifact plus a per-hole region digest
(field, kind, presence, sample values) for the model to read and edit; ``assert_codec``
eats an edited codec.html and reports drift against one page — the agent's edit→check
loop; ``render_codec_preview`` gives a readable render of the artifact. Pure functions
over samples; DB/storage plumbing stays in site_ai.tools.
"""

from __future__ import annotations

from collections import Counter

from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.lex import Tok, tokenize
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.render import render


def induce_page_codec(samples: list[dict], *, page_type: str | None = None) -> dict:
    """Induce templates and return the codec.html artifact + a region digest the LLM edits (§7.2)."""
    templates = induce(samples)
    if not templates:
        return {"status": "no_template", "reason": "no_parseable_samples", "sample_count": len(samples)}
    chosen = next((t for t in templates if t.page_type == page_type), templates[0])
    return {
        "status": "ok",
        "page_type_count": len(templates),
        "codec_html": to_codec_html(chosen),
        "region_digest": _region_digest(chosen),
        "samples_used": chosen.sample_count,
    }


def assert_codec(codec_html: str, html: str) -> dict:
    """Self-check an edited codec.html artifact against one page (§7.2): the agent's edit→check loop.
    Eats the *artifact* (not re-induced samples), so it validates exactly what the agent authored."""
    return assert_extract(compile_codec_html(codec_html), html).to_json()


def render_codec_preview(codec_html: str, record: dict | None = None) -> dict:
    """Render a codec artifact with supplied or sample/default values for human/LLM review (§7.2)."""
    plan = compile_codec_html(codec_html)
    preview_record = dict(record or _sample_record(plan.template))
    return {
        "status": "ok",
        "html": render(plan, preview_record),
        "record": preview_record,
        "template_digest": plan.digest,
        "field_count": len(list(plan.walk_holes())),
    }


def _region_digest(t: Template) -> list[dict]:
    """One row per hole — stable address, kind, role hint, sample values, count — the LLM's view (§7.2)."""
    return _fields(t, (), _AddressCursor(), "")


def _fields(t: Template, path: tuple[str, ...], cursor: "_AddressCursor", base_address: str) -> list[dict]:
    out: list[dict] = []
    for part in t.parts:
        if isinstance(part, str):
            cursor.feed(part)
            continue
        h = part
        address = _address(base_address, cursor.current(), f"{h.kind}:{h.field}")
        out.append(_field(h, address=address, address_parts=cursor.current_parts(), path=(*path, h.field)))
    return out


class _AddressCursor:
    """Small structural address builder for the LLM digest.

    It consumes only literal HTML already present in the codec, so it is stable under
    field renames and item count changes. Segments are tag key + same-key sibling
    ordinal inside the current parent, matching the §7.2 durable address intent.
    """

    def __init__(self) -> None:
        self._stack: list[tuple[str, str, dict]] = []
        self._siblings: list[Counter[str]] = [Counter()]

    def feed(self, html: str) -> None:
        for tok in tokenize(html):
            if tok.kind == "open":
                segment, part = self._next_segment(tok)
                self._stack.append((tok.name, segment, part))
                self._siblings.append(Counter())
            elif tok.kind == "void":
                self._next_segment(tok)
            elif tok.kind == "close":
                self._close(tok.name)

    def current(self) -> str:
        return "/".join(segment for _, segment, _part in self._stack) or "document"

    def current_parts(self) -> list[dict]:
        return [dict(part) for _name, _segment, part in self._stack]

    def _next_segment(self, tok: Tok) -> tuple[str, dict]:
        key = tok.name + ("." + ".".join(tok.classes) if tok.classes else "")
        self._siblings[-1][key] += 1
        ordinal = self._siblings[-1][key]
        return f"{key}:{ordinal}", {
            "tag": tok.name,
            "classes": list(tok.classes),
            "sibling_index": ordinal,
            "key": key,
        }

    def _close(self, name: str) -> None:
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == name:
                del self._stack[index:]
                del self._siblings[index + 1:]
                return


def _address(base: str, scope: str, marker: str) -> str:
    prefix = "/".join(part for part in (base, scope) if part)
    return f"{prefix}#{marker}"


def _field(h: Hole, *, address: str, address_parts: list[dict], path: tuple[str, ...]) -> dict:
    out: dict = {
        "address": address,
        "address_parts": address_parts,
        "field": h.field,
        "field_path": ".".join(path),
        "kind": h.kind,
        "role": _role_hint(h),
        "presence": round(h.presence, 3),
        "assert_depth": h.assert_depth,
        "extract": h.extract,
    }
    if h.kind == "var":
        out["content_kind"] = h.content_kind
        if h.samples:
            out["samples"] = list(h.samples[:3])          # data-forward LLM view
    if h.volatile:
        out["volatile"] = True
    if h.opaque:
        out["opaque"] = True
    if h.embedded:
        out["embedded"] = h.embedded
    if h.embedded_align:
        data_paths = list(h.embedded_align.get("data_paths", ()))
        constant_paths = sorted(h.embedded_align.get("constant", {}).keys())
        decode_paths = list(h.embedded_align.get("decode", ()))
        out["json_paths"] = {
            "data": data_paths,
            "constant": constant_paths,
            "decode": decode_paths,
            "tree": _json_path_tree(data_paths=data_paths, constant_paths=constant_paths, decode_paths=decode_paths),
        }
    if h.count is not None:
        out["count"] = {
            "observed_min": h.count[0],
            "observed_median": h.count[1],
            "observed_max": h.count[2],
            "min": h.min_count if h.min_count is not None else h.count[0],
            "max": h.max_count,
        }
    if h.item is not None:
        out["item_fields"] = _fields(h.item, (*path, "item"), _AddressCursor(), address + "/item")
    if h.body is not None:
        out["body_fields"] = _fields(h.body, (*path, "body"), _AddressCursor(), address + "/body")
    return out


def _role_hint(h: Hole) -> str:
    field = h.field.lower()
    if h.kind == "iter":
        return "repeated_group"
    if h.kind == "opt":
        return "optional_region"
    if h.kind == "scope":
        return "assert_scope"
    if h.embedded:
        return "json_carrier"
    if h.volatile:
        return "volatile"
    if h.opaque:
        return "opaque"
    if h.derive is not None:
        return "derived_assert"
    if field in {"title", "h1"} or "title" in field:
        return "title"
    if "price" in field or "amount" in field:
        return "price"
    if "url" in field or "href" in field or "link" in field:
        return "url"
    if "img" in field or "image" in field or "src" in field:
        return "image"
    if h.content_kind == "rich_html":
        return "rich_text"
    return "value"


def _json_path_tree(*, data_paths: list[str], constant_paths: list[str], decode_paths: list[str]) -> dict:
    root: dict = {}
    for path in data_paths:
        _json_tree_add(root, path, "data")
    for path in constant_paths:
        _json_tree_add(root, path, "constant")
    for path in decode_paths:
        _json_tree_add(root, path, "decode")
    return root


def _json_tree_add(root: dict, path: str, role: str) -> None:
    cur = root
    for part in _json_path_parts(path):
        cur = cur.setdefault(part, {})
    roles = cur.setdefault("_roles", [])
    if role not in roles:
        roles.append(role)


def _json_path_parts(path: str) -> list[str]:
    out: list[str] = []
    for segment in str(path).replace("~", ".~.").split("."):
        segment = segment.strip()
        if not segment:
            continue
        while "[" in segment:
            head, rest = segment.split("[", 1)
            if head:
                out.append(head)
            index, tail = rest.split("]", 1)
            out.append(f"[{index}]")
            segment = tail.lstrip(".")
        if segment:
            out.append(segment)
    return out


def _sample_record(t: Template) -> dict:
    record: dict[str, object] = {}
    for h in t.holes():
        if h.kind == "iter":
            record[h.field] = [_sample_record(h.item)] if h.item is not None else []
        elif h.kind == "opt":
            record[h.field] = _sample_record(h.body) if h.body is not None else {}
        elif h.kind == "scope":
            record.update(_sample_record(h.body) if h.body is not None else {})
        elif h.stored and not h.opaque:
            record[h.field] = h.samples[0] if h.samples else _sample_value(h)
    return record


def _sample_value(h: Hole) -> str:
    if h.volatile:
        return ""
    if h.content_kind == "rich_html":
        return ""
    return h.field
