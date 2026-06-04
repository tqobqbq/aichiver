"""Derived fields (§9) + the one validator used at induce-time and runtime.

A hole is ``stored`` (value read from the record) or ``derived`` (computed from
other fields by a pure function — so the table keeps only one copy). The same
``validate`` runs over samples during induction and over live pages at runtime;
the match criterion is tolerant and per-field (exact → normalized → numeric → regex).
"""

from __future__ import annotations

import re


def resolve(hole, record: dict) -> str:
    """Value of a hole for rendering: stored → from record; derived → computed."""
    if not hole.derived_from:
        return str(record.get(hole.field, ""))
    env = {k: record.get(k, "") for k in hole.derived_from}
    return _eval(hole.derive_fn or "", env)


def _eval(expr: str, env: dict) -> str:
    # Pure, package-reviewed transform (design §9): no builtins, only source fields.
    try:
        return str(eval(expr, {"__builtins__": {}}, dict(env)))  # noqa: S307
    except Exception:
        return ""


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
