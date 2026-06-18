"""Canonical form for whitespace-tolerant anchor matching (§4.1).

One pass over the byte-faithful token stream folds *insignificant* whitespace so a
template induced from compact HTML still matches a prettified deploy (and vice
versa): runs of whitespace inside text collapse to a single space, and a text run
that is only whitespace (indentation between tags) is dropped. Tags, rawtext
(script/style/textarea/title) and ``<pre>`` keep their bytes verbatim. ``offmap``
maps every canonical index back to the original byte offset, so hole values are
sliced from the *original* page, not the folded form (§4.2).
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from webarchiver.site_ai.template_tree.lex import tokenize


@dataclass(slots=True)
class Canon:
    text: str               # canonical (whitespace-folded) form used for anchor matching
    offmap: list[int]       # offmap[k] = original byte offset of canonical char k; offmap[len] = len(html)
    html: str               # the original page, for byte-faithful value slicing
    close_at: dict          # canon index just after an open tag → canon index of its *matching* close (§5.0)

    def raw(self, c0: int, c1: int) -> str:
        """Original bytes spanning canonical ``[c0, c1)`` (values come back verbatim, §4.2)."""
        return self.html[self.offmap[c0]:self.offmap[c1]]


def canonicalize(html: str) -> Canon:
    out: list[str] = []
    off: list[int] = []
    raw = 0
    pre = 0                                  # <pre> nesting → keep its text verbatim
    stack: list[tuple[str, int]] = []        # depth index: (open tag name, canon pos just inside it)
    close_at: dict[int, int] = {}
    for tok in tokenize(html):
        if tok.kind == "open" and tok.name == "pre":
            pre += 1
        before = len(off)
        if tok.kind == "text" and pre == 0:
            _fold_text(tok.raw, raw, out, off)
        else:
            out.append(tok.raw)
            off.extend(range(raw, raw + len(tok.raw)))
        if tok.kind == "open":
            stack.append((tok.name, len(off)))   # inner start = canon pos right after this open tag
        elif tok.kind == "close":
            for k in range(len(stack) - 1, -1, -1):   # match by name; discard implicitly-closed inner frames
                if stack[k][0] == tok.name:
                    close_at[stack[k][1]] = before
                    del stack[k:]
                    break
        if tok.kind == "close" and tok.name == "pre" and pre:
            pre -= 1
        raw += len(tok.raw)
    off.append(len(html))                    # sentinel so a slice ending at len(text) maps cleanly
    return Canon("".join(out), off, html, close_at)


def _fold_text(text: str, base: int, out: list[str], off: list[int]) -> None:
    seg: list[str] = []
    seg_off: list[int] = []
    i, n = 0, len(text)
    while i < n:
        if text[i].isspace():
            j = i
            while j < n and text[j].isspace():
                j += 1
            seg.append(" ")
            seg_off.append(base + i)         # the collapsed run maps to its first byte
            i = j
        else:
            seg.append(text[i])
            seg_off.append(base + i)
            i += 1
    if any(c != " " for c in seg):           # drop whitespace-only runs (indentation between tags)
        out.extend(seg)
        off.extend(seg_off)


@lru_cache(maxsize=8192)
def canon_literal(literal: str) -> str:
    """Canonical form of a template literal (cached — literals are bounded and repeat)."""
    return canonicalize(literal).text
