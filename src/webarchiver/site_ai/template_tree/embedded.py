"""Appendable registry for embedded structured data in <script> bodies (§8).

Detect + parse known carriers (JSON-LD, __NEXT_DATA__, init-state, generic JSON),
then ``align`` the parsed objects across pages the same way HTML is diffed:
constant leaves are template, varying leaves are data fields. Add a new carrier
by appending one ``Handler`` — the core never changes.
"""

from __future__ import annotations

import json
import re
from html import unescape as html_unescape
from dataclasses import dataclass
from json.decoder import JSONDecoder, scanstring
from typing import Callable

from webarchiver.site_ai.template_tree.lex import Tok

ProjectionTarget = tuple[tuple[object, ...], str]
DecodedProjectionTarget = tuple[str, tuple[ProjectionTarget, ...]]


@dataclass(frozen=True)
class Handler:
    name: str
    detect: Callable[[Tok], bool]
    parse: Callable[[str], object]


def _json_text(body: str):
    return _json_loads_maybe_unescape(body.strip())


def _json_loads_maybe_unescape(text: str):
    try:
        # numbers come back as their ORIGINAL token (1.0 vs 1 vs 1e3 preserved) — faithful projection (§4.3)
        return json.loads(text, parse_int=str, parse_float=str)
    except Exception:
        unescaped = html_unescape(text)
        if unescaped == text:
            return None
        try:
            return json.loads(unescaped, parse_int=str, parse_float=str)
        except Exception:
            return None


def _assigned_json(body: str):
    m = re.search(r"=\s*(\{.*\}|\[.*\])\s*;?\s*$", body.strip(), re.S)
    return _json_text(m.group(1)) if m else None


def _attr(tok: Tok, name: str) -> str:
    return tok.attr_map.get(name, "")


# Ordered; first match wins. Append new carriers here — nothing else changes.
HANDLERS: list[Handler] = [
    Handler("json", lambda t: False, _json_text),  # explicit data-wa--json authoring surface
    Handler("ld+json", lambda t: t.name == "script" and "ld+json" in _attr(t, "type"), _json_text),
    Handler("__NEXT_DATA__", lambda t: t.name == "script" and _attr(t, "id") == "__NEXT_DATA__", _json_text),
    Handler("init-state", lambda t: t.name == "script" and "application/json" in _attr(t, "type"), _json_text),
    Handler("generic-json", lambda t: t.name == "script" and not _attr(t, "src"), _assigned_json),
]

_ALIGNMENT_KEYS = frozenset(
    {
        "constant",
        "data_paths",
        "decode",
        "ignored_paths",
        "path_fields",
        "string_parts",
        "volatile_paths",
    }
)


def handler_names() -> frozenset[str]:
    return frozenset(handler.name for handler in HANDLERS)


def validate_alignment(align: object) -> None:
    """Validate one authored JSON projection before it reaches extraction."""

    if not isinstance(align, dict) or not align:
        raise ValueError("embedded alignment must be a non-empty object")
    unknown = sorted(set(align) - _ALIGNMENT_KEYS)
    if unknown:
        raise ValueError(f"embedded alignment has unknown key(s): {unknown}")

    constants = _alignment_mapping(align, "constant", values="any")
    data_paths = set(_alignment_paths(align, "data_paths"))
    decode_paths = set(_alignment_paths(align, "decode"))
    ignored_paths = set(_alignment_paths(align, "ignored_paths"))
    path_fields = _alignment_mapping(align, "path_fields")
    volatile_paths = _alignment_mapping(align, "volatile_paths")
    string_parts = _alignment_mapping(align, "string_parts", values="object")

    projected = set(path_fields) | set(string_parts)
    unprojected = sorted(projected - data_paths)
    if unprojected:
        raise ValueError(
            "embedded alignment field projections reference paths absent from "
            f"data_paths: {unprojected}"
        )
    duplicate_projection = sorted(set(path_fields) & set(string_parts))
    if duplicate_projection:
        raise ValueError(
            "embedded alignment paths cannot use both path_fields and string_parts: "
            f"{duplicate_projection}"
        )

    constant_paths = set(constants)
    volatile_path_set = set(volatile_paths)
    conflicting = sorted(
        (constant_paths & data_paths)
        | (constant_paths & volatile_path_set)
        | (data_paths & volatile_path_set)
    )
    if conflicting:
        raise ValueError(
            f"embedded alignment paths have conflicting roles: {conflicting}"
        )
    active_paths = constant_paths | data_paths | volatile_path_set | decode_paths
    ignored_active = sorted(ignored_paths & active_paths)
    if ignored_active:
        raise ValueError(
            f"embedded alignment ignored paths are still active: {ignored_active}"
        )

    for path, spec in string_parts.items():
        _validate_string_parts(path, spec)
    for path in active_paths:
        _validate_alignment_path(path, decode_paths)


def _alignment_paths(align: dict, key: str) -> tuple[str, ...]:
    value = align.get(key, [])
    if not isinstance(value, list):
        raise ValueError(f"embedded alignment {key} must be a list of strings")
    if any(not isinstance(path, str) or not path.strip() for path in value):
        raise ValueError(
            f"embedded alignment {key} must be a list of non-empty strings"
        )
    if len(value) != len(set(value)):
        raise ValueError(f"embedded alignment {key} contains duplicate paths")
    return tuple(value)


def _alignment_mapping(
    align: dict,
    key: str,
    *,
    values: str = "string",
) -> dict[str, object]:
    value = align.get(key, {})
    if not isinstance(value, dict):
        raise ValueError(f"embedded alignment {key} must be an object")
    for path, target in value.items():
        if not isinstance(path, str) or not path.strip():
            raise ValueError(
                f"embedded alignment {key} keys must be non-empty strings"
            )
        if values == "string" and (
            not isinstance(target, str) or not target.strip()
        ):
            raise ValueError(
                f"embedded alignment {key} values must be non-empty strings"
            )
        if values == "object" and not isinstance(target, dict):
            raise ValueError(f"embedded alignment {key} values must be objects")
    return value


def _validate_string_parts(path: str, spec: object) -> None:
    if not isinstance(spec, dict) or set(spec) != {"chunks"}:
        raise ValueError(
            f"embedded alignment string_parts for {path} must contain only chunks"
        )
    chunks = spec.get("chunks")
    if not isinstance(chunks, list) or not chunks:
        raise ValueError(
            f"embedded alignment string_parts for {path} must contain chunks"
        )
    field_indexes: list[int] = []
    for index, chunk in enumerate(chunks):
        if not isinstance(chunk, dict) or len(chunk) != 1:
            raise ValueError(
                f"embedded alignment string_parts for {path} chunks must contain "
                "exactly lit or field"
            )
        if "lit" in chunk and isinstance(chunk["lit"], str):
            continue
        if (
            "field" in chunk
            and isinstance(chunk["field"], str)
            and chunk["field"].strip()
        ):
            field_indexes.append(index)
            continue
        raise ValueError(
            f"embedded alignment string_parts for {path} chunks must contain "
            "a string lit or non-empty field"
        )
    if not field_indexes:
        raise ValueError(
            f"embedded alignment string_parts for {path} must extract a field"
        )
    for left, right in zip(field_indexes, field_indexes[1:]):
        if not any(
            isinstance(chunks[index].get("lit"), str) and chunks[index]["lit"]
            for index in range(left + 1, right)
        ):
            raise ValueError(
                f"embedded alignment string_parts for {path} fields need a literal separator"
            )


def _validate_alignment_path(path: str, decode_paths: set[str]) -> None:
    pieces = path.split("~")
    if len(pieces) > 3 or any(not piece for piece in pieces):
        raise ValueError(f"embedded alignment decode depth is invalid: {path}")
    for index, piece in enumerate(pieces):
        try:
            _parse_path(piece)
        except (ValueError, IndexError) as exc:
            raise ValueError(f"embedded alignment path is invalid: {path}") from exc
        if index and "~".join(pieces[:index]) not in decode_paths:
            raise ValueError(
                f"embedded alignment decoded path lacks its decode parent: {path}"
            )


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


def project_named(
    name: str,
    body: str,
    align: dict,
    *,
    projection_targets: tuple[ProjectionTarget, ...] | None = None,
    decoded_projection_targets: tuple[DecodedProjectionTarget, ...] | None = None,
) -> dict[str, object] | None:
    """Project only declared JSON paths from a carrier body.

    This is the hot-path reader for aligned JSON carriers (§5.1/§5.4): it walks the
    JSON text once, skips irrelevant subtrees without materialising them, preserves
    number tokens as source text, and then recursively projects declared
    double-encoded leaves under the ``~`` boundary.
    """
    source = _json_source(name, body)
    if source is None:
        return None
    targets = projection_targets if projection_targets is not None else compile_projection_targets(align)
    if not targets:
        return {}
    try:
        projected = _JsonProjector(source, targets=targets).project()
    except ValueError:
        return None
    decoded = _project_decoded_paths(projected, align, decoded_projection_targets=decoded_projection_targets)
    projected.update(decoded)
    return projected


def compile_projection_targets(align: dict) -> tuple[ProjectionTarget, ...]:
    return tuple((_parse_path(path), path) for path in sorted(_projection_paths(align)))


def compile_decoded_projection_targets(align: dict) -> tuple[DecodedProjectionTarget, ...]:
    decode_paths = sorted(
        {str(path) for path in align.get("decode", ()) or () if str(path).count("~") < 2},
        key=lambda path: (path.count("~"), path),
    )
    if not decode_paths:
        return ()
    requested = set(_aligned_paths(align))
    out: list[DecodedProjectionTarget] = []
    for base in decode_paths:
        suffixes = {
            path.removeprefix(base + "~")
            for path in requested
            if path.startswith(base + "~")
        }
        suffixes.update(
            path.removeprefix(base + "~")
            for path in decode_paths
            if path.startswith(base + "~")
        )
        inner_paths = sorted({suffix.split("~", 1)[0] for suffix in suffixes if suffix})
        if inner_paths:
            out.append((base, tuple((_parse_path(path), path) for path in inner_paths)))
    return tuple(out)


def _json_source(name: str, body: str) -> str | None:
    text = body.strip()
    if name == "generic-json":
        m = re.search(r"=\s*(\{.*\}|\[.*\])\s*;?\s*$", text, re.S)
        return m.group(1) if m else None
    return text


def _projection_paths(align: dict) -> set[str]:
    constant = align.get("constant") if isinstance(align.get("constant"), dict) else {}
    paths = {str(path) for path in constant}
    paths.update(str(path) for path in align.get("data_paths", ()) or ())
    paths.update(str(path).split("~", 1)[0] for path in align.get("decode", ()) or ())
    path_fields = align.get("path_fields") if isinstance(align.get("path_fields"), dict) else {}
    string_parts = align.get("string_parts") if isinstance(align.get("string_parts"), dict) else {}
    volatile_paths = align.get("volatile_paths") if isinstance(align.get("volatile_paths"), dict) else {}
    paths.update(str(path) for path in path_fields)
    paths.update(str(path) for path in string_parts)
    paths.update(str(path) for path in volatile_paths)
    paths.update([str(path).split("~", 1)[0] for path in paths if "~" in path])
    return {path for path in paths if path}


def _project_decoded_paths(
    projected: dict[str, object],
    align: dict,
    *,
    decoded_projection_targets: tuple[DecodedProjectionTarget, ...] | None = None,
) -> dict[str, object]:
    compiled = decoded_projection_targets if decoded_projection_targets is not None else compile_decoded_projection_targets(align)
    if not compiled:
        return {}
    out: dict[str, object] = {}
    for base, inner_targets in compiled:
        value = projected.get(base) if "~" not in base else out.get(base)
        source = _decoded_json_source(value)
        if source is None:
            continue
        try:
            inner = _JsonProjector(source, targets=inner_targets).project()
        except ValueError:
            continue
        out.update({f"{base}~{path}": val for path, val in inner.items()})
    return out


def _aligned_paths(align: dict) -> list[str]:
    paths: list[str] = []
    constant = align.get("constant") if isinstance(align.get("constant"), dict) else {}
    paths.extend(str(path) for path in constant)
    paths.extend(str(path) for path in align.get("data_paths", ()) or ())
    for key in ("path_fields", "string_parts", "volatile_paths"):
        value = align.get(key)
        if isinstance(value, dict):
            paths.extend(str(path) for path in value)
    return paths


def flatten(obj, decode_paths: frozenset[str] = frozenset()) -> list[tuple[str, object]]:
    """Leaf (json-path, value) pairs. ``decode_paths`` are string leaves known (from the
    cross-sample align gate) to be double-encoded JSON — they are decoded one more level and
    their inner leaves folded under a ``~`` boundary (§2 decode chain, ≤2)."""
    return list(_flatten_decoding(obj, decode_paths))


_MISSING = object()

# Embedded application state often carries rollout/experiment switches that are
# stable in the induction sample but legitimately differ between sessions. They
# are not page structure or useful record data; retaining them as JSON constants
# turns harmless A/B assignment changes into structural drift.
_OPERATIONAL_PATH_NAMES = frozenset(
    {
        "ab",
        "abtest",
        "abtests",
        "build_id",
        "buildid",
        "deployment_id",
        "deploymentid",
        "experiment",
        "experiments",
        "featureflag",
        "featureflags",
        "feature_flag",
        "feature_flags",
        "robots",
        "toggle",
        "toggles",
        "flags",
    }
)
_SENSITIVE_PATH_NAMES = frozenset(
    {
        "access_token",
        "apikey",
        "api_key",
        "authorization",
        "bearer",
        "cookie",
        "cookies",
        "credential",
        "credentials",
        "csrf",
        "csrf_token",
        "nonce",
        "password",
        "passwd",
        "private",
        "refresh_token",
        "secret",
        "session",
        "session_id",
        "set_cookie",
        "signature",
        "token",
    }
)
_TRANSPORT_PATH_NAMES = frozenset({"clientrealip", "useragent"})
_IDENTIFIER_PART_RE = re.compile(
    r"[A-Z]+(?=[A-Z][a-z]|[0-9]|\Z)|[A-Z]?[a-z]+|[0-9]+"
)


def _path_name_tokens(path: str) -> frozenset[str]:
    """Return whole and camel/snake-case identifier tokens for one JSON path."""
    tokens: set[str] = set()
    for identifier in re.findall(r"[A-Za-z][A-Za-z0-9_]*", str(path)):
        tokens.add(identifier.casefold())
        tokens.update(part.casefold() for part in _IDENTIFIER_PART_RE.findall(identifier))
    return frozenset(tokens)


def _is_operational_path(path: str) -> bool:
    tokens = _path_name_tokens(path)
    return any(
        token in _OPERATIONAL_PATH_NAMES
        or token.startswith(("abtest", "experiment", "featureflag"))
        for token in tokens
    )


def _is_sensitive_path(path: str) -> bool:
    tokens = _path_name_tokens(path)
    if any(token in _SENSITIVE_PATH_NAMES or token in _TRANSPORT_PATH_NAMES for token in tokens):
        return True
    return any(
        token.endswith("token")
        and any(
            context in tokens
            for context in ("api", "apiclient", "auth", "authorization", "client", "session")
        )
        for token in tokens
    )


def _prune_operational_paths(align_result: dict) -> dict:
    ignored = {
        str(path)
        for path in align_result.get("ignored_paths", ()) or ()
        if str(path)
    }
    constants = align_result.get("constant") if isinstance(align_result.get("constant"), dict) else {}
    data_paths = [str(path) for path in align_result.get("data_paths", ()) or ()]
    decode_paths = [str(path) for path in align_result.get("decode", ()) or ()]
    for path in (*constants.keys(), *data_paths, *decode_paths):
        if _is_operational_path(str(path)) or _is_sensitive_path(str(path)):
            ignored.add(str(path))
    align_result["constant"] = {
        str(path): value
        for path, value in constants.items()
        if str(path) not in ignored
    }
    align_result["data_paths"] = [path for path in data_paths if path not in ignored]
    align_result["decode"] = [path for path in decode_paths if path not in ignored]
    if ignored:
        align_result["ignored_paths"] = sorted(ignored)
    else:
        align_result.pop("ignored_paths", None)
    return align_result


def _looks_json(v: object) -> bool:
    return _decoded_json_source(v) is not None


def _decoded_json_source(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text[:1] in "{[":
        unescaped = html_unescape(text)
        return unescaped if unescaped != text and unescaped[:1] in "{[" else text
    unescaped = html_unescape(text)
    return unescaped if unescaped[:1] in "{[" else None


def align(objs: list[object]) -> dict:
    """JSON analog of the HTML diff: which leaf paths vary (data) vs are constant.

    A path present in some samples but not all is a (optional) data path, never silently
    dropped; JSON null is distinguished from absence via a sentinel. A string leaf that
    parses as JSON in EVERY sample is a double-encoded carrier (gated cross-sample, so a
    value that is merely *sometimes* JSON-shaped is not decoded): it is decoded one level
    and aligned recursively, its inner paths reported under ``<path>~<inner>``.
    """
    return _align(objs, depth=0)


def _align(objs: list[object], *, depth: int) -> dict:
    leaves = [dict(_flatten(o)) for o in objs]
    paths = {p for d in leaves for p in d}
    varying, constant, decode, ignored = [], {}, [], []
    for p in sorted(paths):
        vals = [d.get(p, _MISSING) for d in leaves]
        present = [v for v in vals if v is not _MISSING]
        if depth < 2 and len(present) == len(objs) and present and all(_looks_json(v) for v in present):
            inner = [_json_text(v) for v in present]
            if all(isinstance(o, (dict, list)) for o in inner):     # consistently double-encoded → decode chain
                sub = _align(inner, depth=depth + 1)
                decode.append(p)
                decode += [f"{p}~{ip}" for ip in sub["decode"]]
                varying += [f"{p}~{ip}" for ip in sub["data_paths"]]
                constant.update({f"{p}~{ip}": v for ip, v in sub["constant"].items()})
                ignored += [f"{p}~{ip}" for ip in sub.get("ignored_paths", ())]
                continue
        if any(v is _MISSING for v in vals):
            varying.append(p)                                # present in some-but-not-all → optional data path
        elif len({json.dumps(v, sort_keys=True) for v in vals}) > 1:
            varying.append(p)
        else:
            constant[p] = vals[0]
    result = {"data_paths": varying, "constant": constant, "decode": decode}
    if ignored:
        result["ignored_paths"] = ignored
    return _prune_operational_paths(result)


def _flatten_decoding(obj, decode_paths: frozenset[str], depth: int = 0, prefix: str = ""):
    for p, v in _flatten(obj):
        full_path = f"{prefix}{p}" if prefix else p
        if depth < 2 and full_path in decode_paths and isinstance(v, str):
            inner = _json_text(v)
            if isinstance(inner, (dict, list)):
                yield from _flatten_decoding(inner, decode_paths, depth + 1, prefix=f"{full_path}~")
                continue
        yield full_path, v


def _flatten(obj, prefix: str = ""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _flatten(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _flatten(v, f"{prefix}[{i}]")
    else:
        yield prefix, obj


_NUMBER_RE = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_PROJECT_DECODER = JSONDecoder(parse_int=str, parse_float=str)


class _JsonProjector:
    def __init__(
        self,
        source: str,
        paths: set[str] | None = None,
        *,
        targets: tuple[ProjectionTarget, ...] | None = None,
    ) -> None:
        self.source = source
        self.length = len(source)
        self.targets = dict(targets) if targets is not None else {_parse_path(path): path for path in paths or set()}
        self.target_prefixes = _target_prefixes(self.targets)
        self.out: dict[str, object] = {}

    def project(self) -> dict[str, object]:
        pos = self._value(self._ws(0), ())
        pos = self._ws(pos)
        if pos != self.length:
            raise ValueError("trailing JSON data")
        return self.out

    def _value(self, pos: int, path: tuple) -> int:
        pos = self._ws(pos)
        if pos >= self.length:
            raise ValueError("unexpected end of JSON")
        if path in self.targets:
            value, end = self._capture(pos)
            self.out[self.targets[path]] = value
            return end
        c = self.source[pos]
        if c == "{":
            return self._object(pos, path)
        if c == "[":
            return self._array(pos, path)
        return self._skip_scalar(pos)

    def _capture(self, pos: int) -> tuple[object, int]:
        try:
            value, end = _PROJECT_DECODER.raw_decode(self.source, pos)
        except json.JSONDecodeError as exc:
            raise ValueError("invalid JSON value") from exc
        return value, end

    def _object(self, pos: int, path: tuple) -> int:
        pos = self._ws(pos + 1)
        if self._peek(pos) == "}":
            return pos + 1
        while True:
            key, pos = self._string(pos)
            pos = self._ws(pos)
            if self._peek(pos) != ":":
                raise ValueError("expected object colon")
            child = (*path, key)
            pos = self._ws(pos + 1)
            if self._relevant(child):
                pos = self._value(pos, child)
            else:
                pos = self._skip(pos)
            pos = self._ws(pos)
            c = self._peek(pos)
            if c == "}":
                return pos + 1
            if c != ",":
                raise ValueError("expected object comma")
            pos = self._ws(pos + 1)

    def _array(self, pos: int, path: tuple) -> int:
        pos = self._ws(pos + 1)
        if self._peek(pos) == "]":
            return pos + 1
        index = 0
        while True:
            child = (*path, index)
            if self._relevant(child):
                pos = self._value(pos, child)
            else:
                pos = self._skip(pos)
            pos = self._ws(pos)
            c = self._peek(pos)
            if c == "]":
                return pos + 1
            if c != ",":
                raise ValueError("expected array comma")
            index += 1
            pos = self._ws(pos + 1)

    def _skip(self, pos: int) -> int:
        pos = self._ws(pos)
        c = self._peek(pos)
        if c == "{":
            pos = self._ws(pos + 1)
            if self._peek(pos) == "}":
                return pos + 1
            while True:
                pos = self._skip_string(pos)
                pos = self._ws(pos)
                if self._peek(pos) != ":":
                    raise ValueError("expected object colon")
                pos = self._skip(pos + 1)
                pos = self._ws(pos)
                c = self._peek(pos)
                if c == "}":
                    return pos + 1
                if c != ",":
                    raise ValueError("expected object comma")
                pos = self._ws(pos + 1)
        if c == "[":
            pos = self._ws(pos + 1)
            if self._peek(pos) == "]":
                return pos + 1
            while True:
                pos = self._skip(pos)
                pos = self._ws(pos)
                c = self._peek(pos)
                if c == "]":
                    return pos + 1
                if c != ",":
                    raise ValueError("expected array comma")
                pos = self._ws(pos + 1)
        return self._skip_scalar(pos)

    def _scalar(self, pos: int) -> tuple[object, int]:
        c = self._peek(pos)
        if c == '"':
            return self._string(pos)
        if self.source.startswith("true", pos):
            return True, pos + 4
        if self.source.startswith("false", pos):
            return False, pos + 5
        if self.source.startswith("null", pos):
            return None, pos + 4
        m = _NUMBER_RE.match(self.source, pos)
        if m:
            return m.group(0), m.end()
        raise ValueError("invalid JSON scalar")

    def _skip_scalar(self, pos: int) -> int:
        c = self._peek(pos)
        if c == '"':
            return self._skip_string(pos)
        if self.source.startswith("true", pos):
            return pos + 4
        if self.source.startswith("false", pos):
            return pos + 5
        if self.source.startswith("null", pos):
            return pos + 4
        m = _NUMBER_RE.match(self.source, pos)
        if m:
            return m.end()
        raise ValueError("invalid JSON scalar")

    def _string(self, pos: int) -> tuple[str, int]:
        if self._peek(pos) != '"':
            raise ValueError("expected JSON string")
        return scanstring(self.source, pos + 1)

    def _skip_string(self, pos: int) -> int:
        if self._peek(pos) != '"':
            raise ValueError("expected JSON string")
        pos += 1
        while pos < self.length:
            c = self.source[pos]
            if c == '"':
                return pos + 1
            if c == "\\":
                pos = self._skip_escape(pos)
                continue
            if ord(c) < 0x20:
                raise ValueError("invalid JSON string control character")
            pos += 1
        raise ValueError("unterminated JSON string")

    def _skip_escape(self, pos: int) -> int:
        pos += 1
        if pos >= self.length:
            raise ValueError("unterminated JSON escape")
        c = self.source[pos]
        if c in '"\\/bfnrt':
            return pos + 1
        if c != "u" or pos + 4 >= self.length:
            raise ValueError("invalid JSON escape")
        for ch in self.source[pos + 1:pos + 5]:
            if ch not in "0123456789abcdefABCDEF":
                raise ValueError("invalid JSON unicode escape")
        return pos + 5

    def _relevant(self, path: tuple) -> bool:
        return path in self.target_prefixes

    def _ws(self, pos: int) -> int:
        while pos < self.length and self.source[pos] in " \t\r\n":
            pos += 1
        return pos

    def _peek(self, pos: int) -> str:
        if pos >= self.length:
            raise ValueError("unexpected end of JSON")
        return self.source[pos]


def _parse_path(path: str) -> tuple:
    out: list[object] = []
    text = path.strip()
    if text.startswith("$."):
        text = text[2:]
    elif text.startswith("$"):
        text = text[1:].lstrip(".")
    if not text:
        return ()
    for chunk in text.split("."):
        while "[" in chunk:
            head, rest = chunk.split("[", 1)
            if head:
                out.append(head)
            idx, tail = rest.split("]", 1)
            out.append(int(idx))
            chunk = tail.lstrip(".")
        if chunk:
            out.append(chunk)
    return tuple(out)


def _target_prefixes(targets: dict[tuple, str]) -> frozenset[tuple]:
    prefixes: set[tuple] = set()
    for target in targets:
        for size in range(1, len(target) + 1):
            prefixes.add(target[:size])
    return frozenset(prefixes)
