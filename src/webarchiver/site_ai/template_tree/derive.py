"""Derived fields by a closed vocabulary — no ``eval`` (§3.3).

A hole is ``stored`` (value read from the page) or ``derived`` (computed from
other fields). A derive is a small S-expression ``[fn, arg, ...]`` where each arg
is ``{"field": name}``, ``{"lit": value}`` or a nested call; ``fn`` is one of a
fixed, auditable set of pure string functions. There is no arbitrary expression
evaluation, so a derive is safe to accept from the LLM and to review in a diff.

``validate``/``enforce`` are the §9 safety net: at induce time they confirm a
proposed relation holds across samples; at runtime they re-check it per page with
a tolerant per-field match (exact → normalized → numeric → regex).
"""

from __future__ import annotations

import re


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


_VOCAB = {
    "identity": lambda s: s,
    "lower": lambda s: s.lower(),
    "upper": lambda s: s.upper(),
    "strip": lambda s: s.strip(),
    "concat": lambda *xs: "".join(xs),
    "slugify": _slugify,
    "substr": _substr,
    "number": _number,
    "number_format": _number_format,
    "url_join": _url_join,
}  # date_format / json_get / cross-field equality land in Phase 4 with their carriers


def evaluate(spec, record: dict) -> str:
    """Evaluate a derive S-expression against a record; unknown fn or bad args → ""."""
    if not isinstance(spec, list) or not spec:
        return ""
    fn = _VOCAB.get(spec[0])
    if fn is None:
        return ""
    try:
        return str(fn(*[_arg(a, record) for a in spec[1:]]))
    except Exception:
        return ""


def _arg(a, record: dict) -> str:
    if isinstance(a, list):
        return evaluate(a, record)
    if isinstance(a, dict):
        if "field" in a:
            return str(record.get(a["field"], ""))
        if "lit" in a:
            return str(a["lit"])
    return ""


def resolve(hole, record: dict) -> str:
    """Value of a hole for rendering: stored → from record; derived → computed."""
    return evaluate(hole.derive, record) if hole.derive is not None else str(record.get(hole.field, ""))


def matches(expected: str, observed: str, *, mode: str = "exact", eps: float = 1e-9) -> bool:
    if mode == "exact":
        return expected == observed
    if mode == "normalized":
        return _norm(expected) == _norm(observed)
    if mode == "numeric":
        a, b = _num(expected), _num(observed)
        return a is not None and b is not None and abs(a - b) <= eps
    if mode == "regex":
        try:
            return re.fullmatch(expected, observed) is not None
        except re.error:
            return False
    return False


def validate(hole, record: dict, observed: str, *, mode: str = "exact") -> bool:
    """True iff the derivation reproduces the observed value (the §9 safety net)."""
    return matches(resolve(hole, record), observed, mode=mode)


_POLICIES = ("hard_fail", "fallback_store", "warn", "re_derive")


def enforce(hole, record: dict, observed: str, *, mode: str = "exact", policy: str = "hard_fail") -> str:
    """Validate a derived field; on mismatch return the §9 action for the chosen policy.

    Returns ``"ok"`` when it holds, else one of hard_fail | fallback_store | warn | re_derive.
    The criterion (mode) and the policy are the LLM/spec's call (§9).
    """
    if validate(hole, record, observed, mode=mode):
        return "ok"
    return policy if policy in _POLICIES else "hard_fail"


def _norm(s: str) -> str:
    return " ".join(str(s).split()).casefold()


def _num(s: str):
    m = re.search(r"-?\d+(?:\.\d+)?", str(s))
    return float(m.group()) if m else None
