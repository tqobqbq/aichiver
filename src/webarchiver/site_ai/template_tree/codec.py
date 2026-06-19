"""codec.html — the single annotated-HTML serialization of a Template (§1, R6).

A codec.html file is the page skeleton itself: FIXED literals are the page's own
bytes, holes are ``{{field}}`` / ``{{{rich}}}`` / ``{{#each}}`` / ``{{#if}}`` /
``{{@volatile:name}}`` markers, and an inert ``<script type="application/
webarchiver+codec">`` config block carries the dissolved contract plus the
per-hole metadata that is not implied by the marker (count, presence, derive,
embedded handler, field_assert). ``to_codec_html``/``from_codec_html`` round-trip
a Template losslessly (``from_codec_html(to_codec_html(t)).to_dict() == t.to_dict()``).
A literal ``{{`` in site content is escaped ``\\{{`` so it is never read as a hole.
"""

from __future__ import annotations

import json
import re

from webarchiver.site_ai.template_tree.lex import tokenize
from webarchiver.site_ai.template_tree.model import Hole, Template

_CONFIG_OPEN = '<script type="application/webarchiver+codec">'
_CONFIG_RE = re.compile(re.escape(_CONFIG_OPEN) + r"\n(.*?)\n</script>\n", re.S)
_SAFE_FIELD = re.compile(r"[A-Za-z0-9_.\-]+\Z")   # hole field = a frozen record key; must be marker-safe


# --------------------------------------------------------------------------- #
# Template → codec.html
# --------------------------------------------------------------------------- #
def to_codec_html(t: Template) -> str:
    holes: dict[str, dict] = {}
    body = _emit(t, holes, "")
    config = {
        "codec_version": 1,
        "page_type": t.page_type,
        "sample_count": t.sample_count,
        "confidence": round(t.confidence, 3),
        "url_patterns": list(t.url_patterns),
        "meta": t.meta,
        "holes": holes,
    }
    cfg = json.dumps(config, ensure_ascii=False, indent=1).replace("</", "<\\/")   # never close the script early
    return f"{_CONFIG_OPEN}\n{cfg}\n</script>\n{body}"


def _emit(t: Template, holes: dict, path: str) -> str:
    out: list[str] = []
    for p in t.parts:
        if isinstance(p, str):
            out.append(p.replace("\\", "\\\\").replace("{{", "\\{{"))   # injective: escape backslash then brace
            continue
        if not _SAFE_FIELD.match(p.field):
            raise ValueError(f"codec.html: unsafe hole field name {p.field!r} (must be a [A-Za-z0-9_.-] token)")
        hp = f"{path}/{p.field}" if path else p.field
        _record(holes, hp, p)
        if p.kind == "iter":
            out.append("{{#each %s}}%s{{/each}}" % (p.field, _emit(p.item, holes, hp)))
        elif p.kind == "opt":
            out.append("{{#if %s}}%s{{/if}}" % (p.field, _emit(p.body, holes, hp)))
        elif p.kind == "scope":
            out.append(_inject_data_wa(_emit(p.body, holes, path), p.assert_depth, p.extract))
        elif p.opaque:
            out.append("{{@opaque:%s}}" % p.field)
        elif p.volatile:
            out.append("{{@volatile:%s}}" % p.field)
        elif p.content_kind == "rich_html":
            out.append("{{{%s}}}" % p.field)
        else:
            out.append("{{%s}}" % p.field)
    return "".join(out)


def _record(holes: dict, path: str, h: Hole) -> None:
    """Per-hole metadata not implied by the marker (kind/content_kind/volatile are)."""
    meta: dict = {}
    if h.presence != 1.0:
        meta["presence"] = round(h.presence, 3)
    if h.count is not None:
        meta["count"] = list(h.count)
    if h.derive is not None:
        meta["derive"] = h.derive
    if h.embedded:
        meta["embedded"] = h.embedded
    if h.embedded_align:
        meta["embedded_align"] = h.embedded_align
    if h.field_assert:
        meta["field_assert"] = h.field_assert
    if meta:
        holes[path] = meta


# --------------------------------------------------------------------------- #
# codec.html → Template
# --------------------------------------------------------------------------- #
def from_codec_html(s: str) -> Template:
    m = _CONFIG_RE.search(s)
    if not m:
        raise ValueError("codec.html: missing webarchiver+codec config block")
    config = json.loads(m.group(1).replace("<\\/", "</"))
    holes = config.get("holes", {})
    parts = _build(_scan(_expand_data_wa_scopes(s[m.end():])), holes, "")
    return Template(
        parts=parts,
        page_type=config.get("page_type", "type-0"),
        sample_count=int(config.get("sample_count", 0)),
        confidence=float(config.get("confidence", 0.0)),
        url_patterns=tuple(config.get("url_patterns", ())),
        meta=dict(config.get("meta") or {}),
    )


_DATA_WA_ATTR = re.compile(r'\s+data-wa--(assert-depth|extract)\s*=\s*"([^"]*)"')


def _scope_key(open_raw: str) -> str | None:
    """The §3.4 scope spec encoded by a tag's data-wa-- control attrs, or None if it carries none."""
    depth, noextract = None, False
    for m in _DATA_WA_ATTR.finditer(open_raw):
        if m.group(1) == "assert-depth":
            depth = m.group(2)
        elif m.group(1) == "extract" and m.group(2) == "false":
            noextract = True
    if depth is None and not noextract:
        return None
    return (depth or "deep") + (":noextract" if noextract else "")


def _expand_data_wa_scopes(body: str) -> str:
    """Rewrite tags carrying data-wa-- control attrs into internal {{#scope ...}}…{{/scope}}
    blocks (the authoring surface is the node attribute; the block marker is internal). The
    matching close is found by a tag-name depth walk so nested same-tag children are handled."""
    toks = tokenize(body)
    stack: list[tuple[str, int]] = []
    scoped: dict[int, tuple[str, int]] = {}        # open idx → (scope key, close idx)
    pending: dict[int, str] = {}
    for i, t in enumerate(toks):
        if t.kind == "open":
            stack.append((t.name, i))
            key = _scope_key(t.raw)
            if key is not None:
                pending[i] = key
        elif t.kind == "close":
            for k in range(len(stack) - 1, -1, -1):
                if stack[k][0] == t.name:
                    oi = stack[k][1]
                    if oi in pending:
                        scoped[oi] = (pending.pop(oi), i)
                    del stack[k:]
                    break
    if not scoped:
        return body
    close_to_open = {ci: oi for oi, (_, ci) in scoped.items()}
    out: list[str] = []
    for i, t in enumerate(toks):
        if i in scoped:
            out.append("{{#scope %s}}" % scoped[i][0])
            out.append(_DATA_WA_ATTR.sub("", t.raw))
        elif i in close_to_open:
            out.append(t.raw)
            out.append("{{/scope}}")
        else:
            out.append(t.raw)
    return "".join(out)


def _inject_data_wa(inner: str, assert_depth: str, extract: bool) -> str:
    """Re-attach data-wa-- control attrs to a scope body's opening tag (inverse of expand)."""
    attrs = ""
    if assert_depth != "deep":
        attrs += f' data-wa--assert-depth="{assert_depth}"'
    if not extract:
        attrs += ' data-wa--extract="false"'
    if not attrs:
        return inner
    i = inner.find(">")
    return inner[:i] + attrs + inner[i:] if i != -1 else inner


def _scan(body: str) -> list[tuple[str, str]]:
    """Body → ('lit', text) | ('rich', field) | ('mark', inner) tokens."""
    toks: list[tuple[str, str]] = []
    buf: list[str] = []
    i, n = 0, len(body)

    def flush() -> None:
        if buf:
            toks.append(("lit", "".join(buf)))
            buf.clear()

    while i < n:
        if body.startswith("\\\\", i):               # escaped backslash → literal backslash
            buf.append("\\")
            i += 2
        elif body.startswith("\\{{", i):             # escaped braces → literal {{
            buf.append("{{")
            i += 3
        elif body.startswith("{{{", i):
            j = body.find("}}}", i + 3)
            if j == -1:
                raise ValueError(f"codec.html: unterminated {{{{{{ marker at offset {i}")
            flush()
            toks.append(("rich", body[i + 3:j].strip()))
            i = j + 3
        elif body.startswith("{{", i):
            j = body.find("}}", i + 2)
            if j == -1:
                raise ValueError(f"codec.html: unterminated {{{{ marker at offset {i}")
            flush()
            toks.append(("mark", body[i + 2:j].strip()))
            i = j + 2
        else:
            buf.append(body[i])
            i += 1
    flush()
    return toks


def _build(toks: list[tuple[str, str]], holes: dict, path: str) -> list:
    root: list = []
    stack: list[list] = [root]                       # current parts list
    ctx: list[str] = [path]                          # current path prefix

    def hp(field: str) -> str:
        return f"{ctx[-1]}/{field}" if ctx[-1] else field

    for typ, val in toks:
        cur = stack[-1]
        if typ == "lit":
            cur.append(val)
        elif typ == "rich":
            cur.append(_hole(val, holes, hp(val), content_kind="rich_html"))
        elif val.startswith("#each "):
            field = val[6:].strip()
            item_parts: list = []
            h = _hole(field, holes, hp(field), kind="iter", item=Template(parts=item_parts))
            cur.append(h)
            stack.append(item_parts)
            ctx.append(hp(field))
        elif val.startswith("#if "):
            field = val[4:].strip()
            body_parts: list = []
            h = _hole(field, holes, hp(field), kind="opt", body=Template(parts=body_parts))
            cur.append(h)
            stack.append(body_parts)
            ctx.append(hp(field))
        elif val.startswith("#scope "):
            depth, _, ex = val[7:].strip().partition(":")   # §3.4 ladder: structure | none | self (+ :noextract)
            scope_parts: list = []
            cur.append(Hole(field="scope", kind="scope", body=Template(parts=scope_parts),
                            assert_depth=depth or "deep", extract=(ex != "noextract")))
            stack.append(scope_parts)
            ctx.append(ctx[-1])                             # scopes are path-transparent
        elif val in ("/each", "/if", "/scope"):
            stack.pop()
            ctx.pop()
        elif val.startswith("@volatile:"):
            field = val[len("@volatile:"):].strip()
            cur.append(_hole(field, holes, hp(field), volatile=True))
        elif val == "@opaque" or val.startswith("@opaque:"):
            field = val[len("@opaque:"):].strip() if ":" in val else "opaque"
            cur.append(_hole(field, holes, hp(field), opaque=True))
        else:
            cur.append(_hole(val, holes, hp(val)))
    return root


def _hole(field: str, holes: dict, path: str, **kw) -> Hole:
    meta = holes.get(path, {})
    h = Hole(field=field, **kw)
    if "presence" in meta:
        h.presence = float(meta["presence"])
    if "count" in meta:
        h.count = tuple(meta["count"])
    if "derive" in meta:
        h.derive = meta["derive"]
    if "embedded" in meta:
        h.embedded = meta["embedded"]
    if "embedded_align" in meta:
        h.embedded_align = meta["embedded_align"]
    if "field_assert" in meta:
        h.field_assert = meta["field_assert"]
    return h
