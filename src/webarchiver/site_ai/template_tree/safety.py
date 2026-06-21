"""Small cross-cutting safety/heuristics for the wrapper engine.

- ``sanitize``: neutralise untrusted archived HTML at public service boundaries —
  strip script/style, event handlers, js: URIs. Codec rendering itself stays
  byte-faithful.
- ``is_volatile``: *classify* per-page junk (nonce/csrf/random id) vs real data. It only
  reports; the caller (``induce._is_volatile_values``) flags the hole volatile and never
  drops it — page bytes are always kept (§3.5).
"""

from __future__ import annotations

import math
import re

_SCRIPT_STYLE = re.compile(r"(?is)<(script|style)\b[^>]*>.*?</\1\s*>")
_BARE_SCRIPT_STYLE = re.compile(r"(?is)</?(?:script|style)\b[^>]*>")
_ON_ATTR = re.compile(r"""(?is)\s+on\w+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""")
_JS_URI = re.compile(r"""(?is)\b(href|src)\s*=\s*("|')?\s*(?:javascript|vbscript|data):[^\s"'>]*""")


def sanitize(html: str) -> str:
    """Defang archived HTML rendered raw (not a full sanitizer — covers the §10.3 vectors)."""
    html = _SCRIPT_STYLE.sub("", html)
    html = _BARE_SCRIPT_STYLE.sub("", html)
    html = _ON_ATTR.sub("", html)
    html = _JS_URI.sub(r"\1=\2", html)
    return html


_TOKENISH = re.compile(r"\A[A-Za-z0-9_\-+/=.:]{10,}\Z")


def is_volatile(values: list[str]) -> bool:
    """True for high-entropy, all-distinct, word-free values (nonces/csrf/random ids)."""
    vals = [v.strip() for v in values]
    if len(vals) < 3 or len(set(vals)) != len(vals):
        return False
    return all(_random_token(v) for v in vals)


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
