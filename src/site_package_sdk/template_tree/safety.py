"""Small cross-cutting safety/heuristics for the wrapper engine.

- ``is_volatile`` / ``value_profile``: *measure* per-page junk signals (nonce/csrf/
  random id) vs real data. They only report; whether a hole is marked volatile is
  the LLM's authoring decision, made from ``profile_codec_holes`` evidence (§5.5).
  Page bytes are always kept (§3.5).
"""

from __future__ import annotations

import math
import re

_TOKENISH = re.compile(r"\A[A-Za-z0-9_\-+/=.:]{10,}\Z")
_URLISH = ("/", "http://", "https://", "#", "?", "./", "../", "mailto:", "tel:")


def is_volatile(values: list[str]) -> bool:
    """True for high-entropy, all-distinct, word-free values (nonces/csrf/random ids)."""
    vals = [v.strip() for v in values]
    if len(vals) < 3 or len(set(vals)) != len(vals):
        return False
    return all(_random_token(v) for v in vals)


def url_shaped(values: list[str]) -> bool:
    """URL-shaped data is never volatile junk, however random it looks (§3.5)."""
    return any(v.startswith(_URLISH) or "/" in v for v in values)


def value_profile(values: list[str]) -> dict[str, object]:
    """The raw measurements behind is_volatile, reported for the LLM to judge (§5.5)."""
    vals = [v.strip() for v in values]
    return {
        "all_distinct": bool(vals) and len(set(vals)) == len(vals),
        "tokenish": bool(vals) and all(" " not in v and bool(_TOKENISH.match(v)) for v in vals),
        "alpha_and_digit": bool(vals) and all(any(c.isalpha() for c in v) and any(c.isdigit() for c in v) for v in vals),
        "entropy_min": round(min((_entropy(v) for v in vals), default=0.0), 3),
        "url_shaped": url_shaped(vals),
        "volatile_shaped": not url_shaped(vals) and is_volatile(vals),
    }


def _random_token(s: str) -> bool:
    if " " in s or not _TOKENISH.match(s):
        return False
    has_alpha = any(c.isalpha() for c in s)
    has_digit = any(c.isdigit() for c in s)
    return (has_alpha and has_digit) or _entropy(s) > 3.2


def _entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = {c: s.count(c) for c in set(s)}
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())
