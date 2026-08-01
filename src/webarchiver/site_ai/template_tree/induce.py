"""Deterministic template induction by token diff (no LLM).

Tokenise each same-template page (§lex), align the streams by LCS, and read off
the wrapper: cross-page-constant runs become FIXED literals; runs that vary
become holes; repeated units become iterators; present-in-some runs become
optionals. Production emits one maximal template; repeated incompatible DOM
regions become local ``oneof`` holes. See §3 of
docs/g3-template-wrapper-render-extraction-design.md.
"""

from __future__ import annotations

import copy
import gc
import hashlib
import re
import statistics
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from threading import RLock
from typing import Callable, Iterable
from urllib.parse import urlparse

from webarchiver.site_ai.template_tree import embedded
from webarchiver.site_ai.template_tree.canon import canon_literal
from webarchiver.site_ai.template_tree.lex import Tok, tokenize
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.relations import collapse_exact_equal_fields

_ITER_MIN = 3              # a unit repeating >= this in any one page is an iterator outright
_ITER_MIN_VARYING = 2      # >= this, plus a per-page count that varies across pages, is also an iterator
_CLUSTER_JACCARD = 0.7
_MIN_SAMPLES = 5       # below this, confidence is scaled down
_ENVELOPE_MIN_ANCHOR = 64
_ENVELOPE_STRUCTURAL_MIN_ANCHOR = 48
_ENVELOPE_MAX_GAP_RATIO = 0.6
_ENVELOPE_EVIDENCE_LIMIT = 6
_CONSERVATIVE_HOLE_THRESHOLD = 128
_ENVELOPE_INTERIOR_FRACTIONS = (1 / 3, 1 / 2, 2 / 3)
_ENVELOPE_STRUCTURAL_ATTRS = frozenset({
    "align", "bgcolor", "border", "cellpadding", "cellspacing", "class",
    "clear", "colspan", "dir", "frame", "height", "lang", "nowrap",
    "rowspan", "rules", "scope", "style", "summary", "target", "valign",
    "width", "xml:lang",
})

# Local hybrid islands use a smaller structural vocabulary than the broad
# conservative envelope.  Dynamic attributes therefore stay inside the rich
# surrounding region instead of becoming two-sample literals.
_HYBRID_STRUCTURAL_ATTRS = frozenset({
    "align", "cellpadding", "cellspacing", "class", "colspan", "dir",
    "lang", "rel", "role", "rowspan", "scope", "type", "valign",
    "width", "xml:lang",
})
_HYBRID_KEYED_ROW_CANDIDATE_LIMIT = 1
_HYBRID_LOCAL_MIN_ANCHOR = 48
_HYBRID_LOCAL_ANCHOR_LIMIT = 4
_HYBRID_LOCAL_DOMINANT_PRESENCE = 0.8
_SPARSE_LCS_MYERS_FAST_DISTANCE = 160
_SPARSE_LCS_MATCH_DENSITY = 64
_SPARSE_LCS_MATCH_LIMIT = 1_000_000
_MYERS_LCS_TRACE_DISTANCE_LIMIT = 1_024
_INDUCTION_GC_LOCK = RLock()


@contextmanager
def _induction_gc_guard():
    """Keep cyclic GC out of deep, allocation-heavy induction stacks.

    CPython may otherwise start a collection inside nested hybrid construction
    while large tracked token graphs from earlier runs are still pending.  The
    process-global GC switch is serialized, restored exactly, and refcounting
    remains active throughout; normal collection resumes between inductions.
    """
    with _INDUCTION_GC_LOCK:
        was_enabled = gc.isenabled()
        if was_enabled:
            gc.disable()
        try:
            yield
        finally:
            if was_enabled:
                gc.enable()


# --------------------------------------------------------------------------- #
# Iterator pre-pass: collapse repeated sibling units into one ITER token
# --------------------------------------------------------------------------- #
_ITER_IDENTITY_ATTRS = frozenset({
    "as",
    "hreflang",
    "http-equiv",
    "itemprop",
    "media",
    "name",
    "property",
    "rel",
    "role",
    "type",
})
_ITER_RESOURCE_ATTRS = {"link": frozenset({"href"}), "script": frozenset({"src"})}
_LINK_RESOURCE_RELATIONS = frozenset({
    "dns-prefetch",
    "icon",
    "manifest",
    "modulepreload",
    "preconnect",
    "prefetch",
    "preload",
    "stylesheet",
})
_RESOURCE_PATH_COMPONENTS = frozenset(
    {"_next", "asset", "assets", "build", "chunk", "chunks", "dist", "static"}
)
_RESOURCE_FINGERPRINT_RE = re.compile(r"(?i)(?:^|[._/-])[0-9a-f]{8,}(?=[._/-]|$)")


@dataclass(frozen=True, slots=True)
class _IterPattern:
    sig: tuple
    separator_sig: tuple | None
    parent: tuple
    before: tuple | None
    after: tuple | None


@dataclass(slots=True)
class _Iter:
    """A collapsed repeat run: ``units`` are the per-instance token slices."""

    pattern: _IterPattern
    units: list[list[Tok]]
    separators: list[list[Tok]] = field(default_factory=list)

    @property
    def key(self) -> tuple:
        return ("iter", self.pattern)


@dataclass(slots=True)
class _StructuralChoice:
    """A certified local DOM choice promoted to one ``oneof`` hole."""

    arms: list[tuple[str, Template]]
    evidence: list[dict[str, object]]


@dataclass(slots=True)
class _StructuralVar:
    """An unresolved DOM replacement kept losslessly as one rich value."""

    samples: tuple[str, ...]
    reason: str
    evidence: list[dict[str, object]]


@dataclass(slots=True)
class _Node:
    item: Tok | _Iter
    key: tuple


def _unit_sig(unit: list[Tok]) -> tuple:
    return tuple(_iter_token_key(tok) for tok in unit)


def _iter_token_key(tok: Tok) -> tuple:
    if tok.kind not in {"open", "void"}:
        return tok.key
    resource_attrs = _ITER_RESOURCE_ATTRS.get(tok.name, ())
    rel_tokens = _html_space_tokens(tok.attr_map.get("rel", ""))
    # Navigational and alternate link targets are page data. Their rel/type/
    # hreflang shape identifies the node, while href must align and relax to a
    # value hole. Only fetchable resource relations use href to distinguish
    # otherwise-identical sibling resources during alignment.
    resource_link = tok.name == "link" and bool(
        rel_tokens & _LINK_RESOURCE_RELATIONS
    )
    if tok.name == "link" and not resource_link:
        resource_attrs = ()
    attrs = []
    for name, value, _quote in tok.attrs:
        if name.startswith("data-wa--") or (
            name not in _ITER_IDENTITY_ATTRS and name not in resource_attrs
        ):
            continue
        if name == "rel":
            value = (
                "canonical"
                if tok.name == "link" and "canonical" in rel_tokens
                else " ".join(sorted(_html_space_tokens(value)))
            )
        attrs.append((name, value))
    names = [name for name, _value, _quote in tok.attrs if not name.startswith("data-wa--")]
    if len(names) == len(set(names)):
        attrs.sort()
    return tok.kind, tok.name, tok.classes, tuple(attrs)


def _html_space_tokens(value: str) -> frozenset[str]:
    return frozenset(
        token.casefold()
        for token in re.split(r"[\t\n\f\r ]+", value.strip())
        if token
    )


def _balanced(unit: list[Tok]) -> bool:
    depth = 0
    for t in unit:
        if t.kind == "open":
            depth += 1
        elif t.kind == "close":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0 and unit and unit[0].kind in ("open", "void")


def _candidate_patterns(pages: list[list[Tok]]) -> set[_IterPattern]:
    """Repeated sibling patterns with cross-page evidence in the same local region."""
    if len(pages) < 2:
        return set()
    proposed = {run.pattern for page in pages for run in _repeat_runs(page)}
    indexed_pages = [
        (
            page,
            _parent_contexts(page),
            tuple(_iter_token_key(token) for token in page),
        )
        for page in pages
    ]
    out: set[_IterPattern] = set()
    for pattern in proposed:
        observations = [
            _pattern_observation(page, contexts, keys, pattern)
            for page, contexts, keys in indexed_pages
        ]
        counts = [count for count, _tail in observations]
        present = [count for count in counts if count]
        if len(present) < 2:
            continue
        tails = [tail for _count, tail in observations]
        if (
            max(present) >= _ITER_MIN
            or len(set(present)) > 1
            or len({tail for tail in tails if tail is not None}) > 1
        ):
            out.add(pattern)
    return out


@dataclass(frozen=True, slots=True)
class _RepeatRun:
    pattern: _IterPattern
    start: int
    width: int
    count: int
    separator_width: int = 0


def _repeat_runs(toks: list[Tok]) -> list[_RepeatRun]:
    contexts = _parent_contexts(toks)
    keys = tuple(_iter_token_key(tok) for tok in toks)
    depths, positions, next_lower = _balance_index(toks)
    runs: list[_RepeatRun] = []
    n, i = len(toks), 0
    while i < n:
        separated = _separator_repeat_run(toks, keys, contexts, depths, positions, next_lower, i)
        if separated is not None:
            runs.append(separated)
            i = _repeat_run_end(separated)
            continue
        max_width = (n - i) // _ITER_MIN_VARYING
        if max_width <= 0 or toks[i].kind not in {"open", "void"}:
            i += 1
            continue
        ends = positions[depths[i]]
        first = bisect_right(ends, i)
        stop = bisect_left(ends, min(i + max_width + 1, next_lower[i]))
        for position in range(first, stop):
            end = ends[position]
            width = end - i
            count = _key_repeat_count(keys, i, width)
            if count < _ITER_MIN_VARYING:
                continue
            repeated_end = i + width * count
            pattern = _IterPattern(
                sig=keys[i:end],
                separator_sig=None,
                parent=contexts[i],
                before=toks[i - 1].key if i else None,
                after=_repeat_after(toks, repeated_end, keys[i:end]),
            )
            runs.append(_RepeatRun(pattern, i, width, count))
            i = repeated_end
            break
        else:
            i += 1
    return runs


def _separator_repeat_run(
    toks: list[Tok],
    keys: tuple[tuple, ...],
    contexts: list[tuple],
    depths: list[int],
    positions: dict[int, list[int]],
    next_lower: list[int],
    start: int,
) -> _RepeatRun | None:
    """Recognise the canonical sibling grammar ``item (separator item)+``."""
    if start >= len(toks) or toks[start].kind not in {"open", "void"}:
        return None
    ends = positions[depths[start]]
    item_position = bisect_right(ends, start)
    if item_position >= len(ends):
        return None
    item_end = ends[item_position]
    if item_end >= next_lower[start] or item_end >= len(toks):
        return None
    separator_position = bisect_right(ends, item_end)
    if separator_position >= len(ends):
        return None
    separator_end = ends[separator_position]
    if separator_end >= next_lower[start] or separator_end >= len(toks):
        return None
    item_sig = keys[start:item_end]
    separator_sig = keys[item_end:separator_end]
    if not item_sig or not separator_sig or item_sig == separator_sig:
        return None
    count, end = _separator_repeat_count(keys, start, item_sig, separator_sig)
    if count < _ITER_MIN_VARYING:
        return None
    # A remaining separator-shaped sibling means the source ends in a trailing
    # separator.  That is an ``AB`` item run, not ``A (B A)*``.
    if keys[end:end + len(separator_sig)] == separator_sig:
        return None
    return _RepeatRun(
        pattern=_IterPattern(
            sig=item_sig,
            separator_sig=separator_sig,
            parent=contexts[start],
            before=toks[start - 1].key if start else None,
            after=toks[end].key if end < len(toks) else None,
        ),
        start=start,
        width=len(item_sig),
        count=count,
        separator_width=len(separator_sig),
    )


def _separator_repeat_count(
    keys: tuple[tuple, ...],
    start: int,
    item_sig: tuple,
    separator_sig: tuple,
) -> tuple[int, int]:
    if keys[start:start + len(item_sig)] != item_sig:
        return 0, start
    count = 1
    end = start + len(item_sig)
    while (
        keys[end:end + len(separator_sig)] == separator_sig
        and keys[
            end + len(separator_sig):end + len(separator_sig) + len(item_sig)
        ] == item_sig
    ):
        count += 1
        end += len(separator_sig) + len(item_sig)
    return count, end


def _repeat_run_end(run: _RepeatRun) -> int:
    if not run.separator_width:
        return run.start + run.width * run.count
    return run.start + run.width * run.count + run.separator_width * (run.count - 1)


def _balance_index(toks: list[Tok]) -> tuple[list[int], dict[int, list[int]], list[int]]:
    """Index exactly the spans accepted by ``_balanced`` without rescanning each width."""
    depths = [0]
    positions: defaultdict[int, list[int]] = defaultdict(list)
    positions[0].append(0)
    for index, tok in enumerate(toks, 1):
        delta = 1 if tok.kind == "open" else -1 if tok.kind == "close" else 0
        depths.append(depths[-1] + delta)
        positions[depths[-1]].append(index)

    next_lower = [len(depths)] * len(depths)
    stack: list[int] = []
    for index in range(len(depths) - 1, -1, -1):
        while stack and depths[stack[-1]] >= depths[index]:
            stack.pop()
        if stack:
            next_lower[index] = stack[-1]
        stack.append(index)
    return depths, positions, next_lower


def _key_repeat_count(keys: tuple[tuple, ...], start: int, width: int) -> int:
    signature = keys[start:start + width]
    count, end = 0, start
    while end + width <= len(keys) and keys[end:end + width] == signature:
        count += 1
        end += width
    return count


def _pattern_count(toks: list[Tok], pattern: _IterPattern) -> int:
    contexts = _parent_contexts(toks)
    keys = tuple(_iter_token_key(tok) for tok in toks)
    return _pattern_observation(toks, contexts, keys, pattern)[0]


def _pattern_observation(
    toks: list[Tok],
    contexts: list[tuple],
    keys: tuple[tuple, ...],
    pattern: _IterPattern,
) -> tuple[int, int | None]:
    width = len(pattern.sig)
    best = (0, None)
    for i in range(len(toks) - width + 1):
        if contexts[i] != pattern.parent or keys[i:i + width] != pattern.sig:
            continue
        if pattern.separator_sig is None:
            count = _key_repeat_count(keys, i, width)
            end = i + width * count
        else:
            count, end = _separator_repeat_count(
                keys,
                i,
                pattern.sig,
                pattern.separator_sig,
            )
            if keys[end:end + len(pattern.separator_sig)] == pattern.separator_sig:
                continue
        observed = _IterPattern(
            sig=pattern.sig,
            separator_sig=pattern.separator_sig,
            parent=contexts[i],
            before=toks[i - 1].key if i else None,
            after=(
                _repeat_after(toks, end, pattern.sig)
                if pattern.separator_sig is None
                else toks[end].key if end < len(toks) else None
            ),
        )
        if observed == pattern:
            tail = (
                _proper_prefix_tail_width(toks, end, pattern.sig)
                if pattern.separator_sig is None
                else 0
            )
            if count > best[0]:
                best = count, tail
    return best


def _pattern(
    toks: list[Tok],
    contexts: list[tuple],
    start: int,
    width: int,
    count: int,
) -> _IterPattern:
    end = start + width * count
    return _IterPattern(
        sig=_unit_sig(toks[start:start + width]),
        separator_sig=None,
        parent=contexts[start],
        before=toks[start - 1].key if start else None,
        after=_repeat_after(toks, end, _unit_sig(toks[start:start + width])),
    )


def _repeat_after(toks: list[Tok], end: int, signature: tuple) -> tuple | None:
    """Context after a run, ignoring one optional proper-prefix tail."""
    end += _proper_prefix_tail_width(toks, end, signature)
    return toks[end].key if end < len(toks) else None


def _proper_prefix_tail_width(toks: list[Tok], end: int, signature: tuple) -> int:
    remaining = len(toks) - end
    for width in range(min(len(signature) - 1, remaining), 0, -1):
        if _unit_sig(toks[end:end + width]) == signature[:width]:
            return width
    return 0


def _pattern_tail_width(toks: list[Tok], pattern: _IterPattern) -> int | None:
    contexts = _parent_contexts(toks)
    keys = tuple(_iter_token_key(tok) for tok in toks)
    return _pattern_observation(toks, contexts, keys, pattern)[1]


def _parent_contexts(toks: list[Tok]) -> list[tuple]:
    stack: list[Tok] = []
    contexts: list[tuple] = []
    for tok in toks:
        contexts.append(tuple((item.name, item.classes) for item in stack[-3:]))
        if tok.kind == "open":
            stack.append(tok)
        elif tok.kind == "close":
            match = next((i for i in range(len(stack) - 1, -1, -1) if stack[i].name == tok.name), None)
            if match is not None:
                del stack[match:]
    return contexts


def _count_reps(toks: list[Tok], i: int, w: int) -> int:
    sig = _unit_sig(toks[i:i + w])
    reps, j = 0, i
    while j + w <= len(toks) and _unit_sig(toks[j:j + w]) == sig:
        reps += 1
        j += w
    return reps


def _collapse(toks: list[Tok], patterns: set[_IterPattern]) -> list[_Node]:
    """Collapse only occurrences in the local region that established the pattern."""
    contexts = _parent_contexts(toks)
    alignment_contexts = _alignment_contexts(toks)
    if not patterns:
        return [_Node(tok, _alignment_key(tok, alignment_contexts[i])) for i, tok in enumerate(toks)]
    keys = tuple(_iter_token_key(tok) for tok in toks)
    leads: dict[int, set[tuple]] = {}
    indexed: dict[tuple, _IterPattern] = {}
    for pattern in patterns:
        width = len(pattern.sig)
        lead = pattern.parent, pattern.before, pattern.sig, pattern.separator_sig
        leads.setdefault(width, set()).add(lead)
        indexed[(width, lead, pattern.after)] = pattern
    widths = sorted(leads, reverse=True)
    out: list[_Node] = []
    n, i = len(toks), 0
    while i < n:
        hit: tuple[int, int, _IterPattern] | None = None
        before = toks[i - 1].key if i else None
        for separated in (True, False):
            for width in widths:
                if i + width > n:
                    continue
                matching_separators = {
                    lead[3]
                    for lead in leads[width]
                    if lead[:3] == (contexts[i], before, keys[i:i + width])
                    and (lead[3] is not None) == separated
                }
                for separator_sig in sorted(matching_separators, key=repr):
                    lead = contexts[i], before, keys[i:i + width], separator_sig
                    if separator_sig is None:
                        count = _key_repeat_count(keys, i, width)
                        end = i + width * count
                    else:
                        count, end = _separator_repeat_count(
                            keys,
                            i,
                            keys[i:i + width],
                            separator_sig,
                        )
                        if keys[end:end + len(separator_sig)] == separator_sig:
                            continue
                    after = (
                        _repeat_after(toks, end, keys[i:i + width])
                        if separator_sig is None
                        else toks[end].key if end < n else None
                    )
                    pattern = indexed.get((width, lead, after))
                    if pattern is not None:
                        hit = width, count, pattern
                        break
                if hit is not None:
                    break
            if hit is not None:
                break
        if hit is None:
            out.append(_Node(toks[i], _alignment_key(toks[i], alignment_contexts[i])))
            i += 1
            continue
        width, count, pattern = hit
        if pattern.separator_sig is None:
            units = [toks[start:start + width] for start in range(i, i + width * count, width)]
            separators: list[list[Tok]] = []
            end = i + width * count
        else:
            separator_width = len(pattern.separator_sig)
            units = []
            separators = []
            cursor = i
            for item_index in range(count):
                units.append(toks[cursor:cursor + width])
                cursor += width
                if item_index + 1 < count:
                    separators.append(toks[cursor:cursor + separator_width])
                    cursor += separator_width
            end = cursor
        item = _Iter(pattern=pattern, units=units, separators=separators)
        out.append(_Node(item, item.key))
        i = end
    return out


def _alignment_key(tok: Tok, parent: tuple) -> tuple:
    return _iter_token_key(tok), parent


def _alignment_contexts(toks: list[Tok]) -> list[tuple]:
    stack: list[tuple[Tok, int]] = []
    counters: list[Counter[tuple]] = [Counter()]
    contexts: list[tuple] = []
    for tok in toks:
        sibling_key = tok.kind, tok.name, tok.classes
        ordinal = counters[-1][sibling_key]
        path = tuple(
            (item.name, item.classes, index if item.name in {"td", "th"} else 0)
            for item, index in stack[-4:]
        )
        own_ordinal = ordinal if tok.name in {"td", "th"} and stack and stack[-1][0].name == "tr" else 0
        contexts.append((path, own_ordinal))
        if tok.kind == "open":
            counters[-1][sibling_key] += 1
            stack.append((tok, ordinal))
            counters.append(Counter())
        elif tok.kind == "void":
            counters[-1][sibling_key] += 1
        elif tok.kind == "close":
            match = next((i for i in range(len(stack) - 1, -1, -1) if stack[i][0].name == tok.name), None)
            if match is not None:
                del stack[match:]
                del counters[match + 1:]
        else:
            counters[-1][sibling_key] += 1
    return contexts


# --------------------------------------------------------------------------- #
# N-way LCS merge
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class _Slot:
    item: Tok | _Iter
    align_key: tuple
    present_on: set[int] = field(default_factory=set)
    page_items: dict[int, Tok | _Iter] = field(default_factory=dict)
    raws: list[str] = field(default_factory=list)        # token raws (FIXED vs var)
    attrsets: list[tuple] = field(default_factory=list)  # per-page attrs (tags)
    units: list[list[Tok]] = field(default_factory=list)  # iter: all instances, all pages
    separators: list[list[Tok]] = field(default_factory=list)  # iter: fixed between-item slices
    counts: list[int] = field(default_factory=list)       # iter: per-page item count
    blocks: list[str] = field(default_factory=list)       # iter: original repeated block per present page

    @property
    def key(self) -> tuple:
        return self.align_key

    @property
    def present(self) -> int:
        return len(self.present_on)


def _iter_raw(item: _Iter) -> str:
    out: list[str] = []
    for index, unit in enumerate(item.units):
        if index and len(item.separators) == len(item.units) - 1:
            out.extend(token.raw for token in item.separators[index - 1])
        out.extend(token.raw for token in unit)
    return "".join(out)


def _slot(node: _Node, page_index: int) -> _Slot:
    x = node.item
    s = _Slot(
        item=x,
        align_key=node.key,
        present_on={page_index},
        page_items={page_index: x},
    )
    if isinstance(x, _Iter):
        s.units = list(x.units)
        s.separators = list(x.separators)
        s.counts = [len(x.units)]
        s.blocks = [_iter_raw(x)]
    else:
        s.raws = [x.raw]
        if x.kind in ("open", "void"):
            s.attrsets = [x.attrs]
    return s


def _absorb(s: _Slot, node: _Node, page_index: int) -> None:
    x = node.item
    s.present_on.add(page_index)
    s.page_items[page_index] = x
    if isinstance(x, _Iter):
        s.units.extend(x.units)
        s.separators.extend(x.separators)
        s.counts.append(len(x.units))
        s.blocks.append(_iter_raw(x))
    else:
        s.raws.append(x.raw)
        if x.kind in ("open", "void"):
            s.attrsets.append(x.attrs)


class _LcsBudgetExceeded(RuntimeError):
    """The exact incremental matcher encountered a deliberately bounded shape."""


def _myers_lcs(
    a: list[tuple],
    b: list[tuple],
    *,
    max_distance: int | None = None,
) -> list[tuple[int, int]] | None:
    """Myers alignment, returning ``None`` when a distance bound is exceeded."""
    n, m = len(a), len(b)
    if n == 0 or m == 0:
        return []
    off = n + m
    stop = off if max_distance is None else min(off, max_distance)
    v = [0] * (2 * off + 1)
    trace: list[list[int]] = []
    for d in range(stop + 1):
        trace.append(v[off - d:off + d + 1])
        for k in range(-d, d + 1, 2):
            if k == -d or (k != d and v[off + k - 1] < v[off + k + 1]):
                x = v[off + k + 1]                  # extend the snake downward (skip b[y])
            else:
                x = v[off + k - 1] + 1              # extend rightward (skip a[x])
            y = x - k
            while x < n and y < m and a[x] == b[y]:
                x += 1
                y += 1
            v[off + k] = x
            if x >= n and y >= m:
                return _backtrack(trace, n, m)
    return None


def _lcs(a: list[tuple], b: list[tuple]) -> list[tuple[int, int]]:
    """Matched ``(i, j)`` index pairs of a longest common subsequence — Myers O(ND).

    For same-template pages the edit distance ``D`` is small, so this is near-linear.
    Trace rows retain only the active ``[-d, d]`` diagonals, using O(D²) backtracking
    memory instead of copying the full O(N+M) frontier for every edit distance.  A
    bounded trace prevents adversarially different large pages from exhausting the
    native allocator; those rare shapes use exact Hirschberg reconstruction with
    linear auxiliary memory instead.
    """
    fast = _myers_lcs(
        a,
        b,
        max_distance=_MYERS_LCS_TRACE_DISTANCE_LIMIT,
    )
    return fast if fast is not None else _linear_space_lcs(a, b)


def _linear_space_lcs(a: list[tuple], b: list[tuple]) -> list[tuple[int, int]]:
    """Exact Hirschberg LCS reconstruction using O(len(b)) auxiliary memory.

    This is the safety path for dense, high-distance streams.  It deliberately
    optimizes memory rather than the common-case wall time; normal page pairs stay
    on bounded Myers or the sparse indexed matcher.
    """
    if not a or not b or not set(a).intersection(b):
        return []

    def solve(
        left: list[tuple],
        right: list[tuple],
        left_offset: int,
        right_offset: int,
    ) -> list[tuple[int, int]]:
        if not left or not right:
            return []
        if len(left) == 1:
            try:
                index = right.index(left[0])
            except ValueError:
                return []
            return [(left_offset, right_offset + index)]

        middle = len(left) // 2
        prefix = _lcs_length_row(left[:middle], right)
        suffix = _lcs_length_row(left[middle:][::-1], right[::-1])
        split = max(
            range(len(right) + 1),
            key=lambda index: (prefix[index] + suffix[len(right) - index], -index),
        )
        return solve(
            left[:middle],
            right[:split],
            left_offset,
            right_offset,
        ) + solve(
            left[middle:],
            right[split:],
            left_offset + middle,
            right_offset + split,
        )

    return solve(a, b, 0, 0)


def _lcs_length_row(a: list[tuple], b: list[tuple]) -> list[int]:
    previous = [0] * (len(b) + 1)
    for left in a:
        current = [0]
        for index, right in enumerate(b, 1):
            current.append(
                previous[index - 1] + 1
                if left == right
                else max(previous[index], current[-1])
            )
        previous = current
    return previous


def _indexed_lcs(a: list[tuple], b: list[tuple]) -> list[tuple[int, int]]:
    """Exact sparse LCS using a key-position index and Hunt--Szymanski.

    HTML alignment keys are usually sparse after parent-context enrichment and
    iterator collapse.  Indexing the matching positions therefore makes the
    common case proportional to the input plus the actual match pairs instead
    of the edit distance.  A bounded Myers fast path handles low-distance dense
    keys; dense high-distance ambiguity raises a budget signal so certification
    can use a memory-safe fallback.
    """
    if not a or not b:
        return []
    if abs(len(a) - len(b)) <= _SPARSE_LCS_MYERS_FAST_DISTANCE:
        fast = _myers_lcs(a, b, max_distance=_SPARSE_LCS_MYERS_FAST_DISTANCE)
        if fast is not None:
            return fast
    positions: defaultdict[tuple, list[int]] = defaultdict(list)
    for index, key in enumerate(b):
        positions[key].append(index)
    match_pairs = sum(len(positions.get(key, ())) for key in a)
    dense_limit = min(
        _SPARSE_LCS_MATCH_LIMIT,
        _SPARSE_LCS_MATCH_DENSITY * (len(a) + len(b)),
    )
    if match_pairs > dense_limit:
        raise _LcsBudgetExceeded(
            f"dense alignment exceeds incremental match budget: {match_pairs}>{dense_limit}"
        )

    tail_positions: list[int] = []
    tail_nodes: list[int] = []
    nodes: list[tuple[int, int, int]] = []
    for left_index, key in enumerate(a):
        for right_index in reversed(positions.get(key, ())):
            length = bisect_left(tail_positions, right_index)
            previous = tail_nodes[length - 1] if length else -1
            node_index = len(nodes)
            nodes.append((left_index, right_index, previous))
            if length == len(tail_positions):
                tail_positions.append(right_index)
                tail_nodes.append(node_index)
            elif right_index < tail_positions[length]:
                tail_positions[length] = right_index
                tail_nodes[length] = node_index

    if not tail_nodes:
        return []
    pairs: list[tuple[int, int]] = []
    node_index = tail_nodes[-1]
    while node_index >= 0:
        left_index, right_index, node_index = nodes[node_index]
        pairs.append((left_index, right_index))
    pairs.reverse()
    return pairs


_Lcs = Callable[[list[tuple], list[tuple]], list[tuple[int, int]]]


def _trace_value(row: list[int], d: int, k: int) -> int:
    index = d + k
    return row[index] if 0 <= index < len(row) else 0


def _backtrack(trace: list[list[int]], n: int, m: int) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    x, y = n, m
    for d in range(len(trace) - 1, -1, -1):
        row = trace[d]
        k = x - y
        prev_k = (
            k + 1
            if k == -d or (k != d and _trace_value(row, d, k - 1) < _trace_value(row, d, k + 1))
            else k - 1
        )
        prev_x = _trace_value(row, d, prev_k)
        prev_y = prev_x - prev_k
        while x > prev_x and y > prev_y:            # diagonal run = matched tokens
            pairs.append((x - 1, y - 1))
            x -= 1
            y -= 1
        x, y = prev_x, prev_y
    pairs.reverse()
    return pairs


def _merge_page(
    slots: list[_Slot],
    page: list[_Node],
    page_index: int,
    *,
    lcs: _Lcs = _lcs,
) -> list[_Slot]:
    matches = dict(lcs([s.key for s in slots], [node.key for node in page]))
    out: list[_Slot] = []
    bi = 0
    for ai, s in enumerate(slots):
        if ai in matches:
            j = matches[ai]
            while bi < j:                       # page-only tokens before the match → new optional slots
                out.append(_slot(page[bi], page_index))
                bi += 1
            _absorb(s, page[bi], page_index)
            out.append(s)
            bi += 1
        else:
            out.append(s)                       # template-only token (missing this page)
    while bi < len(page):
        out.append(_slot(page[bi], page_index))
        bi += 1
    return out


# --------------------------------------------------------------------------- #
# Build the Template from merged slots
# --------------------------------------------------------------------------- #
def _build_template(
    pages: list[list[Tok]],
    urls: list[str],
    page_type: str,
    *,
    allow_iterators: bool = True,
    lcs: _Lcs = _lcs,
    namer: _Namer | None = None,
    decision_sink: list[dict[str, object]] | None = None,
    structural_choices: bool = True,
) -> Template:
    patterns = _candidate_patterns(pages) if allow_iterators else set()
    seqs = [_collapse(page, patterns) for page in pages]
    slots = [_slot(node, 0) for node in seqs[0]]
    for page_index, seq in enumerate(seqs[1:], 1):
        slots = _merge_page(slots, seq, page_index, lcs=lcs)
    total = len(pages)
    namer = namer or _Namer()
    decisions = decision_sink if decision_sink is not None else []
    parts = _to_parts(
        slots,
        total,
        namer,
        lcs=lcs,
        decision_sink=decisions,
        structural_choices=structural_choices,
    )
    tmpl = Template(
        parts=parts,
        page_type=page_type,
        sample_count=total,
        url_patterns=tuple(_url_patterns(urls)),
    )
    tmpl.confidence = _confidence(slots, total)
    if decision_sink is None and decisions:
        tmpl.meta["structural_decisions"] = decisions
    return tmpl


class _Namer:
    """Deterministic, readable, unique provisional field names (LLM renames later)."""

    def __init__(self) -> None:
        self.used: Counter[str] = Counter()
        self.allocated: set[str] = set()

    def reserve(self, names: Iterable[str]) -> None:
        self.allocated.update(names)

    def name(self, base: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_.-]+", "_", base or "field").strip("._-") or "field"
        while True:
            self.used[base] += 1
            candidate = base if self.used[base] == 1 else f"{base}_{self.used[base]}"
            if candidate not in self.allocated:
                self.allocated.add(candidate)
                return candidate


def _to_parts(
    slots: list[_Slot],
    total: int,
    namer: _Namer,
    *,
    lcs: _Lcs = _lcs,
    decision_sink: list[dict[str, object]] | None = None,
    structural_choices: bool = True,
) -> list:
    parts: list = []
    stack: list[Tok] = []
    lit: list[str] = []

    def flush() -> None:
        if lit:
            parts.append("".join(lit))
            lit.clear()

    def ctx() -> str:
        for t in reversed(stack):
            if t.classes:
                return t.classes[-1]
            if t.name:
                return t.name
        return "field"

    i = 0
    while i < len(slots):
        s = slots[i]
        if s.present < total and _ignorable_optional(s):
            i += 1
            continue
        if s.present < total and structural_choices:
            j = i
            while j < len(slots) and slots[j].present < total:
                j += 1
            promoted = _promote_structural_choice(
                slots[i:j],
                total,
                lcs=lcs,
                decision_sink=decision_sink,
            )
            if isinstance(promoted, _StructuralChoice):
                flush()
                field = namer.name(ctx() + "_form")
                parts.append(Hole(
                    field=field,
                    kind="oneof",
                    arms=promoted.arms,
                    presence=1.0,
                ))
                if decision_sink is not None:
                    decision_sink.append({
                        "field": field,
                        "decision": "oneof",
                        "reason": "repeated_incompatible_dom",
                        "variants": promoted.evidence,
                    })
                i = j
                continue
            if isinstance(promoted, _StructuralVar):
                flush()
                field = namer.name(ctx() + "_structure")
                parts.append(Hole(
                    field=field,
                    kind="var",
                    content_kind="rich_html",
                    samples=promoted.samples,
                    presence=_sample_presence(promoted.samples),
                ))
                if decision_sink is not None:
                    decision_sink.append({
                        "field": field,
                        "decision": "review",
                        "fallback": "var",
                        "reason": promoted.reason,
                        "variants": promoted.evidence,
                        "prompt": "DOM differs; keep var unless these are stable repeated forms.",
                    })
                i = j
                continue
        # group a maximal run of present-in-some, non-iter slots into one OPTIONAL block
        if s.present < total and not isinstance(s.item, _Iter):
            j = i
            while (
                j < len(slots)
                and slots[j].present_on == s.present_on
                and not isinstance(slots[j].item, _Iter)
            ):
                j += 1
            run = [slot for slot in slots[i:j] if not _ignorable_optional(slot)]
            if not run:
                i = j
                continue
            flush()
            body = Template(parts=_to_parts(
                run,
                len(s.present_on),
                namer,
                lcs=lcs,
                decision_sink=decision_sink,
                structural_choices=False,
            ))
            if not body.parts:
                i = j
                continue
            parts.append(Hole(
                field=namer.name(ctx() + "_opt"), kind="opt",
                body=body,
                presence=len(s.present_on) / total,
            ))
            i = j
            continue
        if isinstance(s.item, _Iter):
            flush()
            counts = s.counts + [0] * (total - len(s.counts))
            field_name = namer.name(ctx() + "_items")
            iterator = Hole(
                field=field_name, kind="iter",
                item=_build_template(list(s.units), [], "item", lcs=lcs),
                separator=(
                    _build_template(
                        list(s.separators),
                        [],
                        "separator",
                        lcs=lcs,
                        structural_choices=False,
                    )
                    if s.item.pattern.separator_sig is not None and s.separators
                    else None
                ),
                count=(min(counts), int(statistics.median(counts)), max(counts)),
                min_count=min(counts),
                presence=s.present / total,
                samples=tuple(s.blocks),
            )
            parts.append(iterator)
            i += 1
            continue
        tok = s.item
        if tok.kind == "open":
            stack.append(tok)
            _emit_tag(tok, s.raws, s.attrsets, lit, parts, namer, flush)
        elif tok.kind == "void":
            _emit_tag(tok, s.raws, s.attrsets, lit, parts, namer, flush)
        elif tok.kind == "close":
            if stack and stack[-1].name == tok.name:
                stack.pop()
            lit.append(tok.raw)
        elif tok.kind in ("text", "rawtext", "comment", "doctype"):
            if len({r.strip() for r in s.raws}) <= 1:
                lit.append(tok.raw)              # cross-page constant → verbatim literal
            else:                                # varying text / script body / comment / doctype → a hole
                flush()
                eh = embedded.match(stack[-1]) if stack and stack[-1].name == "script" else None
                align = _embedded_align(eh, s.raws) if eh else None
                is_embedded = eh is not None and align is not None
                samples = tuple(r.strip() for r in s.raws)
                if all(not sample for sample in samples):
                    i += 1
                    continue
                _append_varying_hole(
                    parts,
                    Hole(
                        field=namer.name(ctx()),
                        kind="var",
                        content_kind="rich_html" if eh else "atomic",
                        embedded=eh.name if is_embedded else None,
                        embedded_align=align if is_embedded else None,
                        samples=samples,
                        presence=_sample_presence(samples),
                    ),
                )
        i += 1
    flush()
    return parts


def _promote_structural_choice(
    slots: list[_Slot],
    total: int,
    *,
    lcs: _Lcs,
    decision_sink: list[dict[str, object]] | None,
) -> _StructuralChoice | _StructuralVar | None:
    """Classify one replacement gap using DOM evidence only.

    Scalar/text/attribute changes never arrive here as distinct shapes: aligned
    tokens stay on the common backbone and become normal ``var`` holes.  A
    ``oneof`` requires at least two incompatible non-empty DOM components, each
    supported by two pages.  Optional/subsequence shapes stay on the ordinary
    optional path.  Ambiguous incompatible singletons are one rich value plus a
    compact review hint; they are never promoted into one-page forms.
    """
    token_pages, raw_pages = _run_token_pages(slots, total)
    if total < 4 or any(not raw.strip() for raw in raw_pages):
        return None
    shapes = [
        tuple(key for token in page if (key := _dom_token_key(token)) is not None)
        for page in token_pages
    ]
    if any(not shape for shape in shapes) or len(set(shapes)) < 2:
        return None

    components = _compatible_shape_components(shapes)
    if len(components) < 2:
        return None
    stable = [component for component in components if len(component) >= 2]
    evidence = [_shape_evidence(shapes, component) for component in components]
    if len(stable) < 2:
        return _StructuralVar(
            samples=tuple(raw_pages),
            reason="insufficient_repeated_dom_evidence",
            evidence=evidence,
        )

    assigned = [list(component) for component in stable]
    rare = [component for component in components if len(component) < 2]
    stable_shapes = [_component_core_shape(shapes, component) for component in stable]
    for component in rare:
        for page_index in component:
            target = max(
                range(len(stable)),
                key=lambda index: (
                    _shape_similarity(shapes[page_index], stable_shapes[index]),
                    -index,
                ),
            )
            assigned[target].append(page_index)

    proposed: list[tuple[str, Template, list[int], tuple]] = []
    nested_decisions: list[dict[str, object]] = []
    for members, core_shape in zip(assigned, stable_shapes, strict=True):
        members.sort()
        form_name = _stable_form_name(core_shape)
        arm_decisions: list[dict[str, object]] = []
        arm = _build_template(
            [token_pages[index] for index in members],
            [],
            form_name,
            lcs=lcs,
            decision_sink=arm_decisions,
        )
        if not _candidate_is_self_consistent(arm, [token_pages[index] for index in members]):
            return _StructuralVar(
                samples=tuple(raw_pages),
                reason="arm_self_consistency_failed",
                evidence=evidence,
            )
        nested_decisions.extend(
            {**decision, "within_form": form_name} for decision in arm_decisions
        )
        proposed.append((form_name, arm, members, core_shape))

    proposed.sort(key=lambda item: item[0])
    if len({name for name, _arm, _members, _shape in proposed}) != len(proposed):
        return _StructuralVar(
            samples=tuple(raw_pages),
            reason="form_identity_collision",
            evidence=evidence,
        )
    if not _arms_route_uniquely(proposed, raw_pages):
        return _StructuralVar(
            samples=tuple(raw_pages),
            reason="arm_routing_ambiguous",
            evidence=evidence,
        )
    if decision_sink is not None:
        decision_sink.extend(nested_decisions)
    arm_evidence = [
        {
            "form": name,
            "samples": len(members),
            "dom": _shape_summary(core_shape),
        }
        for name, _arm, members, core_shape in proposed
    ]
    return _StructuralChoice(
        arms=[(name, arm) for name, arm, _members, _shape in proposed],
        evidence=arm_evidence,
    )


def _run_token_pages(slots: list[_Slot], total: int) -> tuple[list[list[Tok]], list[str]]:
    token_pages: list[list[Tok]] = [[] for _ in range(total)]
    for slot in slots:
        for page_index, item in slot.page_items.items():
            if not 0 <= page_index < total:
                continue
            if isinstance(item, Tok):
                token_pages[page_index].append(item)
            elif isinstance(item, _Iter):
                for item_index, unit in enumerate(item.units):
                    if item_index and len(item.separators) == len(item.units) - 1:
                        token_pages[page_index].extend(item.separators[item_index - 1])
                    token_pages[page_index].extend(unit)
    return token_pages, ["".join(token.raw for token in page) for page in token_pages]


def _dom_token_key(token: Tok) -> tuple | None:
    if token.kind in {"open", "void"}:
        return token.kind, token.name
    if token.kind == "close":
        return "close", token.name
    return None


def _compatible_shape_components(shapes: list[tuple]) -> list[list[int]]:
    unique: dict[tuple, list[int]] = defaultdict(list)
    for index, shape in enumerate(shapes):
        unique[shape].append(index)
    ordered = sorted(
        unique.items(),
        key=lambda item: (-len(item[1]), len(item[0]), repr(item[0])),
    )
    grouped: list[tuple[tuple, list[int]]] = []
    for shape, members in ordered:
        compatible = [
            index
            for index, (core, _core_members) in enumerate(grouped)
            if _is_subsequence(shape, core) or _is_subsequence(core, shape)
        ]
        if not compatible:
            grouped.append((shape, list(members)))
            continue
        target = max(
            compatible,
            key=lambda index: (
                _shape_similarity(shape, grouped[index][0]),
                len(grouped[index][1]),
                -index,
            ),
        )
        grouped[target][1].extend(members)
    return sorted(
        (sorted(members) for _core, members in grouped),
        key=lambda members: (repr(_component_core_shape(shapes, members)), tuple(members)),
    )


def _is_subsequence(left: tuple, right: tuple) -> bool:
    if len(left) > len(right):
        return False
    cursor = iter(right)
    return all(any(candidate == item for candidate in cursor) for item in left)


def _component_core_shape(shapes: list[tuple], members: list[int]) -> tuple:
    counts = Counter(shapes[index] for index in members)
    return min(counts, key=lambda shape: (-counts[shape], len(shape), repr(shape)))


def _shape_similarity(left: tuple, right: tuple) -> float:
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right, autojunk=False).ratio()


def _stable_form_name(shape: tuple) -> str:
    summary = _shape_summary(shape)
    hint = re.sub(r"[^A-Za-z0-9]+", "_", summary.split("[", 1)[0]).strip("_") or "form"
    digest = hashlib.sha256(repr(shape).encode("utf-8")).hexdigest()[:10]
    return f"{hint}_{digest}"


def _shape_summary(shape: tuple) -> str:
    for item in shape:
        if item and item[0] in {"open", "void"}:
            return f"{item[1]}[{len(shape)}]"
        if item and item[0] == "iter" and item[1]:
            lead = next((part for part in item[1] if part and part[0] in {"open", "void"}), None)
            if lead is not None:
                return f"iter:{lead[1]}[{len(shape)}]"
    return f"dom[{len(shape)}]"


def _shape_evidence(shapes: list[tuple], members: list[int]) -> dict[str, object]:
    core = _component_core_shape(shapes, members)
    return {
        "samples": len(members),
        "dom": _shape_summary(core),
        "digest": hashlib.sha256(repr(core).encode("utf-8")).hexdigest()[:10],
    }


def _arms_route_uniquely(
    proposed: list[tuple[str, Template, list[int], tuple]],
    raw_pages: list[str],
) -> bool:
    from webarchiver.site_ai.template_tree.extract import assert_extract
    from webarchiver.site_ai.template_tree.plan import compile_template

    try:
        plans = [compile_template(arm) for _name, arm, _members, _shape in proposed]
    except ValueError:
        return False
    expected = {
        page_index: arm_index
        for arm_index, (_name, _arm, members, _shape) in enumerate(proposed)
        for page_index in members
    }
    for page_index, raw in enumerate(raw_pages):
        assigned = expected[page_index]
        if any(
            assert_extract(plan, raw).status == "ok"
            for arm_index, plan in enumerate(plans)
            if arm_index != assigned
        ):
            return False
    return True


def _ignorable_optional(slot: _Slot) -> bool:
    return (
        isinstance(slot.item, Tok)
        and slot.item.kind == "text"
        and all(not raw.strip() for raw in slot.raws)
    )


def _append_varying_hole(parts: list, hole: Hole) -> None:
    if not parts or hole.embedded or hole.content_kind != "atomic":
        parts.append(hole)
        return
    prev = parts[-1]
    if not (
        isinstance(prev, Hole)
        and prev.kind == "var"
        and prev.content_kind == "atomic"
        and prev.embedded is None
        and prev.derive is None
        and not prev.volatile
        and not prev.opaque
        and not prev.default
        and len(prev.samples) == len(hole.samples)
    ):
        parts.append(hole)
        return
    prev.samples = tuple(a + b for a, b in zip(prev.samples, hole.samples, strict=True))
    prev.presence = _sample_presence(prev.samples)


def _sample_presence(samples: tuple[str, ...]) -> float:
    return sum(bool(sample.strip()) for sample in samples) / len(samples) if samples else 1.0


def _embedded_align(handler, raws: list[str]) -> dict | None:
    """Split a varying JSON carrier across samples into constant paths (assert) vs data paths (§4.3)."""
    objs = [handler.parse(raw) for raw in raws]
    if not objs or any(obj is None for obj in objs):
        return None
    return embedded.align(objs)


def _emit_tag(
    tok: Tok,
    raws: list[str],
    attrsets: list[tuple],
    lit: list[str],
    parts: list,
    namer: _Namer,
    flush,
) -> None:
    """Re-serialise a tag faithfully across pages. Identical-on-every-page → verbatim; a
    value that varies (with a stable name, order and quote) → an attr hole; if attribute
    names/order *or* quote chars differ across pages the whole attribute region becomes one
    hole (keeps ``<tag`` / ``>`` as stable anchors). Nothing is dropped or judged (U11):
    marking a varying value volatile is the LLM's call, made from profile_codec_holes
    evidence (§5.5)."""
    dynamic_resource = _fingerprinted_resource_attribute(tok)
    if len(set(raws)) == 1 and dynamic_resource is not None:
        name, value, quote = dynamic_resource
        split = _split_attribute_value(tok.raw, name=name, value=value, quote=quote)
        if split is not None:
            before, after = split
            lit.append(before)
            flush()
            base = tok.classes[-1] if tok.classes else tok.name
            parts.append(
                Hole(
                    field=namer.name(f"{base}_{name}_asset"),
                    kind="var",
                    samples=(value,) * max(1, len(raws)),
                    volatile=True,
                )
            )
            lit.append(after)
            flush()
            return
    if len(attrsets) <= 1 or len(set(raws)) == 1:
        lit.append(tok.raw)
        return
    disp = _attr_disposition(attrsets)
    order = _compatible_attr_order(attrsets)
    structured = order is not None and not _mixed_quotes(attrsets)
    tails = {_tag_tail(raw) for raw in raws}
    if len(tails) > 1:
        structured = False
    if structured and all(disposition == "fixed" for disposition in disp.values()):
        structured = False
    base = tok.classes[-1] if tok.classes else tok.name
    end = "/>" if all("/" in tail for tail in tails) else ">"
    if not structured:                               # incompatible attr order/quotes → one coarse attrs hole
        lit.append(_tag_prefix(tok.raw, tok.name))
        flush()
        samples = tuple(_attrs_text(attrs) for attrs in attrsets)
        parts.append(Hole(
            field=namer.name(f"{base}_attrs"),
            kind="var",
            samples=samples,
            presence=_sample_presence(samples),
        ))
        lit.append(end)
        flush()
        return
    lit.append(_tag_prefix(tok.raw, tok.name))
    dynamic = False
    source_names = _source_attr_names(tok)
    for name in order:                               # compatible → per-attr structured emit
        entries = [(value, quote) for attrs in attrsets for attr, value, quote in attrs if attr == name]
        value, quote = entries[0]
        source_name = source_names.get(name, name)
        disposition = disp[name]
        if disposition == "fixed":
            lit.append(_attr_text(source_name, value, quote))
            continue
        if disposition.startswith("optional"):
            dynamic = True
            flush()
            body_parts: list = []
            if disposition == "optional_fixed":
                body_parts.append(_attr_text(source_name, value, quote))
            else:
                body_parts.append(f" {source_name}={quote}")
                body_parts.append(Hole(
                    field=namer.name(f"{base}_{name}"),
                    samples=tuple(item for item, _quote in entries),
                    presence=_sample_presence(tuple(item for item, _quote in entries)),
                ))
                body_parts.append(quote)
            parts.append(Hole(
                field=namer.name(f"{base}_{name}_opt"),
                kind="opt",
                body=Template(parts=body_parts),
                presence=len(entries) / len(attrsets),
            ))
            continue
        lit.append(f" {source_name}={quote}")        # quote is consistent across pages (else coarse)
        dynamic = True
        flush()
        samples = tuple(item for item, _quote in entries)
        parts.append(Hole(
            field=namer.name(f"{base}_{name}"),
            kind="var",
            samples=samples,
            presence=_sample_presence(samples),
        ))
        lit.append(quote)
    lit.append(end)
    if dynamic:
        flush()


def _fingerprinted_resource_attribute(tok: Tok) -> tuple[str, str, str] | None:
    candidate_name = ""
    if tok.name == "script":
        candidate_name = "src"
    elif tok.name == "link":
        rel_tokens = _html_space_tokens(tok.attr_map.get("rel", ""))
        if rel_tokens & _LINK_RESOURCE_RELATIONS:
            candidate_name = "href"
    if not candidate_name:
        return None
    entry = next((entry for entry in tok.attrs if entry[0] == candidate_name), None)
    if entry is None or not entry[1]:
        return None
    _name, value, quote = entry
    path = urlparse(value).path
    components = {part.casefold() for part in path.split("/") if part}
    if not components.intersection(_RESOURCE_PATH_COMPONENTS):
        return None
    if _RESOURCE_FINGERPRINT_RE.search(path) is None:
        return None
    return candidate_name, value, quote


def _split_attribute_value(
    raw: str,
    *,
    name: str,
    value: str,
    quote: str,
) -> tuple[str, str] | None:
    name_pattern = re.escape(name)
    value_pattern = re.escape(value)
    if quote:
        pattern = re.compile(
            rf"(?i)(?:^|\s){name_pattern}\s*=\s*{re.escape(quote)}({value_pattern}){re.escape(quote)}"
        )
    else:
        pattern = re.compile(rf"(?i)(?:^|\s){name_pattern}\s*=\s*({value_pattern})(?=\s|/?>)")
    match = pattern.search(raw)
    if match is None:
        return None
    return raw[: match.start(1)], raw[match.end(1) :]

def _attr_text(name: str, value: str, quote: str) -> str:
    """One attribute, byte-faithful: ``name`` / ``name=value`` / ``name="value"`` per source quoting."""
    return f" {name}={quote}{value}{quote}" if (value or quote) else f" {name}"


def _tag_tail(raw: str) -> str:
    matched = re.search(r"\s*/?\s*>\Z", raw)
    return matched.group(0) if matched is not None else ">"


def _tag_prefix(raw: str, fallback: str) -> str:
    matched = re.match(r"<[^\s/>]+", raw)
    return matched.group(0) if matched is not None else f"<{fallback}"


def _source_attr_names(tok: Tok) -> dict[str, str]:
    prefix = _tag_prefix(tok.raw, tok.name)
    names = re.findall(
        r'''([^\s/=>]+)(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?''',
        tok.raw[len(prefix):],
    )
    return {
        normalized: source
        for (normalized, _value, _quote), source in zip(tok.attrs, names)
    }


def _attr_value(attrs: tuple, name: str) -> str:
    return next((v for n, v, _ in attrs if n == name), "")


def _attrs_text(attrs: tuple) -> str:
    return "".join(_attr_text(n, v, q) for n, v, q in attrs)


def _mixed_quotes(attrsets: list[tuple]) -> bool:
    """True if some attribute uses different quote chars across pages (no stable anchor)."""
    names = {n for a in attrsets for n, _, _ in a}
    return any(len({q for a in attrsets for n, _, q in a if n == k}) > 1 for k in names)


def _compatible_attr_order(attrsets: list[tuple]) -> tuple[str, ...] | None:
    shapes = [tuple(name for name, _value, _quote in attrs) for attrs in attrsets]
    order = min(shapes, key=lambda shape: (-len(shape), shape), default=())
    if all(tuple(name for name in order if name in shape) == shape for shape in shapes):
        return order
    return None


def _attr_disposition(attrsets: list[tuple]) -> dict[str, str]:
    """Classify each attribute as fixed, varying, or optional across pages."""
    if len(attrsets) <= 1:
        return {}
    disp: dict[str, str] = {}
    for k in {n for a in attrsets for n, _, _ in a}:
        present = [a for a in attrsets if any(n == k for n, _, _ in a)]
        vals = [_attr_value(a, k) for a in present]
        if len(present) == len(attrsets):
            disp[k] = "fixed" if len(set(vals)) <= 1 else "hole"
        else:
            disp[k] = "optional_fixed" if len(set(vals)) <= 1 else "optional_hole"
    return disp


def _confidence(slots: list[_Slot], total: int) -> float:
    if not slots:
        return 0.0
    mean_presence = statistics.mean(s.present / total for s in slots)
    return round(mean_presence * min(1.0, total / _MIN_SAMPLES), 3)


# --------------------------------------------------------------------------- #
# Page-type clustering + URL patterns
# --------------------------------------------------------------------------- #
def _signature(toks: list[Tok]) -> frozenset[tuple[str, ...]]:
    paths: set[tuple[str, ...]] = set()
    stack: list[str] = []
    for t in toks:
        if t.kind == "open":
            stack.append(t.name)
            paths.add(tuple(stack[-2:]))
        elif t.kind == "void":
            paths.add(tuple((stack + [t.name])[-2:]))
        elif t.kind == "close" and stack:
            stack.pop()
    return frozenset(paths)


def _cluster(pages: list[list[Tok]]) -> list[list[int]]:
    """Group page types by deterministic single-link connectivity.

    A bridge page is useful evidence for the same template family even when two
    endpoint pages differ in incidental markup.  Complete-link clustering made
    that bridge an artificial singleton and reduced the largest recoverable
    template.  Drift is handled by assertion/repair after induction, so the
    induction phase deliberately maximizes connected coverage here.
    """
    sigs = [_signature(p) for p in pages]
    parent = list(range(len(sigs)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    for left in range(len(sigs)):
        for right in range(left + 1, len(sigs)):
            if _jaccard(sigs[left], sigs[right]) >= _CLUSTER_JACCARD:
                union(left, right)

    components: defaultdict[int, list[int]] = defaultdict(list)
    for index in range(len(sigs)):
        components[find(index)].append(index)
    ordered = sorted(
        (tuple(sorted(members)) for members in components.values()),
        key=lambda members: _member_key(members, sigs),
    )
    return [list(members) for members in ordered]


def _jaccard(left: frozenset, right: frozenset) -> float:
    return len(left & right) / (len(left | right) or 1)


def _member_key(members: tuple[int, ...], sigs: list[frozenset]) -> tuple:
    return tuple(sorted(tuple(sorted(sigs[index])) for index in members))


def _url_patterns(urls: list[str]) -> list[str]:
    pats = set()
    for url in urls:
        if not url:
            continue
        segs = [s for s in urlparse(url).path.split("/") if s]
        pats.add("/" + "/".join("*" if _variable(s) else s for s in segs))
    return sorted(pats)


def _variable(seg: str) -> bool:
    return any(c.isdigit() for c in seg) or len(seg) > 24


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
def _read_samples(samples: Iterable[dict | str]) -> tuple[list[list[Tok]], list[str]]:
    pages: list[list[Tok]] = []
    urls: list[str] = []
    for sample in samples:
        if isinstance(sample, str):
            html, url = sample, ""
        elif isinstance(sample, dict):
            html = str(sample.get("html") or sample.get("raw_html") or "")
            url = str(sample.get("url") or "")
        else:
            continue
        if not html.strip():
            continue
        pages.append(tokenize(html))
        urls.append(url)
    return pages, urls


def _finish_candidates(
    candidates: list[tuple[tuple[int, ...], Template]],
    pages: list[list[Tok]],
) -> list[Template]:
    candidates.sort(key=lambda item: (-len(item[0]), tuple(_page_order_key(pages[index]) for index in item[0])))
    for index, (_members, template) in enumerate(candidates):
        template.page_type = f"type-{index}"
    return [template for _members, template in candidates]


def _induce_clustered(samples: Iterable[dict | str], *, lcs: _Lcs) -> list[Template]:
    pages, urls = _read_samples(samples)
    if not pages:
        return []
    candidates: list[tuple[tuple[int, ...], Template]] = []
    for members in _cluster(pages):
        ordered = tuple(sorted(members, key=lambda index: _page_order_key(pages[index])))
        candidates.extend(_certified_candidates(pages, urls, ordered, lcs=lcs))
    return _finish_candidates(candidates, pages)


def induce_legacy(samples: Iterable[dict | str]) -> list[Template]:
    """Historical clustered Myers implementation, retained as a benchmark oracle."""
    with _induction_gc_guard():
        return _induce_clustered(samples, lcs=_lcs)


def induce(samples: Iterable[dict | str]) -> list[Template]:
    """Induce one maximal template with deterministic local DOM ``oneof`` forms.

    Pages are canonicalised once and merged incrementally; no page-pair
    clustering is used.  Values and attributes relax to ordinary holes.  Only
    repeated, incompatible DOM shapes become forms, while optional/subsequence
    shapes remain optionals and unsupported structural alternatives become one
    rich value with compact review evidence.
    """
    with _induction_gc_guard():
        pages, urls = _read_samples(samples)
        if not pages:
            return []
        order = sorted(range(len(pages)), key=lambda index: _page_order_key(pages[index]))
        ordered_pages = [pages[index] for index in order]
        ordered_urls = [urls[index] for index in order]
        members = tuple(range(len(ordered_pages)))
        certified = _certified_candidates(
            ordered_pages,
            ordered_urls,
            members,
            lcs=_indexed_lcs,
            include_alternatives=False,
            allow_nway_hybrids=True,
        )
        template = _unified_certified_fallback(
            ordered_pages,
            ordered_urls,
            certified=certified,
        )
        template = _maximal_shared_markup_refinement(template, ordered_pages)
        template = _relax_standard_optional_directives(template)
        collapse_exact_equal_fields(
            template,
            ("".join(token.raw for token in page) for page in ordered_pages),
        )
        return [template]


def _relax_standard_optional_directives(template: Template) -> Template:
    """Let non-content document policy directives appear or disappear.

    A robots directive is deployment/search policy rather than reader-facing
    page structure. Sites commonly add or remove it independently of the
    underlying route. Keeping a full-sample directive as a mandatory literal
    overfits a codec even when every content-bearing node is unchanged.
    """

    relaxed = copy.deepcopy(template)
    namer = _Namer()
    namer.reserve(hole.field for hole in relaxed.walk_holes())

    def append_literal(parts: list[object], value: str) -> None:
        if not value:
            return
        if parts and isinstance(parts[-1], str):
            parts[-1] += value
        else:
            parts.append(value)

    def visit(current: Template) -> None:
        parts: list[object] = []
        for part in current.parts:
            if isinstance(part, Hole):
                for child in part.subtemplates():
                    visit(child)
                parts.append(part)
                continue
            for token in tokenize(part):
                if (
                    token.kind == "void"
                    and token.name == "meta"
                    and token.attr_map.get("name", "").casefold() == "robots"
                ):
                    parts.append(
                        Hole(
                            field=namer.name("robots_meta_opt"),
                            kind="opt",
                            body=Template(parts=[token.raw], page_type="region"),
                        )
                    )
                else:
                    append_literal(parts, token.raw)
        current.parts = parts

    visit(relaxed)
    return relaxed


def induce_incremental(samples: Iterable[dict | str]) -> list[Template]:
    """Induce without pre-clustering, using an exact sparse incremental LCS.

    This compatibility entry point uses the same canonical incremental merge
    but skips the production entry point's final unified fallback wrapper.
    Pages are collected for one deterministic checkpoint and placed in a
    content-derived canonical order, so the result is a pure function of the
    sample multiset rather than arrival order.

    The first canonical page starts as an all-literal slot stream; every later
    page monotonically relaxes or extends it.  Low-distance alignments use a
    bounded Myers fast path, sparse alignments use Hunt--Szymanski, and dense
    high-distance ambiguity falls back to the historical exact matcher before
    certification, preserving the legacy maximal-template capability.
    """
    with _induction_gc_guard():
        pages, urls = _read_samples(samples)
        if not pages:
            return []
        members = tuple(sorted(range(len(pages)), key=lambda index: _page_order_key(pages[index])))
        candidates = _certified_candidates(
            pages,
            urls,
            members,
            lcs=_indexed_lcs,
            allow_nway_hybrids=True,
        )
        return _finish_candidates(candidates, pages)


def _certified_candidates(
    pages: list[list[Tok]],
    urls: list[str],
    members: tuple[int, ...],
    *,
    lcs: _Lcs = _lcs,
    include_alternatives: bool = True,
    allow_nway_hybrids: bool = False,
) -> list[tuple[tuple[int, ...], Template]]:
    member_pages = [pages[index] for index in members]
    member_urls = [urls[index] for index in members]
    try:
        template = _build_template(
            member_pages,
            member_urls,
            "pending",
            lcs=lcs,
        )
    except _LcsBudgetExceeded:
        if lcs is not _lcs:
            return _certified_candidates(
                pages,
                urls,
                members,
                lcs=_lcs,
                include_alternatives=include_alternatives,
                allow_nway_hybrids=allow_nway_hybrids,
            )
        raise
    if template is not None and _candidate_is_self_consistent(template, member_pages):
        return _with_conservative_candidate(
            members,
            template,
            member_pages,
            member_urls,
            include_alternatives=include_alternatives,
            allow_nway_hybrids=allow_nway_hybrids,
        )
    try:
        without_iterators = _build_template(
            member_pages,
            member_urls,
            "pending",
            allow_iterators=False,
            lcs=lcs,
        )
    except _LcsBudgetExceeded:
        if lcs is not _lcs:
            return _certified_candidates(
                pages,
                urls,
                members,
                lcs=_lcs,
                include_alternatives=include_alternatives,
                allow_nway_hybrids=allow_nway_hybrids,
            )
        raise
    if without_iterators is not None and _candidate_is_self_consistent(without_iterators, member_pages):
        return _with_conservative_candidate(
            members,
            without_iterators,
            member_pages,
            member_urls,
            include_alternatives=include_alternatives,
            allow_nway_hybrids=allow_nway_hybrids,
        )
    dense, conservative = _anchor_envelope_templates(member_pages, member_urls)
    if len(member_pages) == 2:
        hybrids = _hybrid_structural_templates(member_pages, member_urls, dense=dense)
        proposed_envelopes = (dense, conservative, *hybrids)
    elif allow_nway_hybrids:
        hybrids = _hybrid_structural_templates(member_pages, member_urls, dense=dense)
        proposed_envelopes = (*hybrids, dense, conservative)
    else:
        proposed_envelopes = (dense,)
    envelopes = [
        template
        for template in proposed_envelopes
        if template is not None and _candidate_is_lossless(template, member_pages)
    ]
    if envelopes:
        envelopes = _unique_templates(envelopes)
        if allow_nway_hybrids:
            envelopes.sort(key=_hybrid_candidate_key, reverse=True)
        return [(members, template) for template in envelopes]
    if len(members) == 1:
        raise RuntimeError("template induction failed self-consistency for a single sample")
    left, right = _bisect_members(pages, members)
    return [
        *_certified_candidates(
            pages,
            urls,
            left,
            lcs=lcs,
            include_alternatives=include_alternatives,
            allow_nway_hybrids=allow_nway_hybrids,
        ),
        *_certified_candidates(
            pages,
            urls,
            right,
            lcs=lcs,
            include_alternatives=include_alternatives,
            allow_nway_hybrids=allow_nway_hybrids,
        ),
    ]


def _unified_certified_fallback(
    pages: list[list[Tok]],
    urls: list[str],
    *,
    certified: list[tuple[tuple[int, ...], Template]] | None = None,
) -> Template:
    """Last-resort unification after the maximal local merge could not certify."""
    members = tuple(range(len(pages)))
    certified = certified or _certified_candidates(
        pages,
        urls,
        members,
        lcs=_lcs,
        include_alternatives=False,
        allow_nway_hybrids=True,
    )
    by_members: dict[tuple[int, ...], Template] = {}
    for candidate_members, template in certified:
        by_members.setdefault(candidate_members, template)
    if len(by_members) == 1 and members in by_members:
        template = by_members[members]
        template.page_type = "type-0"
        return template

    groups = sorted(by_members.items(), key=lambda item: item[0])
    if len(groups) >= 2 and all(len(group_members) >= 2 for group_members, _template in groups):
        proposed: list[tuple[str, Template, list[int], tuple]] = []
        for group_members, arm in groups:
            shape = _component_core_shape(
                [_page_dom_shape(pages[index]) for index in group_members],
                list(range(len(group_members))),
            )
            name = _stable_form_name(shape)
            arm.page_type = name
            proposed.append((name, arm, list(group_members), shape))
        proposed.sort(key=lambda item: item[0])
        raw_pages = ["".join(token.raw for token in page) for page in pages]
        if (
            len({name for name, _arm, _members, _shape in proposed}) == len(proposed)
            and _arms_route_uniquely(proposed, raw_pages)
        ):
            template = Template(
                parts=[Hole(
                    field="page_form",
                    kind="oneof",
                    arms=[(name, arm) for name, arm, _members, _shape in proposed],
                )],
                page_type="type-0",
                sample_count=len(pages),
                confidence=min(arm.confidence for _name, arm, _members, _shape in proposed),
                url_patterns=tuple(_url_patterns(urls)),
                meta={
                    "structural_decisions": [{
                        "field": "page_form",
                        "decision": "oneof",
                        "reason": "certified_dom_fallback",
                        "variants": [
                            {
                                "form": name,
                                "samples": len(group_members),
                                "dom": _shape_summary(shape),
                            }
                            for name, _arm, group_members, shape in proposed
                        ],
                    }],
                },
            )
            if _candidate_is_self_consistent(template, pages):
                return template

    envelope = _rich_structural_envelope(pages, urls)
    if envelope is not None and _candidate_is_self_consistent(envelope, pages):
        return envelope
    raise RuntimeError("unified template induction failed self-consistency")


def _page_dom_shape(page: list[Tok]) -> tuple:
    return tuple(key for token in page if (key := _dom_token_key(token)) is not None)


def _rich_structural_envelope(pages: list[list[Tok]], urls: list[str]) -> Template | None:
    if not pages:
        return None
    prefix = 0
    shortest = min(len(page) for page in pages)
    while prefix < shortest and len({page[prefix].raw for page in pages}) == 1:
        prefix += 1
    suffix = 0
    while (
        suffix < shortest - prefix
        and len({page[len(page) - suffix - 1].raw for page in pages}) == 1
    ):
        suffix += 1
    before = "".join(token.raw for token in pages[0][:prefix])
    after = "".join(token.raw for token in pages[0][len(pages[0]) - suffix:]) if suffix else ""
    samples = tuple(
        "".join(token.raw for token in page[prefix:len(page) - suffix if suffix else len(page)])
        for page in pages
    )
    if not before and not after:
        return None
    template = Template(
        parts=[
            *([before] if before else []),
            Hole(
                field="page_structure",
                kind="var",
                content_kind="rich_html",
                samples=samples,
                presence=_sample_presence(samples),
            ),
            *([after] if after else []),
        ],
        page_type="type-0",
        sample_count=len(pages),
        confidence=round(min(0.6, len(pages) / _MIN_SAMPLES), 3),
        url_patterns=tuple(_url_patterns(urls)),
        meta={
            "structural_decisions": [{
                "field": "page_structure",
                "decision": "review",
                "fallback": "var",
                "reason": "no_repeated_certified_dom_forms",
                "variants": _raw_dom_evidence(pages),
                "prompt": "DOM differs; keep var unless these are stable repeated forms.",
            }],
        },
    )
    return template


def _raw_dom_evidence(pages: list[list[Tok]]) -> list[dict[str, object]]:
    grouped: defaultdict[tuple, int] = defaultdict(int)
    for page in pages:
        grouped[_page_dom_shape(page)] += 1
    return [
        {
            "samples": count,
            "dom": _shape_summary(shape),
            "digest": hashlib.sha256(repr(shape).encode("utf-8")).hexdigest()[:10],
        }
        for shape, count in sorted(grouped.items(), key=lambda item: repr(item[0]))
    ]


def _with_conservative_candidate(
    members: tuple[int, ...],
    primary: Template,
    pages: list[list[Tok]],
    urls: list[str],
    *,
    include_alternatives: bool = True,
    allow_nway_hybrids: bool = False,
) -> list[tuple[tuple[int, ...], Template]]:
    candidates = [primary]
    if not include_alternatives:
        return [(members, primary)]
    if (
        (primary.sample_count == 2 or allow_nway_hybrids)
        and len(list(primary.walk_holes())) >= _CONSERVATIVE_HOLE_THRESHOLD
    ):
        dense, conservative = _anchor_envelope_templates(pages, urls)
        if conservative is not None and _candidate_is_lossless(conservative, pages):
            candidates.append(conservative)
        for hybrid in _hybrid_structural_templates(pages, urls, dense=dense):
            if _candidate_is_lossless(hybrid, pages):
                candidates.append(hybrid)
    return [(members, template) for template in _unique_templates(candidates)]


def _unique_templates(templates: list[Template]) -> list[Template]:
    out: list[Template] = []
    for template in templates:
        if template not in out:
            out.append(template)
    return out


def _hybrid_candidate_key(template: Template) -> tuple[int, int, int]:
    holes = list(template.walk_holes())
    return (
        _template_literal_bytes(template),
        -sum(hole.kind == "var" and hole.content_kind == "rich_html" for hole in holes),
        -len(holes),
    )


@dataclass(slots=True)
class _SharedMarkupReplacement:
    parts: list[object]
    structural_decisions: list[dict[str, object]] = field(default_factory=list)


def _maximal_shared_markup_refinement(
    template: Template,
    pages: list[list[Tok]],
) -> Template:
    """Lift same-shape markup out of rich values behind a lossless hard gate.

    The broad incremental merge intentionally keeps uncertain regions as one
    rich value.  Some of those values nevertheless share an exact DOM shape:
    tags and full-sample constants can then become stable template literals,
    while changing leaves remain vars.  Missing values wrap the refined
    fragment in an optional.  Every accepted step must strictly increase the
    literal template and preserve assert + byte-exact round-trip on every page.
    """
    current = template
    rejected: set[tuple[int, ...]] = set()
    while True:
        proposal = _next_shared_markup_refinement(current, rejected=rejected)
        if proposal is None:
            return current
        path, candidate = proposal
        if (
            _template_literal_bytes(candidate) > _template_literal_bytes(current)
            and _candidate_is_lossless(candidate, pages)
        ):
            current = candidate
            continue
        rejected.add(path)


def _next_shared_markup_refinement(
    template: Template,
    *,
    rejected: set[tuple[int, ...]],
) -> tuple[tuple[int, ...], Template] | None:
    namer = _Namer()
    namer.reserve(hole.field for hole in template.walk_holes())
    return _refine_first_shared_markup(
        template,
        root=template,
        namer=namer,
        rejected=rejected,
        path=(),
    )


def _refine_first_shared_markup(
    template: Template,
    *,
    root: Template,
    namer: _Namer,
    rejected: set[tuple[int, ...]],
    path: tuple[int, ...],
) -> tuple[tuple[int, ...], Template] | None:
    for index, part in enumerate(template.parts):
        part_path = (*path, index)
        if part_path not in rejected:
            replacement = _shared_markup_replacement(part, namer=namer)
            if replacement is not None:
                return part_path, _replace_template_part(root, part_path, replacement)
        if not isinstance(part, Hole):
            continue
        children: list[tuple[int, Template]] = []
        if part.item is not None:
            children.append((0, part.item))
        if part.separator is not None:
            children.append((1, part.separator))
        if part.body is not None:
            children.append((2, part.body))
        children.extend((3 + arm_index, arm) for arm_index, (_name, arm) in enumerate(part.arms or ()))
        for child_index, child in children:
            proposal = _refine_first_shared_markup(
                child,
                root=root,
                namer=namer,
                rejected=rejected,
                path=(*part_path, child_index),
            )
            if proposal is not None:
                return proposal
    return None


def _shared_markup_replacement(
    part: object,
    *,
    namer: _Namer,
) -> _SharedMarkupReplacement | None:
    if not _refinable_shared_markup_hole(part):
        return None
    values = tuple(value for value in part.samples if value.strip())
    if not values:
        return None
    value_pages = [tokenize(value) for value in values]
    candidates = [
        _build_shared_markup_template(value_pages),
        _hybrid_local_template(values),
    ]
    valid = [
        candidate
        for candidate in candidates
        if candidate is not None
        and _template_literal_bytes(candidate) > 0
        and _candidate_is_self_consistent(candidate, value_pages)
    ]
    if not valid:
        return None
    local = copy.deepcopy(max(valid, key=_hybrid_candidate_key))
    renamed_fields: dict[str, str] = {}
    for hole in local.walk_holes():
        old_field = hole.field
        hole.field = namer.name(old_field)
        renamed_fields[old_field] = hole.field
    decisions = _renamed_structural_decisions(local, renamed_fields)
    if len(values) == len(part.samples):
        return _SharedMarkupReplacement(list(local.parts), decisions)
    return _SharedMarkupReplacement(
        parts=[
            Hole(
                field=part.field,
                kind="opt",
                body=Template(
                    parts=list(local.parts),
                    sample_count=len(values),
                    confidence=local.confidence,
                ),
                presence=len(values) / len(part.samples),
            )
        ],
        structural_decisions=decisions,
    )


def _build_shared_markup_template(pages: list[list[Tok]]) -> Template:
    try:
        return _build_template(
            pages,
            [""] * len(pages),
            "region",
            lcs=_indexed_lcs,
        )
    except _LcsBudgetExceeded:
        return _build_template(
            pages,
            [""] * len(pages),
            "region",
            lcs=_lcs,
        )


def _renamed_structural_decisions(
    template: Template,
    renamed_fields: dict[str, str],
) -> list[dict[str, object]]:
    raw = template.meta.get("structural_decisions")
    if not isinstance(raw, list):
        return []
    decisions: list[dict[str, object]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        decision = copy.deepcopy(item)
        field_name = decision.get("field")
        if isinstance(field_name, str) and field_name in renamed_fields:
            decision["field"] = renamed_fields[field_name]
        decisions.append(decision)
    return decisions


def _refinable_shared_markup_hole(part: object) -> bool:
    """Broad maximality candidate; the all-page lossless gate is authoritative."""
    return (
        isinstance(part, Hole)
        and part.kind == "var"
        and part.content_kind == "rich_html"
        and part.stored
        and part.embedded is None
        and part.embedded_align is None
        and not part.volatile
        and not part.opaque
        and part.assert_depth == "deep"
        and part.extract
        and len(part.samples) >= 2
        and any(_standalone_markup_fragment(sample) for sample in part.samples)
    )


def _standalone_markup_fragment(value: str) -> bool:
    tokens = [
        token
        for token in tokenize(value)
        if not (token.kind in {"text", "rawtext"} and not token.raw.strip())
    ]
    markup = {"open", "close", "void"}
    return bool(
        tokens
        and tokens[0].kind in markup
        and tokens[-1].kind in markup
        and tokens[0].name
        and tokens[-1].name
    )


def _replace_template_part(
    root: Template,
    path: tuple[int, ...],
    replacement: _SharedMarkupReplacement | list[object],
) -> Template:
    replacement_parts = (
        replacement.parts
        if isinstance(replacement, _SharedMarkupReplacement)
        else replacement
    )
    replacement_decisions = (
        replacement.structural_decisions
        if isinstance(replacement, _SharedMarkupReplacement)
        else []
    )
    refined = copy.deepcopy(root)
    current = refined
    cursor = 0
    while cursor + 1 < len(path):
        part = current.parts[path[cursor]]
        if not isinstance(part, Hole):
            raise AssertionError("shared-markup refinement path crossed a literal")
        child = path[cursor + 1]
        if child == 0:
            current = part.item  # type: ignore[assignment]
        elif child == 1:
            current = part.separator  # type: ignore[assignment]
        elif child == 2:
            current = part.body  # type: ignore[assignment]
        else:
            current = (part.arms or ())[child - 3][1]
        if current is None:
            raise AssertionError("shared-markup refinement path crossed a missing child")
        cursor += 2
    index = path[-1]
    source = current.parts[index]
    current.parts = _merged_parts(
        [
            *current.parts[:index],
            *copy.deepcopy(replacement_parts),
            *current.parts[index + 1:],
        ]
    )
    source_field = source.field if isinstance(source, Hole) else None
    raw_decisions = refined.meta.get("structural_decisions")
    existing = (
        [copy.deepcopy(item) for item in raw_decisions if isinstance(item, dict)]
        if isinstance(raw_decisions, list)
        else []
    )
    decisions = [
        item
        for item in existing
        if source_field is None or item.get("field") != source_field
    ]
    decisions.extend(copy.deepcopy(replacement_decisions))
    if decisions:
        refined.meta["structural_decisions"] = decisions
    else:
        refined.meta.pop("structural_decisions", None)
    return refined


def _merged_parts(parts: list[object]) -> list[object]:
    merged: list[object] = []
    for part in parts:
        if isinstance(part, str) and merged and isinstance(merged[-1], str):
            merged[-1] += part
        elif part != "":
            merged.append(part)
    return merged


def _template_literal_bytes(template: Template) -> int:
    total = 0
    for part in template.parts:
        if isinstance(part, str):
            total += len(part.encode("utf-8", errors="surrogateescape"))
        else:
            total += sum(_template_literal_bytes(child) for child in part.subtemplates())
    return total


def _candidate_is_self_consistent(template: Template, pages: list[list[Tok]]) -> bool:
    from webarchiver.site_ai.template_tree.codec import to_codec_html
    from webarchiver.site_ai.template_tree.extract import assert_extract
    from webarchiver.site_ai.template_tree.plan import compile_codec_html, compile_template

    try:
        raw_plan = compile_template(template)
        serialized_plan = compile_codec_html(to_codec_html(template), cache=False)
    except ValueError:
        return False
    for page in pages:
        html = "".join(tok.raw for tok in page)
        if (
            assert_extract(raw_plan, html).status != "ok"
            or assert_extract(serialized_plan, html).status != "ok"
        ):
            return False
    return True


def _candidate_is_lossless(template: Template, pages: list[list[Tok]]) -> bool:
    from webarchiver.site_ai.template_tree.codec import to_codec_html
    from webarchiver.site_ai.template_tree.extract import assert_extract
    from webarchiver.site_ai.template_tree.plan import compile_codec_html, compile_template
    from webarchiver.site_ai.template_tree.render import render
    from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal

    try:
        raw_plan = compile_template(template)
        serialized_plan = compile_codec_html(to_codec_html(template), cache=False)
    except ValueError:
        return False
    for page in pages:
        html = "".join(token.raw for token in page)
        if assert_extract(raw_plan, html).status != "ok":
            return False
        result = assert_extract(serialized_plan, html)
        if result.status != "ok" or not residual_round_trip_equal(
            render(serialized_plan, result.extracted),
            html,
            result.residual,
            result.masks,
        ):
            return False
    return True


def _candidate_round_trips(template: Template, pages: list[list[Tok]]) -> bool:
    from webarchiver.site_ai.template_tree.codec import to_codec_html
    from webarchiver.site_ai.template_tree.extract import assert_extract
    from webarchiver.site_ai.template_tree.plan import compile_codec_html
    from webarchiver.site_ai.template_tree.render import render
    from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal

    try:
        plan = compile_codec_html(to_codec_html(template), cache=False)
    except ValueError:
        return False
    for page in pages:
        html = "".join(token.raw for token in page)
        result = assert_extract(plan, html)
        if result.status != "ok" or not residual_round_trip_equal(
            render(plan, result.extracted),
            html,
            result.residual,
            result.masks,
        ):
            return False
    return True


@dataclass(frozen=True, slots=True)
class _EnvelopeAnchor:
    start: int
    end: int
    literal: str
    canonical: str


def _anchor_envelope_template(pages: list[list[Tok]], urls: list[str]) -> Template | None:
    dense, _conservative = _anchor_envelope_templates(pages, urls)
    return dense


def _anchor_envelope_templates(
    pages: list[list[Tok]],
    urls: list[str],
) -> tuple[Template | None, Template | None]:
    if len(pages) < 2:
        return None, None
    evidence_pages = _envelope_evidence_pages(pages)
    token_pages = [[tok.raw for tok in page] for page in evidence_pages]
    intervals = _common_reference_intervals(token_pages)
    raw_pages = ["".join(tok.raw for tok in page) for page in pages]
    exact_anchors: list[_EnvelopeAnchor] = []
    for start, end in intervals:
        literal = "".join(token_pages[0][start:end])
        canonical = canon_literal(literal)
        if not canonical or not all(page.count(literal) == 1 for page in raw_pages):
            continue
        exact_anchors.append(_EnvelopeAnchor(start, end, literal, canonical))
    dense_anchors = [
        anchor for anchor in exact_anchors
        if len(anchor.canonical) >= _ENVELOPE_MIN_ANCHOR
    ]
    dense = _build_anchor_envelope(
        dense_anchors,
        raw_pages,
        urls,
        treat_gaps_as_data=False,
    )
    conservative_anchors = _conservative_envelope_anchors(
        pages,
        intervals,
        exact_anchors,
        raw_pages,
    )
    conservative = _build_anchor_envelope(
        conservative_anchors,
        raw_pages,
        urls,
        treat_gaps_as_data=True,
    )
    return dense, conservative


def _envelope_evidence_pages(pages: list[list[Tok]]) -> list[list[Tok]]:
    if len(pages) <= _ENVELOPE_EVIDENCE_LIMIT:
        return pages
    last = len(pages) - 1
    indexes = {
        round(position * last / (_ENVELOPE_EVIDENCE_LIMIT - 1))
        for position in range(_ENVELOPE_EVIDENCE_LIMIT)
    }
    return [pages[index] for index in sorted(indexes)]


def _conservative_envelope_anchors(
    pages: list[list[Tok]],
    intervals: list[tuple[int, int]],
    exact_anchors: list[_EnvelopeAnchor],
    raw_pages: list[str],
) -> list[_EnvelopeAnchor]:
    long_anchors = [
        anchor for anchor in exact_anchors
        if len(anchor.canonical) >= _ENVELOPE_MIN_ANCHOR
    ]
    if not long_anchors:
        return []
    first = long_anchors[0]
    body_closers = [
        anchor for anchor in exact_anchors
        if "</body>" in anchor.canonical.casefold()
    ]
    html_closers = [
        anchor for anchor in exact_anchors
        if "</html>" in anchor.canonical.casefold()
    ]
    closers = body_closers or html_closers
    if not closers:
        return []
    terminal = max(closers, key=lambda anchor: anchor.start)
    if terminal.start <= first.end:
        return []

    reference = pages[0]
    structural: list[_EnvelopeAnchor] = []
    for interval_start, interval_end in intervals:
        start = interval_start
        while start < interval_end:
            while start < interval_end and not _is_envelope_structural_token(reference[start]):
                start += 1
            end = start
            while end < interval_end and _is_envelope_structural_token(reference[end]):
                end += 1
            if end > start:
                literal = "".join(tok.raw for tok in reference[start:end])
                canonical = canon_literal(literal)
                if (
                    len(canonical) >= _ENVELOPE_STRUCTURAL_MIN_ANCHOR
                    and start >= first.end
                    and end <= terminal.start
                    and all(page.count(literal) == 1 for page in raw_pages)
                ):
                    structural.append(_EnvelopeAnchor(start, end, literal, canonical))
            start = max(start + 1, end)
    if not structural:
        return []

    reference_length = max(1, len(reference))
    selected = [first, terminal]
    for fraction in _ENVELOPE_INTERIOR_FRACTIONS:
        anchor = min(
            structural,
            key=lambda candidate: (
                abs(candidate.start / reference_length - fraction),
                -len(candidate.canonical),
                candidate.start,
                candidate.literal,
            ),
        )
        if anchor not in selected:
            selected.append(anchor)
    return sorted(selected, key=lambda anchor: anchor.start)


def _is_envelope_structural_token(token: Tok) -> bool:
    if token.kind == "text":
        return not token.raw.strip()
    if token.kind in {"close", "doctype"}:
        return True
    return token.kind in {"open", "void"} and all(
        name in _ENVELOPE_STRUCTURAL_ATTRS for name, _value, _quote in token.attrs
    )


def _build_anchor_envelope(
    anchors: list[_EnvelopeAnchor],
    raw_pages: list[str],
    urls: list[str],
    *,
    treat_gaps_as_data: bool,
) -> Template | None:
    if len(anchors) < 3:
        return None

    positions: list[list[tuple[int, int]]] = []
    for page in raw_pages:
        page_positions = []
        cursor = 0
        for anchor in anchors:
            start = page.find(anchor.literal, cursor)
            if start == -1:
                return None
            page_positions.append((start, start + len(anchor.literal)))
            cursor = start + len(anchor.literal)
        positions.append(page_positions)

    ref_length = max(1, len(raw_pages[0]))
    if positions[0][-1][1] - positions[0][0][0] < ref_length * 0.5:
        return None

    parts: list = [anchors[0].literal]
    region_count = 0
    for index, anchor in enumerate(anchors[1:], 1):
        samples = tuple(
            page[page_positions[index - 1][1]:page_positions[index][0]]
            for page, page_positions in zip(raw_pages, positions, strict=True)
        )
        largest_gap_ratio = max(
            len(sample) / max(1, len(page))
            for sample, page in zip(samples, raw_pages, strict=True)
        )
        if largest_gap_ratio > _ENVELOPE_MAX_GAP_RATIO:
            return None
        if len(set(samples)) == 1 and not treat_gaps_as_data:
            parts.append(samples[0])
        elif any(sample.strip() for sample in samples):
            region_count += 1
            parts.append(Hole(
                field=f"region_{region_count}",
                content_kind="rich_html",
                samples=samples,
                presence=_sample_presence(samples),
            ))
        parts.append(anchor.literal)
    if region_count < 2:
        return None
    return Template(
        parts=parts,
        sample_count=len(raw_pages),
        confidence=round(min(0.75, len(raw_pages) / _MIN_SAMPLES), 3),
        url_patterns=tuple(_url_patterns(urls)),
    )


def _hybrid_structural_template(
    pages: list[list[Tok]],
    urls: list[str],
    *,
    refined_gaps: frozenset[int] | None = None,
    keyed_row: bool = False,
) -> Template | None:
    """Build a fine-grained, two-sample-safe structural candidate.

    The conservative envelope intentionally treats each large gap as one rich
    value. Here the same verified common structural runs are used as outer
    anchors, while selected gaps are refined into small locally anchored
    islands. Unrefined content remains a rich hole, so two-page coincidences
    cannot become runtime anchors and the candidate still goes through the
    normal raw/serialized self-consistency and governance gates.
    """
    if len(pages) < 2:
        return None
    token_pages = [[tok.raw for tok in page] for page in pages]
    raw_pages = ["".join(tokens) for tokens in token_pages]
    intervals = _common_reference_intervals(token_pages)
    # Reuse the conservative envelope's five certified boundaries.  Adding
    # every common tag as an outer anchor makes a two-page candidate brittle
    # on held-out pages; the gap merge below still supplies fine-grained holes.
    exact_anchors: list[_EnvelopeAnchor] = []
    reference = pages[0]
    for interval_start, interval_end in intervals:
        literal = "".join(tok.raw for tok in reference[interval_start:interval_end])
        canonical = canon_literal(literal)
        if canonical and all(page.count(literal) == 1 for page in raw_pages):
            exact_anchors.append(_EnvelopeAnchor(interval_start, interval_end, literal, canonical))
    anchors = _conservative_envelope_anchors(pages, intervals, exact_anchors, raw_pages)
    if len(anchors) < 3:
        return None

    positions: list[list[tuple[int, int]]] = []
    for page in raw_pages:
        cursor = 0
        located: list[tuple[int, int]] = []
        for anchor in anchors:
            start = page.find(anchor.literal, cursor)
            if start == -1:
                return None
            located.append((start, start + len(anchor.literal)))
            cursor = start + len(anchor.literal)
        positions.append(located)

    gap_samples = [
        tuple(
            page[page_positions[index - 1][1]:page_positions[index][0]]
            for page, page_positions in zip(raw_pages, positions, strict=True)
        )
        for index in range(1, len(anchors))
    ]
    keyed_targets: dict[int, tuple[str, ...]] = {}
    if keyed_row:
        keyed_targets = {
            index: tuple(variants)
            for index, samples in enumerate(gap_samples, 1)
            if (variants := _hybrid_keyed_row_variants(samples))
        }
        if not keyed_targets:
            return None

    namer = _Namer()
    parts: list = []

    def append(value: object) -> None:
        if isinstance(value, str) and parts and isinstance(parts[-1], str):
            parts[-1] += value
        elif value != "":
            parts.append(value)

    append(anchors[0].literal)
    for index, anchor in enumerate(anchors[1:], 1):
        samples = gap_samples[index - 1]
        if keyed_targets:
            gap_parts = (
                _hybrid_keyed_rows_gap(samples, namer, keyed_targets[index])
                if index in keyed_targets
                else _hybrid_rich_gap(samples, namer)
            )
            if gap_parts is None:
                return None
        else:
            gap_parts = (
                _hybrid_gap_parts(samples, namer)
                if refined_gaps is None or index in refined_gaps
                else _hybrid_rich_gap(samples, namer)
            )
        for gap_part in gap_parts:
            append(gap_part)
        append(anchor.literal)

    if not any(isinstance(part, Hole) for part in parts):
        return None
    return Template(
        parts=parts,
        sample_count=len(raw_pages),
        confidence=round(min(0.8, len(raw_pages) / _MIN_SAMPLES), 3),
        url_patterns=tuple(_url_patterns(urls)),
    )


def _hybrid_structural_templates(
    pages: list[list[Tok]],
    urls: list[str],
    *,
    dense: Template | None = None,
) -> list[Template]:
    """Certified dense refinement, gap variants, then one keyed-row variant."""
    proposed: list[Template | None] = []
    if len(pages) > 2:
        if dense is None:
            dense, _conservative = _anchor_envelope_templates(pages, urls)
        if dense is not None:
            refined = _refine_hybrid_envelope(dense, pages)
            if refined is not None:
                return [refined]
    proposed.append(_hybrid_structural_template(pages, urls))
    proposed.extend(
        _hybrid_structural_template(pages, urls, refined_gaps=frozenset({index}))
        for index in range(1, len(_ENVELOPE_INTERIOR_FRACTIONS) + 2)
    )
    if _HYBRID_KEYED_ROW_CANDIDATE_LIMIT:
        proposed.append(_hybrid_structural_template(pages, urls, keyed_row=True))
    return _unique_templates([template for template in proposed if template is not None])


@dataclass(slots=True)
class _HybridReplacement:
    end: int
    parts: list


def _refine_hybrid_envelope(
    template: Template,
    pages: list[list[Tok]],
) -> Template | None:
    """Replace independently certified rich gaps while preserving outer anchors."""
    namer = _Namer()
    namer.reserve(hole.field for hole in template.walk_holes())
    replacements: dict[int, _HybridReplacement] = {}
    for index, part in enumerate(template.parts):
        if not _refinable_hybrid_hole(part):
            continue
        local = _hybrid_local_template(part.samples)
        replacement = None
        if local is not None and _hybrid_replacement_round_trips(template, index, local):
            replacement = _HybridReplacement(index + 1, local.parts)
        if replacement is None:
            replacement = _hybrid_contextual_keyed_replacement(template, index)
        if replacement is None:
            continue
        replacement_template = Template(parts=replacement.parts)
        for hole in replacement_template.walk_holes():
            hole.field = namer.name(hole.field)
        replacements[index] = replacement
    if not replacements:
        return None

    all_indexes = set(replacements)
    combined = _compose_hybrid_refinement(template, replacements, all_indexes)
    if _candidate_round_trips(combined, pages):
        return combined

    accepted: set[int] = set()

    def admit(indexes: tuple[int, ...]) -> None:
        if not indexes:
            return
        trial_indexes = accepted | set(indexes)
        trial = _compose_hybrid_refinement(template, replacements, trial_indexes)
        if _candidate_round_trips(trial, pages):
            accepted.update(indexes)
            return
        if len(indexes) == 1:
            return
        middle = len(indexes) // 2
        admit(indexes[:middle])
        admit(indexes[middle:])

    admit(tuple(replacements))
    if not accepted:
        return None
    return _compose_hybrid_refinement(template, replacements, accepted)


def _hybrid_replacement_round_trips(
    template: Template,
    index: int,
    replacement: Template,
) -> bool:
    source = template.parts[index]
    if not isinstance(source, Hole):
        return False
    left = template.parts[index - 1] if index and isinstance(template.parts[index - 1], str) else ""
    right = (
        template.parts[index + 1]
        if index + 1 < len(template.parts) and isinstance(template.parts[index + 1], str)
        else ""
    )
    candidate = Template(
        parts=[left, *copy.deepcopy(replacement.parts), right],
        sample_count=len(source.samples),
    )
    pages = [tokenize(left + sample + right) for sample in source.samples]
    return _candidate_round_trips(candidate, pages)


def _hybrid_contextual_keyed_replacement(
    template: Template,
    index: int,
) -> _HybridReplacement | None:
    source = template.parts[index]
    if (
        not isinstance(source, Hole)
        or not index
        or index + 1 >= len(template.parts)
        or not isinstance(template.parts[index - 1], str)
        or not isinstance(template.parts[index + 1], str)
    ):
        return None
    left = template.parts[index - 1]
    right = template.parts[index + 1]
    samples = tuple(left + sample + right for sample in source.samples)
    variants = _hybrid_keyed_row_variants(samples)
    if not _hybrid_has_cross_boundary_keyed_rows(
        variants,
        source.samples,
        len(left),
    ):
        return None
    candidate = _hybrid_keyed_rows_template(samples)
    pages = [tokenize(sample) for sample in samples]
    if candidate is None or not _candidate_round_trips(candidate, pages):
        return None
    parts = copy.deepcopy(candidate.parts)
    if not parts or not isinstance(parts[0], str) or not parts[0].startswith(left):
        return None
    parts[0] = parts[0][len(left):]
    if not parts[0]:
        parts.pop(0)
    replacement = Template(parts=parts)
    if _template_literal_bytes(replacement) <= len(
        right.encode("utf-8", errors="surrogateescape")
    ):
        return None
    return _HybridReplacement(index + 2, parts)


def _hybrid_has_cross_boundary_keyed_rows(
    variants: dict[str, tuple[_HybridKeyedRow, ...]],
    gap_samples: tuple[str, ...],
    left_size: int,
) -> bool:
    varying_crosses_gap = False
    constant_starts_in_right = False
    for rows in variants.values():
        values = {row.value for row in rows}
        if len(values) > 1 and all(
            len(row.prefix) + len(row.left) <= left_size + len(sample)
            and left_size < len(row.prefix) + len(row.left) + len(row.value)
            for row, sample in zip(rows, gap_samples, strict=True)
        ):
            varying_crosses_gap = True
        if len(values) == 1 and all(
            len(row.prefix) >= left_size + len(sample)
            for row, sample in zip(rows, gap_samples, strict=True)
        ):
            constant_starts_in_right = True
    return varying_crosses_gap and constant_starts_in_right


def _compose_hybrid_refinement(
    template: Template,
    replacements: dict[int, _HybridReplacement],
    selected: set[int],
) -> Template:
    refined = copy.deepcopy(template)
    parts: list = []

    def append(value: object) -> None:
        if isinstance(value, str) and parts and isinstance(parts[-1], str):
            parts[-1] += value
        elif value != "":
            parts.append(value)

    index = 0
    while index < len(refined.parts):
        replacement = replacements.get(index) if index in selected else None
        if replacement is None:
            append(refined.parts[index])
            index += 1
            continue
        for part in copy.deepcopy(replacement.parts):
            append(part)
        index = replacement.end
    refined.parts = parts
    return refined


def _refinable_hybrid_hole(part: object) -> bool:
    return (
        isinstance(part, Hole)
        and part.kind == "var"
        and part.content_kind == "rich_html"
        and len(part.samples) >= 3
        and len(set(part.samples)) >= 2
    )


def _hybrid_local_template(
    samples: tuple[str, ...],
    *,
    defer_boundary_validation: bool = False,
) -> Template | None:
    """Build locally; optionally defer bare-edge checks to enclosing context."""
    pages = [tokenize(sample) for sample in samples]
    candidates: list[Template] = []
    for allow_iterators in (True, False):
        try:
            candidate = _build_template(
                pages,
                [],
                "region",
                allow_iterators=allow_iterators,
                lcs=_indexed_lcs,
                structural_choices=False,
            )
        except _LcsBudgetExceeded:
            candidate = _build_template(
                pages,
                [],
                "region",
                allow_iterators=allow_iterators,
                lcs=_lcs,
                structural_choices=False,
            )
        if _template_literal_bytes(candidate) > 0:
            candidates.append(candidate)
    keyed = _hybrid_keyed_rows_template(samples)
    if keyed is not None:
        candidates.append(keyed)
    candidates = _unique_templates(candidates)
    candidates.sort(key=_hybrid_candidate_key, reverse=True)
    certified = next(
        (candidate for candidate in candidates if _candidate_round_trips(candidate, pages)),
        None,
    )
    if certified is not None:
        return certified
    if defer_boundary_validation and candidates:
        return candidates[0]
    return _hybrid_structural_split_template(samples)


def _hybrid_structural_split_template(samples: tuple[str, ...]) -> Template | None:
    """Recover a varying prefix before a unique shared local DOM anchor."""
    ordered = tuple(sorted(
        samples,
        key=lambda sample: hashlib.sha256(
            sample.encode("utf-8", errors="surrogateescape")
        ).digest(),
    ))
    pages = [tokenize(sample) for sample in ordered]
    intervals = _common_reference_intervals([[token.raw for token in page] for page in pages])
    anchors: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []
    for start, end in intervals:
        literal = "".join(token.raw for token in pages[0][start:end])
        if (
            len(canon_literal(literal)) < _HYBRID_LOCAL_MIN_ANCHOR
            or not any(token.kind in {"open", "void", "close"} for token in pages[0][start:end])
            or not all(sample.count(literal) == 1 for sample in ordered)
        ):
            continue
        positions = [sample.index(literal) for sample in ordered]
        prefixes = tuple(sample[:position] for sample, position in zip(ordered, positions, strict=True))
        suffixes = tuple(
            sample[position + len(literal):]
            for sample, position in zip(ordered, positions, strict=True)
        )
        if not any(prefix.strip() for prefix in prefixes) or len(set(prefixes)) < 2:
            continue
        anchors.append((literal, prefixes, suffixes))
    anchors.sort(key=lambda item: (-len(canon_literal(item[0])), item[0]))

    candidates: list[Template] = []
    for literal, prefixes, suffixes in anchors[:_HYBRID_LOCAL_ANCHOR_LIMIT]:
        prefix_pages = [tokenize(prefix) for prefix in prefixes]
        for allow_iterators in (True, False):
            namer = _Namer()
            try:
                prefix = _build_template(
                    prefix_pages,
                    [],
                    "region-prefix",
                    allow_iterators=allow_iterators,
                    lcs=_indexed_lcs,
                    namer=namer,
                    structural_choices=False,
                )
            except _LcsBudgetExceeded:
                prefix = _build_template(
                    prefix_pages,
                    [],
                    "region-prefix",
                    allow_iterators=allow_iterators,
                    lcs=_lcs,
                    namer=namer,
                    structural_choices=False,
                )
            if not _hybrid_has_dominant_optional_value(prefix):
                continue
            parts = [*prefix.parts, literal]
            if len(set(suffixes)) == 1:
                parts.append(suffixes[0])
            elif any(suffix.strip() for suffix in suffixes):
                parts.append(Hole(
                    field=namer.name("region"),
                    kind="var",
                    content_kind="rich_html" if any("<" in suffix for suffix in suffixes) else "atomic",
                    samples=suffixes,
                    presence=_sample_presence(suffixes),
                ))
            candidate = Template(parts=parts, page_type="region", sample_count=len(ordered))
            if _candidate_round_trips(candidate, pages):
                candidates.append(candidate)
    return max(_unique_templates(candidates), key=_hybrid_candidate_key, default=None)


def _hybrid_has_dominant_optional_value(template: Template) -> bool:
    return any(
        hole.kind == "opt"
        and hole.presence >= _HYBRID_LOCAL_DOMINANT_PRESENCE
        and hole.body is not None
        and _hybrid_optional_has_identity(hole.body)
        and any(
            nested.kind == "var" and nested.content_kind == "atomic"
            for nested in hole.body.walk_holes()
        )
        for hole in template.holes()
    )


def _hybrid_optional_has_identity(template: Template) -> bool:
    prefix = next((part for part in template.parts if isinstance(part, str) and part), "")
    return bool(re.search(
        r"<[A-Za-z][^>]*\b(?:class|id|name|role)\s*=",
        prefix,
        flags=re.IGNORECASE,
    ))


def _hybrid_gap_parts(samples: tuple[str, ...], namer: _Namer) -> list:
    """Induce one gap without allowing equal text to become a literal."""
    if not samples or not any(sample.strip() for sample in samples):
        return [samples[0]] if samples else []
    optional = _hybrid_optional_gap(samples, namer)
    if optional is not None:
        return [optional]
    return _hybrid_island_parts(samples, namer)


def _hybrid_optional_gap(samples: tuple[str, ...], namer: _Namer) -> Hole | None:
    present = tuple(sample for sample in samples if sample.strip())
    if not present or len(present) == len(samples):
        return None
    if len(present) == 1:
        # A one-sample optional is intentionally frozen as maximal literal
        # evidence.  It is not a oneof arm and is not relaxed to a var without
        # cross-page variation; a future difference fails the lossless gate and
        # enters drift repair/re-induction.
        body = Template(parts=[present[0]], page_type="region", sample_count=1)
    else:
        # A bare fragment can fail only because leading/trailing bytes have no
        # enclosing anchor.  Defer that edge check: every caller certifies the
        # completed optional/keyed candidate in its full context.
        body = _hybrid_local_template(
            present,
            defer_boundary_validation=True,
        )
        if body is None:
            return None
        for hole in body.walk_holes():
            hole.field = namer.name(hole.field)
    return Hole(
        field=namer.name("region_opt"),
        kind="opt",
        body=body,
        presence=len(present) / len(samples),
        samples=samples,
    )


@dataclass(frozen=True, slots=True)
class _HybridKeyedRow:
    left: str
    value: str
    right: str
    prefix: str
    suffix: str


def _hybrid_keyed_row_variants(
    samples: tuple[str, ...],
) -> dict[str, tuple[_HybridKeyedRow, ...]]:
    if len(samples) < 2:
        return {}
    by_sample = [_hybrid_keyed_rows(sample) for sample in samples]
    labels = set(by_sample[0])
    for rows in by_sample[1:]:
        labels.intersection_update(rows)
    variants: dict[str, tuple[_HybridKeyedRow, ...]] = {}
    for label in sorted(labels, key=lambda value: (value.casefold(), value)):
        if any(len(rows_by_label[label]) != 1 for rows_by_label in by_sample):
            continue
        rows = tuple(rows_by_label[label][0] for rows_by_label in by_sample)
        if len({row.left for row in rows}) != 1 or len({row.right for row in rows}) != 1:
            continue
        variants[label] = rows
    return variants


def _hybrid_keyed_row_gap(
    samples: tuple[str, ...],
    namer: _Namer,
    label: str,
) -> list | None:
    return _hybrid_keyed_rows_gap(samples, namer, (label,))


def _hybrid_keyed_rows_template(samples: tuple[str, ...]) -> Template | None:
    variants = _hybrid_keyed_row_variants(samples)
    if not variants:
        return None
    namer = _Namer()
    parts = _hybrid_keyed_rows_gap(samples, namer, tuple(variants))
    if parts is None or not any(isinstance(part, Hole) for part in parts):
        return None
    template = Template(parts=parts, page_type="region", sample_count=len(samples))
    pages = [tokenize(sample) for sample in samples]
    return template if _candidate_round_trips(template, pages) else None


def _hybrid_keyed_rows_gap(
    samples: tuple[str, ...],
    namer: _Namer,
    labels: tuple[str, ...],
) -> list | None:
    variants = _hybrid_keyed_row_variants(samples)
    labels = tuple(label for label in labels if label in variants)
    if not labels:
        return None
    orders = [
        tuple(sorted(labels, key=lambda label: len(variants[label][sample_index].prefix)))
        for sample_index in range(len(samples))
    ]
    if any(order != orders[0] for order in orders[1:]):
        return None
    ordered_labels = orders[0]
    parts: list = []

    def append(value: object) -> None:
        if isinstance(value, str) and parts and isinstance(parts[-1], str):
            parts[-1] += value
        elif value != "":
            parts.append(value)

    cursors = [0] * len(samples)
    for label in ordered_labels:
        rows = variants[label]
        starts = [len(row.prefix) for row in rows]
        ends = [len(sample) - len(row.suffix) for sample, row in zip(samples, rows, strict=True)]
        if any(start < cursor for start, cursor in zip(starts, cursors, strict=True)):
            return None
        prefixes = tuple(
            sample[cursor:start]
            for sample, cursor, start in zip(samples, cursors, starts, strict=True)
        )
        if any(prefixes):
            for part in _hybrid_gap_parts(prefixes, namer):
                append(part)
        append(rows[0].left)
        values = tuple(row.value for row in rows)
        if len(set(values)) == 1:
            append(values[0])
        else:
            append(Hole(
                field=namer.name(label),
                kind="var",
                content_kind="atomic",
                samples=values,
                presence=_sample_presence(values),
            ))
        append(rows[0].right)
        cursors = ends
    suffixes = tuple(sample[cursor:] for sample, cursor in zip(samples, cursors, strict=True))
    if any(suffixes):
        for part in _hybrid_gap_parts(suffixes, namer):
            append(part)
    return parts


def _hybrid_keyed_rows(sample: str) -> dict[str, list[_HybridKeyedRow]]:
    tokens = tokenize(sample)
    offsets = [0]
    for token in tokens:
        offsets.append(offsets[-1] + len(token.raw))
    closes = _hybrid_matching_closes(tokens)
    parents = _parent_contexts(tokens)
    rows: dict[str, list[_HybridKeyedRow]] = defaultdict(list)
    for row_start, row_end in closes.items():
        if tokens[row_start].kind != "open" or tokens[row_start].name != "tr":
            continue
        cells: list[tuple[str, int, int]] = []
        for index in range(row_start + 1, row_end):
            token = tokens[index]
            if (
                token.kind == "open"
                and token.name in {"th", "td"}
                and parents[index]
                and parents[index][-1][0] == "tr"
                and index in closes
            ):
                cells.append((token.name, index, closes[index]))
        if len(cells) != 2 or cells[1][0] != "td":
            continue
        _label_cell, header_start, header_end = cells[0]
        _value_cell, value_start, value_end = cells[1]
        label = " ".join(
            canon_literal(
                "".join(
                    token.raw
                    for token in tokens[header_start + 1:header_end]
                    if token.kind in {"text", "rawtext"}
                )
            ).split()
        )
        interior = tokens[value_start + 1:value_end]
        if (
            not label
            or len(label) > 96
            or not interior
            or any(token.kind != "text" for token in interior)
        ):
            continue
        raw_value = "".join(token.raw for token in interior)
        value = raw_value.strip()
        if not value or len(value) > 512:
            continue
        leading = len(raw_value) - len(raw_value.lstrip())
        trailing = len(raw_value) - len(raw_value.rstrip())
        value_offset_start = offsets[value_start + 1] + leading
        value_offset_end = offsets[value_end] - trailing
        row_offset_start = offsets[row_start]
        row_offset_end = offsets[row_end + 1]
        rows[label].append(_HybridKeyedRow(
            left=sample[row_offset_start:value_offset_start],
            value=value,
            right=sample[value_offset_end:row_offset_end],
            prefix=sample[:row_offset_start],
            suffix=sample[row_offset_end:],
        ))
    return rows


def _hybrid_matching_closes(tokens: list[Tok]) -> dict[int, int]:
    stack: list[tuple[str, int]] = []
    closes: dict[int, int] = {}
    for index, token in enumerate(tokens):
        if token.kind == "open":
            stack.append((token.name, index))
            continue
        if token.kind != "close":
            continue
        match = next(
            (
                position
                for position in range(len(stack) - 1, -1, -1)
                if stack[position][0] == token.name
            ),
            None,
        )
        if match is None:
            continue
        _name, start = stack[match]
        closes[start] = index
        del stack[match:]
    return closes


def _hybrid_island_parts(samples: tuple[str, ...], namer: _Namer) -> list:
    """Refine only locally anchored, single-value islands inside a gap."""
    if len(samples) > 2:
        local = _hybrid_local_template(samples)
        if local is None:
            return _hybrid_rich_gap(samples, namer)
        for hole in local.walk_holes():
            hole.field = namer.name(hole.field)
        return local.parts
    if len(samples) < 2:
        return _hybrid_rich_gap(samples, namer)
    left, right = (tokenize(sample) for sample in samples)
    left_contexts = _alignment_contexts(left)
    right_contexts = _alignment_contexts(right)
    keys_left = [
        (_hybrid_token_key(token), left_contexts[index])
        for index, token in enumerate(left)
    ]
    keys_right = [
        (_hybrid_token_key(token), right_contexts[index])
        for index, token in enumerate(right)
    ]
    matches = [
        (block.a + offset, block.b + offset)
        for block in SequenceMatcher(None, keys_left, keys_right, autojunk=False).get_matching_blocks()
        for offset in range(block.size)
    ]
    if not matches:
        return _hybrid_rich_gap(samples, namer)

    islands: list[tuple[int, int, int, int, int, int]] = []
    for match_index, (left_index, right_index) in enumerate(matches):
        left_token, right_token = left[left_index], right[right_index]
        if left_token.kind not in {"text", "rawtext"} or right_token.kind != left_token.kind:
            continue
        if not left_token.raw.strip() or left_token.raw == right_token.raw:
            continue
        left_start = left_index
        right_start = right_index
        previous_match = match_index - 1
        while previous_match >= 0:
            pa, pb = matches[previous_match]
            if pa != left_start - 1 or pb != right_start - 1:
                break
            if not _hybrid_anchor_pair(left[pa], right[pb]):
                break
            left_start = pa
            right_start = pb
            previous_match -= 1
        left_end = left_index + 1
        right_end = right_index + 1
        next_match = match_index + 1
        while next_match < len(matches):
            na, nb = matches[next_match]
            if na != left_end or nb != right_end:
                break
            if not _hybrid_anchor_pair(left[na], right[nb]):
                break
            left_end = na + 1
            right_end = nb + 1
            next_match += 1
        if left_start == left_index or left_end == left_index + 1:
            continue
        left_literal = "".join(token.raw for token in left[left_start:left_index])
        right_literal = "".join(token.raw for token in left[left_index + 1:left_end])
        if not left_literal or not right_literal:
            continue
        if len(canon_literal(left_literal)) > 256 or len(canon_literal(right_literal)) > 256:
            continue
        if not all(page.count(left_literal) == 1 for page in samples):
            continue
        if not all(page.count(right_literal) == 1 for page in samples):
            continue
        # Only whitespace may sit beside the target token.  Nested markup or a
        # second data token belongs in the surrounding rich region.
        interior_left = left[left_start:left_end]
        if any(
            token.kind not in {"text", "rawtext", "open", "void", "close", "doctype"}
            for token in interior_left
        ):
            continue
        islands.append((left_start, left_end, right_start, right_end, left_index, right_index))

    islands.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    selected: list[tuple[int, int, int, int, int, int]] = []
    for island in islands:
        if selected and island[0] < selected[-1][1]:
            continue
        selected.append(island)
    if not selected:
        return _hybrid_rich_gap(samples, namer)

    parts: list = []
    left_cursor = right_cursor = 0

    def append(value: object) -> None:
        if isinstance(value, str) and parts and isinstance(parts[-1], str):
            parts[-1] += value
        elif value != "":
            parts.append(value)

    for left_start, left_end, right_start, right_end, left_index, right_index in selected:
        prefix = (
            "".join(token.raw for token in left[left_cursor:left_start]),
            "".join(token.raw for token in right[right_cursor:right_start]),
        )
        if any(prefix):
            parts.append(Hole(
                field=namer.name("region"),
                kind="var",
                content_kind="rich_html" if any("<" in value for value in prefix) else "atomic",
                samples=prefix,
                presence=min(_sample_presence(prefix), 0.99),
            ))
        left_anchor = "".join(token.raw for token in left[left_start:left_index])
        right_anchor = "".join(token.raw for token in left[left_index + 1:left_end])
        append(left_anchor)
        values = (left[left_index].raw.strip(), right[right_index].raw.strip())
        parts.append(Hole(
            field=namer.name(left[left_index].name or "value"),
            kind="var",
            content_kind="atomic",
            samples=values,
            presence=_sample_presence(values),
        ))
        append(right_anchor)
        left_cursor, right_cursor = left_end, right_end
    suffix = (
        "".join(token.raw for token in left[left_cursor:]),
        "".join(token.raw for token in right[right_cursor:]),
    )
    if any(suffix):
        parts.append(Hole(
            field=namer.name("region"),
            kind="var",
            content_kind="rich_html" if any("<" in value for value in suffix) else "atomic",
            samples=suffix,
            presence=min(_sample_presence(suffix), 0.99),
        ))
    return parts


def _hybrid_rich_gap(samples: tuple[str, ...], namer: _Namer) -> list:
    values = tuple(sample.strip() for sample in samples)
    return [Hole(
        field=namer.name("region"),
        kind="var",
        content_kind="rich_html" if any("<" in sample for sample in values) else "atomic",
        samples=values,
        presence=min(_sample_presence(values), 0.99),
    )]


def _hybrid_anchor_pair(left: Tok, right: Tok) -> bool:
    if left.kind != right.kind or left.raw != right.raw:
        return False
    if left.kind in {"open", "void"}:
        return all(name in _HYBRID_STRUCTURAL_ATTRS for name, _value, _quote in left.attrs)
    if left.kind == "text":
        return not left.raw.strip() or len(canon_literal(left.raw)) <= 96
    return left.kind in {"close", "doctype"}


def _hybrid_token_key(token: Tok) -> tuple:
    if token.kind in {"open", "void"}:
        return token.kind, token.name, token.classes
    if token.kind == "close":
        return "close", token.name
    if token.kind == "text":
        return "whitespace" if not token.raw.strip() else "text"
    if token.kind == "rawtext":
        return "rawtext", token.name
    return token.kind,


def _common_reference_intervals(token_pages: list[list[str]]) -> list[tuple[int, int]]:
    reference = token_pages[0]
    intervals = [(0, len(reference))]
    for page in token_pages[1:]:
        matching = [
            (block.a, block.a + block.size)
            for block in SequenceMatcher(None, reference, page, autojunk=False).get_matching_blocks()
            if block.size
        ]
        intervals = _intersect_intervals(intervals, matching)
        if not intervals:
            return []
    merged: list[tuple[int, int]] = []
    for start, end in intervals:
        if merged and merged[-1][1] == start:
            merged[-1] = merged[-1][0], end
        else:
            merged.append((start, end))
    return merged


def _intersect_intervals(left: list[tuple[int, int]], right: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    i = j = 0
    while i < len(left) and j < len(right):
        start = max(left[i][0], right[j][0])
        end = min(left[i][1], right[j][1])
        if start < end:
            out.append((start, end))
        if left[i][1] <= right[j][1]:
            i += 1
        else:
            j += 1
    return out


def _bisect_members(pages: list[list[Tok]], members: tuple[int, ...]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    sigs = {index: _signature(pages[index]) for index in members}
    pairs = [
        (
            _jaccard(sigs[left], sigs[right]),
            tuple(sorted((_page_order_key(pages[left]), _page_order_key(pages[right])))),
            left,
            right,
        )
        for offset, left in enumerate(members)
        for right in members[offset + 1:]
    ]
    _score, _key, left_seed, right_seed = min(pairs)
    left = [left_seed]
    right = [right_seed]
    remaining = sorted(
        (index for index in members if index not in {left_seed, right_seed}),
        key=lambda index: _page_order_key(pages[index]),
    )
    for index in remaining:
        left_score = statistics.mean(_jaccard(sigs[index], sigs[member]) for member in left)
        right_score = statistics.mean(_jaccard(sigs[index], sigs[member]) for member in right)
        if left_score > right_score or (left_score == right_score and len(left) <= len(right)):
            left.append(index)
        else:
            right.append(index)
    key = lambda index: _page_order_key(pages[index])
    return tuple(sorted(left, key=key)), tuple(sorted(right, key=key))


def _page_order_key(page: list[Tok]) -> tuple:
    raw = "".join(tok.raw for tok in page)
    digest = hashlib.sha256(raw.encode("utf-8", errors="surrogateescape")).digest()
    return tuple(sorted(_signature(page))), len(raw), raw[:256], digest
