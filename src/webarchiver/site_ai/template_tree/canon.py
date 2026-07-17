"""Canonical form for whitespace-tolerant anchor matching (§4.1).

The hot path keeps a compact run table instead of materialising a second full
page string or a per-character offset map. Each canonical run maps a canonical
span back to an original byte span: exact runs point at the original HTML, folded
whitespace runs are one canonical space over an arbitrary raw whitespace span,
and whitespace-only indentation between tags is represented by the gap between
adjacent runs. Anchors are searched over this virtual canonical stream; extracted
values are sliced from the original page via run boundaries.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from functools import lru_cache

from webarchiver.site_ai.template_tree.lex import tokenize


@dataclass(frozen=True, slots=True)
class CanonRun:
    start: int
    end: int
    raw_start: int
    raw_end: int
    folded_space: bool = False


@dataclass(frozen=True, slots=True)
class DepthToken:
    kind: str
    name: str
    depth: int
    canon_start: int
    canon_end: int
    raw_start: int
    raw_end: int
    matching_close_start: int | None = None
    matching_close_end: int | None = None
    attrs: tuple[tuple[str, str], ...] | None = ()


@dataclass(frozen=True, slots=True)
class TagAnchor:
    kind: str
    name: str
    attrs: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class AnchorMatch:
    start: int
    end: int


AnchorPattern = tuple[str | TagAnchor, ...]


@dataclass(frozen=True, slots=True)
class DepthIndex:
    tokens: tuple[DepthToken, ...]
    close_at: dict[int, int]
    close_end_at: dict[int, int]
    starts: tuple[int, ...]

    def close_start_after(self, open_inner_canon: int) -> int | None:
        return self.close_at.get(open_inner_canon)

    def close_end_after(self, open_inner_canon: int) -> int | None:
        return self.close_end_at.get(open_inner_canon)

    def token_at(self, canon_start: int) -> DepthToken | None:
        index = bisect_left(self.starts, canon_start)
        if index < len(self.tokens) and self.starts[index] == canon_start:
            return self.tokens[index]
        return None

    def iter_tokens(self, start: int, end: int):
        index = bisect_left(self.starts, start)
        while index < len(self.tokens):
            token = self.tokens[index]
            if token.canon_start >= end:
                return
            yield token
            index += 1


@dataclass(slots=True)
class Canon:
    html: str
    runs: tuple[CanonRun, ...]
    depth: DepthIndex             # §5.0: one-pass integer depth/offset side table, not a DOM tree
    _ends: tuple[int, ...]
    length: int

    @property
    def close_at(self) -> dict[int, int]:
        return self.depth.close_at

    @property
    def close_end_at(self) -> dict[int, int]:
        return self.depth.close_end_at

    def __len__(self) -> int:
        return self.length

    def raw(self, c0: int, c1: int) -> str:
        """Original bytes spanning canonical ``[c0, c1)`` (values come back verbatim, §4.2)."""
        return self.html[self.raw_offset(c0):self.raw_offset(c1)]

    def raw_offset(self, cpos: int) -> int:
        """Original byte boundary for a canonical index.

        At run boundaries this intentionally chooses the next run's raw start,
        matching the old offmap semantics: indentation dropped from the canonical
        stream belongs to the preceding rendered literal's residual, not to the
        following hole.
        """
        if cpos <= 0:
            return self.runs[0].raw_start if self.runs else len(self.html)
        if cpos >= self.length:
            return len(self.html)
        index = bisect_right(self._ends, cpos)
        run = self.runs[index]
        if cpos <= run.start or run.folded_space:
            return run.raw_start
        return run.raw_start + (cpos - run.start)

    def find(self, anchor: str, start: int = 0, end: int | None = None) -> int:
        """Find ``anchor`` in the virtual canonical stream without joining it."""
        if anchor == "":
            return max(0, start)
        end = self.length if end is None else min(end, self.length)
        start = max(0, start)
        if start >= end or len(anchor) > end - start:
            return -1
        lps = _kmp_lps(anchor)
        matched = 0
        for pos, ch in self.iter_chars(start, end):
            while matched and ch != anchor[matched]:
                matched = lps[matched - 1]
            if ch == anchor[matched]:
                matched += 1
                if matched == len(anchor):
                    return pos - len(anchor) + 1
        return -1

    def startswith(self, anchor: str, start: int, end: int | None = None) -> bool:
        if anchor == "":
            return True
        end = self.length if end is None else min(end, self.length)
        if start < 0 or start + len(anchor) > end:
            return False
        for index, (_pos, ch) in enumerate(self.iter_chars(start, start + len(anchor))):
            if ch != anchor[index]:
                return False
        return True

    def find_equivalent(self, pattern: AnchorPattern, start: int = 0, end: int | None = None) -> AnchorMatch | None:
        """Find a literal pattern while comparing complete HTML tags semantically."""
        if not pattern:
            return None
        end = self.length if end is None else min(end, self.length)
        start = max(0, start)
        first = pattern[0]
        if isinstance(first, TagAnchor):
            for token in self.depth.iter_tokens(start, end):
                if _tag_matches(first, token):
                    match = self._match_equivalent_at(pattern, token.canon_start, end)
                    if match is not None:
                        return match
            return None
        candidate = self.find(first, start, end)
        while candidate != -1:
            match = self._match_equivalent_at(pattern, candidate, end)
            if match is not None:
                return match
            candidate = self.find(first, candidate + 1, end)
        return None

    def _match_equivalent_at(self, pattern: AnchorPattern, start: int, end: int) -> AnchorMatch | None:
        cursor = start
        for part in pattern:
            if isinstance(part, str):
                if not self.startswith(part, cursor, end):
                    return None
                cursor += len(part)
                continue
            token = self.depth.token_at(cursor)
            if token is None or token.canon_end > end or not _tag_matches(part, token):
                return None
            cursor = token.canon_end
        return AnchorMatch(start, cursor)

    def iter_chars(self, start: int = 0, end: int | None = None):
        end = self.length if end is None else min(end, self.length)
        if not self.runs or start >= end:
            return
        index = self._run_index(start)
        while index < len(self.runs):
            run = self.runs[index]
            if run.start >= end:
                return
            c0 = max(start, run.start)
            c1 = min(end, run.end)
            if c0 < c1:
                if run.folded_space:
                    yield run.start, " "
                else:
                    raw = run.raw_start + (c0 - run.start)
                    for cpos in range(c0, c1):
                        yield cpos, self.html[raw]
                        raw += 1
            index += 1

    def to_text(self) -> str:
        """Materialise the canonical stream for tests and small template literals only."""
        chunks: list[str] = []
        for run in self.runs:
            chunks.append(" " if run.folded_space else self.html[run.raw_start:run.raw_end])
        return "".join(chunks)

    def _run_index(self, cpos: int) -> int:
        index = bisect_right(self._ends, cpos)
        return min(index, len(self.runs))


def canonicalize(html: str) -> Canon:
    runs: list[CanonRun] = []
    depth_tokens: list[DepthToken] = []
    canon_pos = 0
    raw = 0
    pre = 0                                  # <pre> nesting → keep its text verbatim
    depth = 0
    stack: list[tuple[str, int, int]] = []   # (open tag name, token index, canon pos just inside it)
    close_at: dict[int, int] = {}
    close_end_at: dict[int, int] = {}
    for tok in tokenize(html):
        if tok.kind == "open" and tok.name == "pre":
            pre += 1
        raw_start = raw
        before = canon_pos
        if tok.kind == "text" and pre == 0:
            canon_pos = _fold_text(tok.raw, raw, canon_pos, runs)
        else:
            canon_pos = _append_exact(runs, canon_pos, raw, raw + len(tok.raw))
        if tok.kind == "open":
            depth_tokens.append(DepthToken(
                tok.kind,
                tok.name,
                depth,
                before,
                canon_pos,
                raw_start,
                raw_start + len(tok.raw),
                attrs=_semantic_attrs(tok.attrs),
            ))
            stack.append((tok.name, len(depth_tokens) - 1, canon_pos))   # inner start = canon pos right after this open tag
            depth += 1
        elif tok.kind == "void":
            depth_tokens.append(DepthToken(
                tok.kind,
                tok.name,
                depth,
                before,
                canon_pos,
                raw_start,
                raw_start + len(tok.raw),
                attrs=_semantic_attrs(tok.attrs),
            ))
        elif tok.kind == "close":
            matched_index = None
            for k in range(len(stack) - 1, -1, -1):   # match by name; discard implicitly-closed inner frames
                if stack[k][0] == tok.name:
                    matched_index = stack[k][1]
                    close_at[stack[k][2]] = before
                    close_end_at[stack[k][2]] = canon_pos
                    del stack[k:]
                    depth = len(stack)
                    break
            close_depth = len(stack)
            depth_tokens.append(DepthToken(
                tok.kind,
                tok.name,
                close_depth,
                before,
                canon_pos,
                raw_start,
                raw_start + len(tok.raw),
            ))
            if matched_index is not None:
                open_tok = depth_tokens[matched_index]
                depth_tokens[matched_index] = DepthToken(
                    open_tok.kind,
                    open_tok.name,
                    open_tok.depth,
                    open_tok.canon_start,
                    open_tok.canon_end,
                    open_tok.raw_start,
                    open_tok.raw_end,
                    before,
                    canon_pos,
                    open_tok.attrs,
                )
        if tok.kind == "close" and tok.name == "pre" and pre:
            pre -= 1
        raw += len(tok.raw)
    frozen = tuple(runs)
    frozen_depth = tuple(depth_tokens)
    return Canon(
        html=html,
        runs=frozen,
        depth=DepthIndex(frozen_depth, close_at, close_end_at, tuple(token.canon_start for token in frozen_depth)),
        _ends=tuple(run.end for run in frozen),
        length=canon_pos,
    )


def _append_exact(runs: list[CanonRun], canon_pos: int, raw_start: int, raw_end: int) -> int:
    if raw_start == raw_end:
        return canon_pos
    runs.append(CanonRun(canon_pos, canon_pos + (raw_end - raw_start), raw_start, raw_end))
    return canon_pos + (raw_end - raw_start)


def _append_space(runs: list[CanonRun], canon_pos: int, raw_start: int, raw_end: int) -> int:
    runs.append(CanonRun(canon_pos, canon_pos + 1, raw_start, raw_end, folded_space=True))
    return canon_pos + 1


def _fold_text(text: str, base: int, canon_pos: int, runs: list[CanonRun]) -> int:
    has_non_space = any(not c.isspace() for c in text)
    if not has_non_space:
        return canon_pos
    i, n = 0, len(text)
    while i < n:
        if text[i].isspace():
            j = i
            while j < n and text[j].isspace():
                j += 1
            canon_pos = _append_space(runs, canon_pos, base + i, base + j)
            i = j
        else:
            j = i
            while j < n and not text[j].isspace():
                j += 1
            canon_pos = _append_exact(runs, canon_pos, base + i, base + j)
            i = j
    return canon_pos


def _semantic_attrs(attrs: tuple[tuple[str, str, str], ...]) -> tuple[tuple[str, str], ...] | None:
    names = [name for name, _value, _quote in attrs]
    if len(names) != len(set(names)):
        return None
    return tuple(sorted((name, value) for name, value, _quote in attrs))


def _tag_matches(expected: TagAnchor, observed: DepthToken) -> bool:
    return (
        observed.attrs is not None
        and observed.kind == expected.kind
        and observed.name == expected.name
        and observed.attrs == expected.attrs
    )


@lru_cache(maxsize=4096)
def _kmp_lps(pattern: str) -> tuple[int, ...]:
    lps = [0] * len(pattern)
    length = 0
    i = 1
    while i < len(pattern):
        if pattern[i] == pattern[length]:
            length += 1
            lps[i] = length
            i += 1
        elif length:
            length = lps[length - 1]
        else:
            i += 1
    return tuple(lps)


@lru_cache(maxsize=8192)
def canon_literal(literal: str, *, partial_tag_tail: bool = False) -> str:
    """Canonical form of a template literal (cached — literals are bounded and repeat)."""
    if partial_tag_tail:
        tail = re.match(r"\A([^<]*>)[ \t\r\n]+(?=<)", literal)
        if tail is not None:
            return canonicalize(tail.group(1)).to_text() + canonicalize(literal[tail.end():]).to_text()
    return canonicalize(literal).to_text()


@lru_cache(maxsize=8192)
def anchor_pattern(literal: str) -> AnchorPattern | None:
    """Compile complete tags in a literal into quote/order-insensitive signatures."""
    canon = canonicalize(literal)
    if not canon.depth.tokens:
        return None
    text = canon.to_text()
    parts: list[str | TagAnchor] = []
    cursor = 0
    for token in canon.depth.tokens:
        raw = literal[token.raw_start:token.raw_end]
        if not token.name or not raw.rstrip().endswith(">") or token.attrs is None:
            return None
        if token.canon_start > cursor:
            _append_pattern_text(parts, text[cursor:token.canon_start])
        parts.append(TagAnchor(token.kind, token.name, token.attrs))
        cursor = token.canon_end
    if cursor < len(text):
        _append_pattern_text(parts, text[cursor:])
    return tuple(parts)


def _append_pattern_text(parts: list[str | TagAnchor], text: str) -> None:
    if not text:
        return
    if parts and isinstance(parts[-1], str):
        parts[-1] += text
    else:
        parts.append(text)
