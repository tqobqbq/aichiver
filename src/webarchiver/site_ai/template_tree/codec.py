"""codec.html — the single annotated-HTML serialization of a Template (§1, R6).

A codec.html file is the page skeleton itself: FIXED literals are the page's own
bytes, holes are ``{{field}}`` / ``{{{rich}}}`` / ``{{#each}}`` / ``{{#if}}`` /
``{{#oneof}}…{{#form name}}…{{/form}}…{{/oneof}}`` / ``{{@volatile:name}}`` markers,
and an inert ``<script type="application/webarchiver+codec">`` config block carries
template metadata plus the per-hole metadata that is not implied by the marker
(count, presence, derive, embedded handler). ``to_codec_html``/``from_codec_html``
round-trip the renderable artifact losslessly:
``to_codec_html(from_codec_html(codec)) == codec``.
A literal ``{{`` in site content is escaped ``\\{{`` so it is never read as a hole.
"""

from __future__ import annotations

import json
import math
import re
from bisect import bisect_right
from dataclasses import dataclass

from webarchiver.site_ai.template_tree import embedded
from webarchiver.site_ai.template_tree.lex import tokenize
from webarchiver.site_ai.template_tree.model import ASSERT_DEPTH_VALUES, Hole, Template

_CONFIG_OPEN = '<script type="application/webarchiver+codec">'
_CONFIG_RE = re.compile(re.escape(_CONFIG_OPEN) + r"\n(.*?)\n</script>\n", re.S)
_SAFE_FIELD = re.compile(r"[A-Za-z0-9_.\-]+\Z")   # hole field = a frozen record key; must be marker-safe
_JSON_ATTR = re.compile(r"\s+data-wa--json(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+))?")


@dataclass(frozen=True, slots=True)
class CodecLiteralSegment:
    path: str
    text: str
    raw_start: int
    raw_end: int
    char_ranges: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class CodecMarkerSegment:
    path: str
    kind: str
    value: str
    raw_start: int
    raw_end: int


@dataclass(frozen=True, slots=True)
class _CodecContextRange:
    component: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _CodecContextIndex:
    boundaries: tuple[int, ...]
    paths: tuple[str, ...]

    def path_at(self, position: int) -> str:
        index = bisect_right(self.boundaries, position) - 1
        return self.paths[index] if index >= 0 else ""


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
    }
    meta = _ordered_template_meta(t.meta)
    if meta:
        config["meta"] = meta
    config["holes"] = holes
    cfg = json.dumps(config, ensure_ascii=False, indent=1).replace("</", "<\\/")   # never close the script early
    return f"{_CONFIG_OPEN}\n{cfg}\n</script>\n{body}"


def _emit(t: Template, holes: dict, path: str) -> str:
    out: list[str] = []
    for p in t.parts:
        if isinstance(p, str):
            out.append(_escape_literal(p))
            continue
        if not _SAFE_FIELD.match(p.field):
            raise ValueError(f"codec.html: unsafe hole field name {p.field!r} (must be a [A-Za-z0-9_.-] token)")
        hp = f"{path}/{p.field}" if path else p.field
        metadata_path = (
            f"{path}/__json" if path else "__json"
        ) if _authored_json_hole(p) else hp
        _record(holes, metadata_path, p)
        if p.kind == "iter":
            item = _inject_iter_count(_emit(p.item, holes, hp), p)
            separator = (
                "{{#separator}}%s{{/separator}}"
                % _emit(p.separator, holes, f"{hp}/@separator")
                if p.separator is not None
                else ""
            )
            out.append("{{#each %s}}%s%s{{/each}}" % (p.field, item, separator))
        elif p.kind == "opt":
            out.append("{{#if %s}}%s{{/if}}" % (p.field, _emit(p.body, holes, hp)))
        elif p.kind == "scope":
            out.append(_inject_data_wa(_emit(p.body, holes, path), p.assert_depth, p.extract))
        elif p.kind == "oneof":
            out.append("{{#oneof %s}}%s{{/oneof}}" % (p.field, _emit_arms(p, holes, hp)))
        elif p.opaque:
            out.append("{{@opaque:%s}}" % p.field)
        elif p.default:
            out.append("{{@default:%s}}" % p.field)
        elif p.volatile:
            out.append("{{@volatile:%s}}" % p.field)
        elif _authored_json_hole(p):
            if out:
                out[-1] = _inject_data_wa_json(out[-1])
            out.append(_emit_authored_json(p))
        elif p.content_kind == "rich_html":
            out.append("{{{%s}}}" % p.field)
        else:
            out.append("{{%s}}" % p.field)
    return "".join(out)


def _emit_arms(p: Hole, holes: dict, path: str) -> str:
    out: list[str] = []
    for name, arm in p.arms or ():
        if not _SAFE_FIELD.match(name):
            raise ValueError(f"codec.html: unsafe form name {name!r} (must be a [A-Za-z0-9_.-] token)")
        out.append("{{#form %s}}%s{{/form}}" % (name, _emit(arm, holes, f"{path}/{name}")))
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
    if _authored_json_hole(h):
        meta.pop("embedded_align", None)
    if meta:
        holes[path] = meta


def _escape_literal(text: str) -> str:
    return _escape_scanned_literal(text)


def _escape_scanned_literal(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{{", "\\{{")   # injective: escape backslash then brace


# --------------------------------------------------------------------------- #
# codec.html → Template
# --------------------------------------------------------------------------- #
def from_codec_html(s: str) -> Template:
    m = _CONFIG_RE.search(s)
    if not m:
        raise ValueError("codec.html: missing webarchiver+codec config block")
    config = json.loads(m.group(1).replace("<\\/", "</"))
    _validate_config(config)
    owned_attr_prefixes = _owned_attr_prefixes(config)
    holes = _holes_config(config)
    consumed: set[str] = set()
    body = _expand_data_wa_scopes(s[m.end():], owned_attr_prefixes)
    parts = _build(_scan_codec_body(body, owned_attr_prefixes), holes, "", consumed, owned_attr_prefixes)
    unused = sorted(set(holes) - consumed)
    if unused:
        raise ValueError(f"codec.html: holes metadata references unknown hole path(s): {unused}")
    return Template(
        parts=parts,
        page_type=config.get("page_type", "type-0"),
        sample_count=int(config.get("sample_count", 0)),
        confidence=float(config.get("confidence", 0.0)),
        url_patterns=tuple(config.get("url_patterns", ())),
        meta=_template_meta(config),
    )


_META_KEYS = (
    "record_schema",
    "record_asserts",
    "derives",
    "volatiles",
    "defaults",
    "structural_decisions",
    "owned_attr_prefixes",
)


def _ordered_template_meta(meta: dict | None) -> dict:
    """Canonicalize metadata keys without constraining inert extensions."""

    values = dict(meta or {})
    if any(not isinstance(key, str) or not key for key in values):
        raise ValueError("codec.html: meta keys must be non-empty strings")
    ordered = {
        key: values.pop(key)
        for key in _META_KEYS
        if key in values
    }
    ordered.update((key, values[key]) for key in sorted(values))
    return ordered


_CONFIG_KEYS = frozenset({
    "codec_version",
    "page_type",
    "sample_count",
    "confidence",
    "url_patterns",
    "holes",
    "meta",
})
_HOLE_META_KEYS = frozenset({"presence", "count", "derive", "embedded", "embedded_align"})


def _validate_config(config: object) -> None:
    if not isinstance(config, dict):
        raise ValueError("codec.html: config block must be a JSON object")
    unknown = sorted(set(config) - _CONFIG_KEYS)
    if unknown:
        raise ValueError(f"codec.html: unknown config key(s): {unknown}")
    version = config.get("codec_version")
    if isinstance(version, bool) or version != 1:
        raise ValueError(f"codec.html: unsupported codec_version: {version}")
    page_type = config.get("page_type", "type-0")
    if not isinstance(page_type, str) or not page_type.strip():
        raise ValueError("codec.html: page_type must be a non-empty string")
    sample_count = config.get("sample_count", 0)
    if (
        isinstance(sample_count, bool)
        or not isinstance(sample_count, int)
        or sample_count < 0
    ):
        raise ValueError("codec.html: sample_count must be a non-negative integer")
    confidence = config.get("confidence", 0.0)
    if (
        isinstance(confidence, bool)
        or not isinstance(confidence, (int, float))
        or not math.isfinite(float(confidence))
        or not 0 <= confidence <= 1
    ):
        raise ValueError("codec.html: confidence must be a finite number in [0, 1]")
    patterns = config.get("url_patterns", [])
    if not isinstance(patterns, list) or any(
        not isinstance(pattern, str) or not pattern for pattern in patterns
    ):
        raise ValueError("codec.html: url_patterns must be a list of non-empty strings")
    if "meta" in config and not isinstance(config["meta"], dict):
        raise ValueError("codec.html: meta must be an object")
    metadata = config.get("meta") if isinstance(config.get("meta"), dict) else {}
    if any(not isinstance(key, str) or not key for key in metadata):
        raise ValueError("codec.html: meta keys must be non-empty strings")
    if "owned_attr_prefixes" in metadata:
        prefixes = metadata["owned_attr_prefixes"]
        if (
            not isinstance(prefixes, list)
            or any(not isinstance(item, str) or not item for item in prefixes)
            or len(prefixes) != len(set(prefixes))
        ):
            raise ValueError("codec.html: meta.owned_attr_prefixes must be a list of non-empty strings")
    holes = config.get("holes", {})
    if not isinstance(holes, dict):
        raise ValueError("codec.html: holes must be an object")
    for path, meta in holes.items():
        if not isinstance(path, str) or not path.strip():
            raise ValueError("codec.html: holes metadata keys must be non-empty strings")
        if not isinstance(meta, dict):
            raise ValueError(f"codec.html: holes metadata for {path} must be an object")
        unknown_meta = sorted(set(meta) - _HOLE_META_KEYS)
        if unknown_meta:
            raise ValueError(f"codec.html: unknown holes metadata key(s) for {path}: {unknown_meta}")


def _holes_config(config: dict) -> dict[str, dict]:
    holes = config.get("holes", {})
    return holes if isinstance(holes, dict) else {}


def _template_meta(config: dict) -> dict:
    meta = config.get("meta")
    return dict(meta) if isinstance(meta, dict) else {}


def _owned_attr_prefixes(config: dict) -> tuple[str, ...]:
    meta = config.get("meta") if isinstance(config.get("meta"), dict) else {}
    prefixes = meta.get("owned_attr_prefixes", ())
    return tuple(str(item).lower() for item in prefixes) if isinstance(prefixes, list) else ()


def _attr_is_owned(attr: str, owned_attr_prefixes: tuple[str, ...]) -> bool:
    name = attr.lower()
    return any(name.startswith(prefix) for prefix in owned_attr_prefixes)


_DATA_WA_ATTR = re.compile(
    r"""\s+data-wa--(?:assert-depth|extract|optional)(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?""",
    re.I,
)
_ITER_COUNT_ATTR = re.compile(
    r"""\s+data-wa--(?:min-count|max-count)(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?""",
    re.I,
)
_ITER_COUNT_ATTRS = {"data-wa--min-count", "data-wa--max-count"}


def _scope_key(open_raw: str, owned_attr_prefixes: tuple[str, ...] = ()) -> str | None:
    """The §3.4 scope spec encoded by a tag's data-wa-- control attrs, or None if it carries none."""
    depth, noextract, optional = None, False, False
    seen: set[str] = set()
    tokens = tokenize(open_raw)
    attrs = tokens[0].attrs if tokens else ()
    for attr, value, _quote in attrs:
        if _attr_is_owned(attr, owned_attr_prefixes):
            continue
        if attr not in {"data-wa--assert-depth", "data-wa--extract", "data-wa--optional"}:
            continue
        name = attr.removeprefix("data-wa--")
        if name in seen:
            raise ValueError(f"codec.html: duplicate data-wa--{name}")
        seen.add(name)
        if name == "assert-depth":
            depth = value
            if depth not in ASSERT_DEPTH_VALUES:
                raise ValueError(f"codec.html: invalid data-wa--assert-depth value: {depth}")
        elif name == "extract" and value == "false":
            noextract = True
        elif name == "extract":
            raise ValueError(f"codec.html: invalid data-wa--extract value: {value}")
        elif name == "optional" and value in {"", "true"}:
            optional = True
        elif name == "optional":
            raise ValueError(f"codec.html: invalid data-wa--optional value: {value}")
    if optional:
        if depth is not None and depth != "none":
            raise ValueError("codec.html: data-wa--optional requires data-wa--assert-depth=\"none\"")
        depth = "none"
    if depth is None and not noextract:
        return None
    return (depth or "deep") + (":noextract" if noextract else "")


def _expand_data_wa_scopes(body: str, owned_attr_prefixes: tuple[str, ...] = ()) -> str:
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
            key = _scope_key(t.raw, owned_attr_prefixes)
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
            out.append(_strip_scope_attrs(t.raw, owned_attr_prefixes))
        elif i in close_to_open:
            out.append(t.raw)
            out.append("{{/scope}}")
        else:
            out.append(t.raw)
    return "".join(out)


def _strip_scope_attrs(raw: str, owned_attr_prefixes: tuple[str, ...]) -> str:
    return _DATA_WA_ATTR.sub(lambda match: match.group(0) if _attr_is_owned(_matched_attr_name(match), owned_attr_prefixes) else "", raw)


def _matched_attr_name(match: re.Match) -> str:
    return match.group(0).strip().split("=", 1)[0].strip().lower()


def _inject_data_wa(inner: str, assert_depth: str, extract: bool) -> str:
    """Re-attach data-wa-- control attrs to a scope body's opening tag (inverse of expand)."""
    if assert_depth not in ASSERT_DEPTH_VALUES:
        raise ValueError(f"codec.html: invalid assert_depth value: {assert_depth}")
    attrs = ""
    if assert_depth != "deep":
        attrs += f' data-wa--assert-depth="{assert_depth}"'
    if not extract:
        attrs += ' data-wa--extract="false"'
    if not attrs:
        return inner
    start = len(inner) - len(inner.lstrip())
    if not inner.startswith("<", start):
        raise ValueError("codec.html: scoped data-wa controls require a leading element")
    i = inner.find(">", start)
    if i == -1:
        raise ValueError("codec.html: scoped data-wa controls require a complete opening tag")
    return inner[:i] + attrs + inner[i:]


def _inject_iter_count(inner: str, hole: Hole) -> str:
    minimum = hole.min_count if hole.min_count is not None else (hole.count[0] if hole.count is not None else None)
    maximum = hole.max_count
    if minimum is not None and minimum < 0:
        raise ValueError(f"codec.html: invalid min_count for iterator {hole.field}: {minimum}")
    if maximum is not None and maximum < 0:
        raise ValueError(f"codec.html: invalid max_count for iterator {hole.field}: {maximum}")
    if minimum is not None and maximum is not None and maximum < minimum:
        raise ValueError(f"codec.html: max_count must be >= min_count for iterator {hole.field}")
    if minimum is None and maximum is None:
        return inner
    attrs = ""
    if minimum is not None:
        attrs += f' data-wa--min-count="{minimum}"'
    if maximum is not None:
        attrs += f' data-wa--max-count="{maximum}"'
    offset = 0
    for tok in tokenize(inner):
        if tok.kind not in {"open", "void"}:
            offset += len(tok.raw)
            continue
        end = tok.raw.rfind(">")
        if end == -1:
            return inner
        insert_at = end
        before_close = end - 1
        while before_close >= 0 and tok.raw[before_close].isspace():
            before_close -= 1
        insert_at = before_close + 1
        if before_close >= 0 and tok.raw[before_close] == "/":
            insert_at = before_close
            while insert_at > 0 and tok.raw[insert_at - 1].isspace():
                insert_at -= 1
        insert_at += offset
        return inner[:insert_at] + attrs + inner[insert_at:]
    return inner


def _strip_iter_count(parts: list, owned_attr_prefixes: tuple[str, ...] = ()) -> tuple[int, int | None] | None:
    values: dict[str, int] = {}
    inside = False
    quote = ""
    for index, part in enumerate(parts):
        if not isinstance(part, str):
            continue
        start = 0
        if not inside:
            opening = _first_element_offset(part)
            if opening is None:
                continue
            start = opening
            inside = True
        outside: set[int] = set()
        close = None
        for offset in range(start, len(part)):
            char = part[offset]
            if quote:
                if char == quote:
                    quote = ""
                continue
            outside.add(offset)
            if char in {'"', "'"}:
                quote = char
            elif char == ">":
                close = offset
                inside = False
                break
        stop = len(part) if close is None else close + 1
        matches = [
            match for match in _ITER_COUNT_ATTR.finditer(part, start, stop)
            if match.start() in outside and not _attr_is_owned(_matched_attr_name(match), owned_attr_prefixes)
        ]
        if matches:
            for match in matches:
                token = tokenize(f"<x{match.group(0)}>")[0]
                attr, raw_value, _quote = token.attrs[0]
                name = attr.removeprefix("data-wa--")
                if name in values:
                    raise ValueError(f"codec.html: duplicate data-wa--{name}")
                if not re.fullmatch(r"\d+", raw_value or ""):
                    raise ValueError(f"codec.html: invalid data-wa--{name} value: {raw_value}")
                values[name] = int(raw_value)
            clean: list[str] = []
            cursor = 0
            for match in matches:
                clean.append(part[cursor:match.start()])
                cursor = match.end()
            clean.append(part[cursor:])
            parts[index] = "".join(clean)
        if close is not None:
            break
    if not values:
        return None
    minimum = values.get("min-count", 0)
    maximum = values.get("max-count")
    if maximum is not None and maximum < minimum:
        raise ValueError("codec.html: data-wa--max-count must be >= data-wa--min-count")
    return minimum, maximum


def _first_element_offset(text: str) -> int | None:
    offset = 0
    for token in tokenize(text):
        if token.kind in {"open", "void"}:
            return offset
        offset += len(token.raw)
    return None


def _scan_codec_body(body: str, owned_attr_prefixes: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    toks: list[tuple[str, str]] = []
    stream = tokenize(body)
    for idx, tok in enumerate(stream):
        json_open = _json_open(stream, idx, owned_attr_prefixes)
        if tok.kind == "rawtext" and json_open:
            if toks and toks[-1][0] == "lit":
                toks[-1] = ("lit", toks[-1][1][:-len(json_open.raw)] + _strip_json_attr(json_open.raw, owned_attr_prefixes))
            _append_scan_token(toks, ("json", tok.raw))
        else:
            for item in _scan(tok.raw):
                _append_scan_token(toks, item)
    return toks


def _json_open(toks: list, idx: int, owned_attr_prefixes: tuple[str, ...] = ()):
    if idx <= 0:
        return None
    prev = toks[idx - 1]
    if getattr(prev, "kind", "") != "open":
        return None
    return prev if any(attr == "data-wa--json" and not _attr_is_owned(attr, owned_attr_prefixes) for attr, _value, _quote in prev.attrs) else None


def _strip_json_attr(raw: str, owned_attr_prefixes: tuple[str, ...] = ()) -> str:
    return _JSON_ATTR.sub(lambda match: match.group(0) if _attr_is_owned(_matched_attr_name(match), owned_attr_prefixes) else "", raw)


def _append_scan_token(toks: list[tuple[str, str]], item: tuple[str, str]) -> None:
    if item[0] == "lit" and toks and toks[-1][0] == "lit":
        toks[-1] = ("lit", toks[-1][1] + item[1])
    elif item[0] == "lit" and item[1] == "":
        return
    else:
        toks.append(item)


def _authored_json_hole(hole: Hole) -> bool:
    align = hole.embedded_align
    return (
        hole.content_kind == "rich_html"
        and hole.embedded == "json"
        and isinstance(align, dict)
        and (bool(align.get("path_fields")) or bool(align.get("string_parts")))
        and bool(hole.samples)
    )


def _emit_authored_json(hole: Hole) -> str:
    return hole.samples[0]


def _inject_data_wa_json(literal: str) -> str:
    end = literal.rfind(">")
    start = literal.rfind("<", 0, end + 1)
    if start == -1 or end == -1 or "data-wa--json" in literal[start:end]:
        return literal
    return literal[:end] + " data-wa--json" + literal[end:]


def _decode_literal(text: str) -> str:
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text.startswith("\\\\", i):
            out.append("\\")
            i += 2
        elif text.startswith("\\{{", i):
            out.append("{{")
            i += 3
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _scan_with_offsets(
    body: str,
) -> list[tuple[str, str, int, int, tuple[tuple[int, int], ...]]]:
    """Scan codec markers while retaining raw ranges for decoded literals."""
    toks: list[tuple[str, str, int, int, tuple[tuple[int, int], ...]]] = []
    buf: list[str] = []
    ranges: list[tuple[int, int]] = []
    i, n = 0, len(body)

    def flush() -> None:
        if buf:
            toks.append(("lit", "".join(buf), ranges[0][0], ranges[-1][1], tuple(ranges)))
            buf.clear()
            ranges.clear()

    while i < n:
        if body.startswith("\\\\", i):               # escaped backslash → literal backslash
            buf.append("\\")
            ranges.append((i, i + 2))
            i += 2
        elif body.startswith("\\{{", i):             # escaped braces → literal {{
            buf.extend(("{", "{"))
            ranges.extend(((i, i + 3), (i, i + 3)))
            i += 3
        elif body.startswith("{{{", i):
            j = body.find("}}}", i + 3)
            if j == -1:
                raise ValueError(f"codec.html: unterminated {{{{{{ marker at offset {i}")
            flush()
            toks.append(("rich", body[i + 3:j].strip(), i, j + 3, ()))
            i = j + 3
        elif body.startswith("{{", i):
            j = body.find("}}", i + 2)
            if j == -1:
                raise ValueError(f"codec.html: unterminated {{{{ marker at offset {i}")
            flush()
            toks.append(("mark", body[i + 2:j].strip(), i, j + 2, ()))
            i = j + 2
        else:
            buf.append(body[i])
            ranges.append((i, i + 1))
            i += 1
    flush()
    return toks


def _scan(body: str) -> list[tuple[str, str]]:
    """Body → ('lit', text) | ('rich', field) | ('mark', inner) tokens."""
    return [(kind, value) for kind, value, _start, _end, _ranges in _scan_with_offsets(body)]


def _codec_source_context(
    source: str,
) -> tuple[
    str,
    int,
    _CodecContextIndex,
    tuple[tuple[int, int], ...],
]:
    config = _CONFIG_RE.search(source)
    if config is None:
        body_start = 0
        owned_attr_prefixes = ()
    else:
        body_start = config.end()
        raw_config = json.loads(config.group(1).replace("<\\/", "</"))
        owned_attr_prefixes = _owned_attr_prefixes(raw_config)
    body = source[body_start:]
    scope_ranges, omitted = _codec_scope_ranges(body, owned_attr_prefixes)
    block_ranges = _codec_block_ranges(body)
    contexts = _codec_context_index((*scope_ranges, *block_ranges))
    return body, body_start, contexts, tuple(sorted(omitted))


def _codec_scope_ranges(
    body: str,
    owned_attr_prefixes: tuple[str, ...],
) -> tuple[list[_CodecContextRange], list[tuple[int, int]]]:
    ranges: list[_CodecContextRange] = []
    omitted: list[tuple[int, int]] = []
    stack: list[tuple[str, int, str, str | None]] = []
    offset = 0
    for token in tokenize(body):
        start = offset
        end = start + len(token.raw)
        offset = end
        if token.kind == "open":
            stack.append(
                (token.name, start, token.raw, _scope_key(token.raw, owned_attr_prefixes))
            )
            continue
        if token.kind != "close":
            continue
        matched = next(
            (
                index
                for index in range(len(stack) - 1, -1, -1)
                if stack[index][0] == token.name
            ),
            None,
        )
        if matched is None:
            continue
        _name, open_start, open_raw, scope_key = stack[matched]
        if scope_key is not None:
            ranges.append(_CodecContextRange("scope", open_start, end))
            omitted.extend(
                (
                    open_start + match.start(),
                    open_start + match.end(),
                )
                for match in _DATA_WA_ATTR.finditer(open_raw)
                if not _attr_is_owned(_matched_attr_name(match), owned_attr_prefixes)
            )
        del stack[matched:]
    return ranges, omitted


def _codec_block_ranges(body: str) -> list[_CodecContextRange]:
    ranges: list[_CodecContextRange] = []
    stack: list[tuple[str, str | None, int]] = []
    for kind, value, start, end, _char_ranges in _scan_with_offsets(body):
        if kind != "mark":
            continue
        opening = re.fullmatch(r"#(each|if|oneof)\s+(.+)", value)
        internal_scope = re.fullmatch(r"#scope(?:\s+.+)?", value)
        form = re.fullmatch(r"#form\s+.+", value)
        if opening is not None:
            stack.append((opening.group(1), opening.group(2).strip(), end))
        elif internal_scope is not None:
            stack.append(("scope", "scope", end))
        elif form is not None:
            stack.append(("form", None, end))
        elif value == "#separator":
            stack.append(("separator", "@separator", end))
        elif value.startswith("/"):
            expected = value[1:].strip()
            matched = next(
                (
                    index
                    for index in range(len(stack) - 1, -1, -1)
                    if stack[index][0] == expected
                ),
                None,
            )
            if matched is None:
                continue
            for _block, component, content_start in stack[matched:]:
                if component is not None:
                    ranges.append(
                        _CodecContextRange(component, content_start, start)
                    )
            del stack[matched:]
    for _block, component, content_start in stack:
        if component is not None:
            ranges.append(_CodecContextRange(component, content_start, len(body)))
    return ranges


def _codec_context_index(
    raw_ranges: tuple[_CodecContextRange, ...],
) -> _CodecContextIndex:
    ranges = tuple(
        sorted(
            raw_ranges,
            key=lambda item: (item.start, -item.end, item.component),
        )
    )
    starts: dict[int, list[tuple[int, str]]] = {}
    ends: dict[int, list[int]] = {}
    for rank, item in enumerate(ranges):
        starts.setdefault(item.start, []).append((rank, item.component))
        ends.setdefault(item.end, []).append(rank)
    active: dict[int, str] = {}
    boundaries: list[int] = []
    paths: list[str] = []
    for position in sorted(set(starts) | set(ends)):
        for rank in ends.get(position, ()):
            active.pop(rank, None)
        for rank, component in starts.get(position, ()):
            active[rank] = component
        boundaries.append(position)
        paths.append(".".join(active[rank] for rank in sorted(active)))
    return _CodecContextIndex(tuple(boundaries), tuple(paths))


def _codec_literal_chunks(
    value: str,
    char_ranges: tuple[tuple[int, int], ...],
    *,
    contexts: _CodecContextIndex,
    omitted: tuple[tuple[int, int], ...],
    omitted_ends: tuple[int, ...],
) -> list[tuple[str, str, tuple[tuple[int, int], ...]]]:
    chunks: list[tuple[str, str, tuple[tuple[int, int], ...]]] = []
    chars: list[str] = []
    ranges: list[tuple[int, int]] = []
    active_path: str | None = None
    first_raw_start = char_ranges[0][0]
    omitted_index = bisect_right(omitted_ends, first_raw_start)
    context_index = bisect_right(contexts.boundaries, first_raw_start)

    def flush() -> None:
        if chars:
            chunks.append((active_path or "", "".join(chars), tuple(ranges)))
            chars.clear()
            ranges.clear()

    for char, raw_range in zip(value, char_ranges, strict=True):
        raw_start, raw_end = raw_range
        while omitted_index < len(omitted) and omitted[omitted_index][1] <= raw_start:
            omitted_index += 1
        if (
            omitted_index < len(omitted)
            and omitted[omitted_index][0] < raw_end
            and raw_start < omitted[omitted_index][1]
        ):
            continue
        while (
            context_index < len(contexts.boundaries)
            and contexts.boundaries[context_index] <= raw_start
        ):
            context_index += 1
        path = contexts.paths[context_index - 1] if context_index else ""
        if active_path is not None and path != active_path:
            flush()
        active_path = path
        chars.append(char)
        ranges.append(raw_range)
    flush()
    return chunks


def codec_literal_segments(source: str) -> tuple[CodecLiteralSegment, ...]:
    """Decode renderable literals with exact source offsets and structural paths."""
    body, body_start, contexts, omitted = _codec_source_context(source)
    segments: list[CodecLiteralSegment] = []
    omitted_ends = tuple(end for _start, end in omitted)
    for kind, value, _start, _end, ranges in _scan_with_offsets(body):
        if kind != "lit":
            continue
        for path, text, chunk_ranges in _codec_literal_chunks(
            value,
            ranges,
            contexts=contexts,
            omitted=omitted,
            omitted_ends=omitted_ends,
        ):
            absolute_ranges = tuple(
                (body_start + raw_start, body_start + raw_end)
                for raw_start, raw_end in chunk_ranges
            )
            segments.append(
                CodecLiteralSegment(
                    path=path,
                    text=text,
                    raw_start=absolute_ranges[0][0],
                    raw_end=absolute_ranges[-1][1],
                    char_ranges=absolute_ranges,
                )
            )
    return tuple(segments)


def codec_marker_segments(source: str) -> tuple[CodecMarkerSegment, ...]:
    """Return escape-aware codec markers with exact source offsets and paths."""
    body, body_start, contexts, _omitted = _codec_source_context(source)
    return tuple(
        CodecMarkerSegment(
            path=contexts.path_at(start),
            kind=kind,
            value=value,
            raw_start=body_start + start,
            raw_end=body_start + end,
        )
        for kind, value, start, end, _ranges in _scan_with_offsets(body)
        if kind != "lit"
    )


def _build(
    toks: list[tuple[str, str]],
    holes: dict[str, dict],
    path: str,
    consumed: set[str],
    owned_attr_prefixes: tuple[str, ...] = (),
) -> list:
    root: list = []
    stack: list[list] = [root]                       # current parts list
    ctx: list[str] = [path]                          # current path prefix
    block_holes: list[Hole | None] = [None]
    block_tags: list[str] = ["root"]
    separator_item_lengths: dict[int, int] = {}

    def hp(field: str) -> str:
        return f"{ctx[-1]}/{field}" if ctx[-1] else field

    for typ, val in toks:
        cur = stack[-1]
        if typ == "lit":
            cur.append(val)
        elif typ == "json":
            cur.append(_json_hole(val, holes, hp("__json"), consumed))
        elif typ == "rich":
            cur.append(_hole(val, holes, hp(val), consumed, content_kind="rich_html"))
        elif val.startswith("#each "):
            field = val[6:].strip()
            item_parts: list = []
            h = _hole(field, holes, hp(field), consumed, kind="iter", item=Template(parts=item_parts))
            cur.append(h)
            stack.append(item_parts)
            block_holes.append(h)
            block_tags.append("each")
            ctx.append(hp(field))
        elif val.startswith("#if "):
            field = val[4:].strip()
            body_parts: list = []
            h = _hole(field, holes, hp(field), consumed, kind="opt", body=Template(parts=body_parts))
            cur.append(h)
            stack.append(body_parts)
            block_holes.append(h)
            block_tags.append("if")
            ctx.append(hp(field))
        elif val == "#separator":
            if block_tags[-1] != "each":
                raise ValueError("codec.html: {{#separator}} is only legal directly inside {{#each}}")
            owner = block_holes[-1]
            if owner is None or owner.kind != "iter":
                raise ValueError("codec.html: separator owner is not an iterator")
            if owner.separator is not None:
                raise ValueError(f"codec.html: duplicate separator in iterator {owner.field}")
            separator_parts: list = []
            owner.separator = Template(parts=separator_parts)
            separator_item_lengths[id(owner)] = len(stack[-1])
            stack.append(separator_parts)
            block_holes.append(None)
            block_tags.append("separator")
            ctx.append(f"{ctx[-1]}/@separator")
        elif val.startswith("#scope "):
            depth, _, ex = val[7:].strip().partition(":")   # §3.4 ladder: structure | none | self (+ :noextract)
            depth = depth or "deep"
            if depth not in ASSERT_DEPTH_VALUES:
                raise ValueError(f"codec.html: invalid scope assert_depth value: {depth}")
            if ex and ex != "noextract":
                raise ValueError(f"codec.html: invalid scope extract marker: {ex}")
            scope_parts: list = []
            cur.append(Hole(field="scope", kind="scope", body=Template(parts=scope_parts),
                            assert_depth=depth, extract=(ex != "noextract")))
            stack.append(scope_parts)
            block_holes.append(None)
            block_tags.append("scope")
            ctx.append(ctx[-1])                             # scopes are path-transparent
        elif val.startswith("#oneof "):
            field = val[7:].strip()
            h = _hole(field, holes, hp(field), consumed, kind="oneof", arms=[])
            cur.append(h)
            stack.append([])                                # only whitespace separators may land here
            block_holes.append(h)
            block_tags.append("oneof")
            ctx.append(hp(field))
        elif val.startswith("#form "):
            name = val[6:].strip()
            if block_tags[-1] != "oneof":
                raise ValueError("codec.html: {{#form}} is only legal directly inside {{#oneof}}")
            _validate_hole_marker(name)
            owner = block_holes[-1]
            if any(existing == name for existing, _arm in owner.arms):
                raise ValueError(f"codec.html: duplicate form name {name!r} in oneof {owner.field}")
            arm_parts: list = []
            owner.arms.append((name, Template(parts=arm_parts)))
            stack.append(arm_parts)
            block_holes.append(None)
            block_tags.append("form")
            ctx.append(f"{ctx[-1]}/{name}")
        elif val in ("/each", "/if", "/scope", "/oneof", "/form", "/separator"):
            expected = val[1:]
            if len(stack) == 1:
                raise ValueError(f"codec.html: unexpected closing block {val}")
            active = block_tags.pop()
            if active != expected:
                raise ValueError(f"codec.html: closing block {val} does not match open block #{active}")
            hole = block_holes.pop()
            if val == "/each" and hole is not None and hole.kind == "iter":
                item_length = separator_item_lengths.get(id(hole))
                if item_length is not None and len(stack[-1]) != item_length:
                    raise ValueError(
                        f"codec.html: iterator {hole.field} has content after {{{{/separator}}}}"
                    )
                authored_bounds = _strip_iter_count(stack[-1], owned_attr_prefixes)
                if authored_bounds is not None:
                    minimum, maximum = authored_bounds
                    hole.min_count = minimum
                    hole.max_count = maximum
                    if hole.count is None:
                        observed_max = maximum if maximum is not None else minimum
                        hole.count = (minimum, minimum, observed_max)
            if val == "/oneof":
                if any(not isinstance(part, str) or part.strip() for part in stack[-1]):
                    raise ValueError(f"codec.html: oneof {hole.field} may contain only {{{{#form}}}} blocks")
                if len(hole.arms) < 2:
                    raise ValueError(f"codec.html: oneof {hole.field} requires at least two form arms")
            stack.pop()
            ctx.pop()
        elif val.startswith("@volatile:"):
            field = val[len("@volatile:"):].strip()
            cur.append(_hole(field, holes, hp(field), consumed, volatile=True))
        elif val.startswith("@default:"):
            field = val[len("@default:"):].strip()
            cur.append(_hole(field, holes, hp(field), consumed, default=True))
        elif val == "@opaque" or val.startswith("@opaque:"):
            field = val[len("@opaque:"):].strip() if ":" in val else "opaque"
            cur.append(_hole(field, holes, hp(field), consumed, opaque=True))
        else:
            cur.append(_hole(val, holes, hp(val), consumed))
    if len(stack) != 1:
        raise ValueError(f"codec.html: unclosed block #{block_tags[-1]}")
    return root


def _hole(field: str, holes: dict[str, dict], path: str, consumed: set[str], **kw) -> Hole:
    meta = holes.get(path, {})
    if path in holes:
        consumed.add(path)
    _validate_hole_marker(field)
    h = Hole(field=field, **kw)
    if "presence" in meta:
        h.presence = _presence_value(meta["presence"], path)
    if "count" in meta:
        if kw.get("kind") != "iter":
            raise ValueError(f"codec.html: count metadata is only valid for iterator hole {path}")
        h.count = _count_value(meta["count"], path)
    if "derive" in meta:
        if not isinstance(meta["derive"], list):
            raise ValueError(f"codec.html: derive metadata for {path} must be a list")
        h.derive = meta["derive"]
    if "embedded" in meta:
        if not isinstance(meta["embedded"], str) or not meta["embedded"].strip():
            raise ValueError(f"codec.html: embedded metadata for {path} must be a non-empty string")
        h.embedded = meta["embedded"]
    if "embedded_align" in meta:
        if not isinstance(meta["embedded_align"], dict):
            raise ValueError(f"codec.html: embedded_align metadata for {path} must be an object")
        h.embedded_align = meta["embedded_align"]
    return h


def _validate_hole_marker(field: str) -> None:
    if not _SAFE_FIELD.match(field):
        raise ValueError(f"codec.html: unsafe hole field name {field!r} (must be a [A-Za-z0-9_.-] token)")


def _presence_value(value: object, path: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"codec.html: presence metadata for {path} must be a number in [0, 1]")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"codec.html: presence metadata for {path} must be a number in [0, 1]") from exc
    if number < 0 or number > 1:
        raise ValueError(f"codec.html: presence metadata for {path} must be a number in [0, 1]")
    return number


def _count_value(value: object, path: str) -> tuple[int, int, int]:
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(f"codec.html: count metadata for {path} must be [min, median, max]")
    out: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise ValueError(f"codec.html: count metadata for {path} must contain non-negative integers")
        out.append(item)
    minimum, median, maximum = out
    if not minimum <= median <= maximum:
        raise ValueError(f"codec.html: count metadata for {path} must satisfy min <= median <= max")
    return minimum, median, maximum


def _json_hole(raw: str, holes: dict[str, dict], path: str, consumed: set[str]) -> Hole:
    align, fields = _align_authored_json(raw)
    field = _carrier_field(fields, path)
    meta = dict(holes.get(path, {}))
    if path in holes:
        consumed.add(path)
    if meta.get("embedded_align"):
        if not isinstance(meta["embedded_align"], dict):
            raise ValueError(f"codec.html: embedded_align metadata for {path} must be an object")
        align = dict(meta["embedded_align"])
    if "embedded" in meta and (not isinstance(meta["embedded"], str) or not meta["embedded"].strip()):
        raise ValueError(f"codec.html: embedded metadata for {path} must be a non-empty string")
    return Hole(
        field=field,
        content_kind="rich_html",
        embedded=str(meta.get("embedded") or "json"),
        embedded_align=align,
        samples=(raw.strip(),),
    )


_SENTINEL_PREFIX = "__WEBARCHIVER_JSON_HOLE_"


def _align_authored_json(raw: str) -> tuple[dict, dict[str, str]]:
    """Compile explicit data-wa--json token holes into path projections.

    ``{{field}}`` may occupy a whole JSON token position or part of a JSON string
    leaf. The compiled carrier remains record-only: extraction projects paths from
    the live carrier and maps them back to the authored field names.
    """
    fields: dict[str, str] = {}
    rewritten, token_fields, string_parts = _rewrite_json_holes(raw)
    obj = embedded.parse_named("json", rewritten)
    if obj is None:
        raise ValueError("codec.html: data-wa--json body is not valid JSON after hole sentinel rewrite")
    leaves = dict(embedded.flatten(obj))
    constants: dict[str, object] = {}
    data_paths: list[str] = []
    path_fields: dict[str, str] = {}
    string_specs: dict[str, dict[str, object]] = {}
    volatile_paths: dict[str, str] = {}
    token_by_sentinel = {sentinel: field for field, sentinel in token_fields.items()}
    string_by_sentinel = {sentinel: field for item in string_parts for sentinel, field in item["sentinels"].items()}
    for json_path, value in leaves.items():
        if isinstance(value, str) and value in token_by_sentinel:
            field = token_by_sentinel[value]
            volatile = _volatile_marker_name(field)
            if volatile is not None:
                volatile_paths[json_path] = volatile
                continue
            data_paths.append(json_path)
            path_fields[json_path] = field
            fields[json_path] = field
        elif isinstance(value, str) and any(sentinel in value for sentinel in string_by_sentinel):
            spec = _string_part_spec(value, string_by_sentinel)
            data_paths.append(json_path)
            string_specs[json_path] = spec
            for field in spec["fields"]:
                fields[f"{json_path}:{field}"] = field
        else:
            constants[json_path] = value
    return {
        "constant": constants,
        "data_paths": sorted(set(data_paths)),
        "decode": [],
        "path_fields": path_fields,
        "string_parts": string_specs,
        "volatile_paths": volatile_paths,
    }, fields


def _volatile_marker_name(field: str) -> str | None:
    prefix = "@volatile:"
    name = field[len(prefix):].strip() if field.startswith(prefix) else ""
    return name or None


def _rewrite_json_holes(raw: str) -> tuple[str, dict[str, str], list[dict[str, object]]]:
    out: list[str] = []
    token_fields: dict[str, str] = {}
    string_parts: list[dict[str, object]] = []
    i = 0
    n = len(raw)
    counter = 0
    while i < n:
        c = raw[i]
        if c == '"':
            j = _json_string_end(raw, i)
            literal = raw[i:j]
            inner = literal[1:-1]
            if "{{" in inner:
                rewritten, sentinels, counter = _rewrite_markers(inner, counter, token_fields)
                string_parts.append({"sentinels": sentinels})
                out.append('"' + rewritten + '"')
            else:
                out.append(literal)
            i = j
            continue
        if raw.startswith("{{", i):
            j = raw.find("}}", i + 2)
            if j == -1:
                raise ValueError(f"codec.html: unterminated JSON hole at offset {i}")
            field = raw[i + 2:j].strip()
            sentinel = _sentinel(counter)
            counter += 1
            token_fields[field] = sentinel
            out.append(json.dumps(sentinel))
            i = j + 2
            continue
        out.append(c)
        i += 1
    return "".join(out), token_fields, string_parts


def _rewrite_markers(text: str, counter: int, token_fields: dict[str, str]) -> tuple[str, dict[str, str], int]:
    out: list[str] = []
    sentinels: dict[str, str] = {}
    i = 0
    while i < len(text):
        if text.startswith("{{", i):
            j = text.find("}}", i + 2)
            if j == -1:
                raise ValueError(f"codec.html: unterminated JSON string hole at offset {i}")
            field = text[i + 2:j].strip()
            sentinel = _sentinel(counter)
            counter += 1
            token_fields[field] = sentinel
            sentinels[sentinel] = field
            out.append(sentinel)
            i = j + 2
        else:
            out.append(text[i])
            i += 1
    return "".join(out), sentinels, counter


def _string_part_spec(value: str, sentinel_fields: dict[str, str]) -> dict[str, object]:
    fields: list[str] = []
    chunks: list[dict[str, str]] = []
    pos = 0
    while pos < len(value):
        next_match = min(
            ((value.find(sentinel, pos), sentinel) for sentinel in sentinel_fields if value.find(sentinel, pos) != -1),
            default=(-1, ""),
        )
        idx, sentinel = next_match
        if idx == -1:
            if pos < len(value):
                chunks.append({"lit": value[pos:]})
            break
        if idx > pos:
            chunks.append({"lit": value[pos:idx]})
        field = sentinel_fields.get(sentinel, _field_for_sentinel(sentinel))
        fields.append(field)
        chunks.append({"field": field})
        pos = idx + len(sentinel)
    return {"fields": fields, "chunks": chunks}


def _sentinel(counter: int) -> str:
    return f"{_SENTINEL_PREFIX}{counter}__"


def _field_for_sentinel(sentinel: str) -> str:
    # Recovered through token_fields in normal use; this fallback keeps malformed
    # internal specs from crashing later validation paths.
    return sentinel.removeprefix(_SENTINEL_PREFIX).removesuffix("__")


def _json_string_end(text: str, start: int) -> int:
    i = start + 1
    escaped = False
    while i < len(text):
        c = text[i]
        if escaped:
            escaped = False
        elif c == "\\":
            escaped = True
        elif c == '"':
            return i + 1
        i += 1
    raise ValueError(f"codec.html: unterminated JSON string at offset {start}")


def _carrier_field(fields: dict[str, str], path: str) -> str:
    if len(set(fields.values())) == 1:
        return next(iter(fields.values()))
    return path.replace("/", "_") or "__json"
