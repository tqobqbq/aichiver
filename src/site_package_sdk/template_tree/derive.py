"""Derived fields by a closed vocabulary — no ``eval`` (§3.3).

A hole is ``stored`` (value read from the page) or ``derived`` (computed from
other fields). A derive is a small S-expression ``[fn, arg, ...]`` where each arg
is ``{"field": name}``, ``{"lit": value}`` or a nested call; ``fn`` is one of a
fixed, auditable set of pure string functions. There is no arbitrary expression
evaluation, so a derive is safe to accept from the LLM and to review in a diff.

``compile_spec`` is the single evaluation path for plans and relation scans.
``matches`` re-checks values with exact, normalized, numeric, or regex tolerance.
"""

from __future__ import annotations

import re
from datetime import datetime
from collections.abc import Callable
import json

from site_package_sdk.template_tree.embedded import _parse_path


# --- closed derive vocabulary: name -> pure fn over already-evaluated string args --- #
def _slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def _substr(s: str, start: str, end: str = "") -> str:
    return s[int(start):int(end)] if end != "" else s[int(start):]


def _number(s: str) -> str:
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return m.group() if m else ""


def _number_format(s: str, fmt: str) -> str:
    n = _number(s)
    return fmt % float(n) if n else ""


def _url_join(base: str, rel: str) -> str:
    return base.rstrip("/") + "/" + rel.lstrip("/")


def _eq(a: str, b: str) -> str:
    return a if a == b else ""


def _date_format(value: str, in_fmt: str, out_fmt: str) -> str:
    return datetime.strptime(value, in_fmt).strftime(out_fmt)


def _json_get(value: str, path: str) -> str:
    obj = json.loads(value)
    cur = obj
    for part in _parse_path(path):
        if isinstance(cur, dict):
            cur = cur[str(part)]
        elif isinstance(cur, list):
            cur = cur[int(part)]
        else:
            return ""
    if isinstance(cur, (dict, list)):
        return json.dumps(cur, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "" if cur is None else str(cur)


_VOCAB = {
    "eq": _eq,
    "identity": lambda s: s,
    "lower": lambda s: s.lower(),
    "upper": lambda s: s.upper(),
    "strip": lambda s: s.strip(),
    "concat": lambda *xs: "".join(xs),
    "slugify": _slugify,
    "substr": _substr,
    "number": _number,
    "number_format": _number_format,
    "date_format": _date_format,
    "url_join": _url_join,
    "json_get": _json_get,
}
_ARITY = {
    "eq": (2, 2),
    "identity": (1, 1),
    "lower": (1, 1),
    "upper": (1, 1),
    "strip": (1, 1),
    "concat": (0, None),
    "slugify": (1, 1),
    "substr": (2, 3),
    "number": (1, 1),
    "number_format": (2, 2),
    "date_format": (3, 3),
    "url_join": (2, 2),
    "json_get": (2, 2),
}


def vocabulary() -> dict[str, tuple[int, int | None]]:
    """The closed derive vocabulary with arities — prompt/tool listings generate from
    this so vocabulary extensions propagate without prompt edits (§5.5)."""
    return dict(_ARITY)


def validate_spec(spec) -> None:
    """Validate a derive S-expression without evaluating it."""
    if not isinstance(spec, list) or not spec:
        raise ValueError("derive fn must be a non-empty S-expression list")
    fn = spec[0]
    if fn not in _VOCAB:
        raise ValueError(f"unknown derive function: {fn!r}")
    minimum, maximum = _ARITY[fn]
    argc = len(spec) - 1
    if argc < minimum or (maximum is not None and argc > maximum):
        expected = str(minimum) if maximum == minimum else f"{minimum}..{maximum or '*'}"
        raise ValueError(f"derive function {fn!r} expects {expected} argument(s), got {argc}")
    for arg in spec[1:]:
        _validate_arg(arg)


def _validate_arg(arg) -> None:
    if isinstance(arg, list):
        validate_spec(arg)
        return
    if isinstance(arg, dict):
        keys = set(arg)
        if keys == {"field"} and str(arg.get("field") or "").strip():
            return
        if keys == {"lit"}:
            return
    raise ValueError("derive arguments must be nested calls, {'field': name}, or {'lit': value}")


def compile_spec(spec) -> Callable[[dict], str]:
    """Compile a derive S-expression to a pure record -> string callable."""
    validate_spec(spec)
    return _compile_call(spec)


def _compile_call(spec) -> Callable[[dict], str]:
    fn = _VOCAB[spec[0]]
    args = [_compile_arg(arg) for arg in spec[1:]]

    def call(record: dict) -> str:
        try:
            return str(fn(*(arg(record) for arg in args)))
        except Exception:
            return ""

    return call


def _compile_arg(arg) -> Callable[[dict], str]:
    if isinstance(arg, list):
        return _compile_call(arg)
    if "field" in arg:
        field = arg["field"]
        return lambda record: str(record.get(field, ""))
    value = str(arg["lit"])
    return lambda _record: value


_NUMERIC_TOL_RE = re.compile(r"\Anumeric(?:\s*(?:±|\+/-|\+-)\s*(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?))?\Z")


def valid_match_mode(mode: str) -> bool:
    return mode in {"exact", "normalized", "regex"} or _NUMERIC_TOL_RE.fullmatch(mode) is not None


def matches(expected: str, observed: str, *, mode: str = "exact", eps: float = 1e-9) -> bool:
    if mode == "exact":
        return expected == observed
    if mode == "normalized":
        return _norm(expected) == _norm(observed)
    numeric_eps = _numeric_epsilon(mode, eps)
    if numeric_eps is not None:
        a, b = _num(expected), _num(observed)
        return a is not None and b is not None and abs(a - b) <= numeric_eps
    if mode == "regex":
        try:
            return re.fullmatch(expected, observed) is not None
        except re.error:
            return False
    return False


def _norm(s: str) -> str:
    return " ".join(str(s).split()).casefold()


def _num(s: str):
    m = re.search(r"-?\d+(?:\.\d+)?", str(s))
    return float(m.group()) if m else None


def _numeric_epsilon(mode: str, default: float) -> float | None:
    match = _NUMERIC_TOL_RE.fullmatch(mode)
    if match is None:
        return None
    explicit = match.group(1)
    return default if explicit is None else float(explicit)
