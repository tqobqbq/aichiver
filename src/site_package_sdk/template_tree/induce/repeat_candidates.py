"""Repeated-unit discovery and iterator collapse."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict

from site_package_sdk.template_tree.induce.models import (
    _Iter,
    _IterPattern,
    _Node,
    _RepeatRun,
)
from site_package_sdk.template_tree.lex import Tok

_ITER_MIN = 3
_ITER_MIN_VARYING = 2
_ITER_IDENTITY_ATTRS = frozenset({
    "as", "hreflang", "http-equiv", "itemprop", "media", "name",
    "property", "rel", "role", "type",
})
_ITER_RESOURCE_ATTRS = {
    "link": frozenset({"href"}),
    "script": frozenset({"src"}),
}
_LINK_RESOURCE_RELATIONS = frozenset({
    "dns-prefetch", "icon", "manifest", "modulepreload", "preconnect",
    "prefetch", "preload", "stylesheet",
})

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


def _collapse_pages(pages: list[list[Tok]], allow_iterators: bool) -> list[list[_Node]]:
    """Discover and collapse sibling patterns using one set of page indexes."""
    indexed_pages = [
        (page, tuple(_iter_token_key(token) for token in page), _alignment_contexts(page))
        for page in pages
    ]
    patterns: set[_IterPattern] = set()
    contexts = []
    if allow_iterators and len(pages) >= 2:
        contexts = [_parent_contexts(page) for page in pages]
        proposed = {
            run.pattern
            for (page, keys, _alignment), parent in zip(indexed_pages, contexts, strict=True)
            for run in _repeat_runs(page, keys, parent)
        }
        for pattern in proposed:
            observations = [
                _pattern_observation(page, parent, keys, pattern)
                for (page, keys, _alignment), parent in zip(indexed_pages, contexts, strict=True)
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
                patterns.add(pattern)
    if not patterns:
        return [
            [_Node(tok, (keys[i], alignment[i])) for i, tok in enumerate(page)]
            for page, keys, alignment in indexed_pages
        ]
    leads: dict[int, set[tuple]] = {}
    indexed: dict[tuple, _IterPattern] = {}
    for pattern in patterns:
        width = len(pattern.sig)
        lead = pattern.parent, pattern.before, pattern.sig, pattern.separator_sig
        leads.setdefault(width, set()).add(lead)
        indexed[(width, lead, pattern.after)] = pattern
    widths = sorted(leads, reverse=True)
    return [
        _collapse_page(page, keys, parent, alignment, leads, indexed, widths)
        for (page, keys, alignment), parent in zip(indexed_pages, contexts, strict=True)
    ]


def _repeat_runs(
    toks: list[Tok], keys: tuple[tuple, ...], contexts: list[tuple]
) -> list[_RepeatRun]:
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
                after=_repeat_after(toks, keys, repeated_end, keys[i:end]),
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
    """Index token-boundary depths for balanced repeated-unit spans."""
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
                _repeat_after(toks, keys, end, pattern.sig)
                if pattern.separator_sig is None
                else toks[end].key if end < len(toks) else None
            ),
        )
        if observed == pattern:
            tail = (
                _proper_prefix_tail_width(keys, end, pattern.sig)
                if pattern.separator_sig is None
                else 0
            )
            if count > best[0]:
                best = count, tail
    return best


def _repeat_after(
    toks: list[Tok], keys: tuple[tuple, ...], end: int, signature: tuple
) -> tuple | None:
    """Context after a run, ignoring one optional proper-prefix tail."""
    end += _proper_prefix_tail_width(keys, end, signature)
    return toks[end].key if end < len(toks) else None


def _proper_prefix_tail_width(keys: tuple[tuple, ...], end: int, signature: tuple) -> int:
    remaining = len(keys) - end
    for width in range(min(len(signature) - 1, remaining), 0, -1):
        if keys[end:end + width] == signature[:width]:
            return width
    return 0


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


def _collapse_page(
    toks: list[Tok],
    keys: tuple[tuple, ...],
    contexts: list[tuple],
    alignment_contexts: list[tuple],
    leads: dict[int, set[tuple]],
    indexed: dict[tuple, _IterPattern],
    widths: list[int],
) -> list[_Node]:
    """Collapse only occurrences in the local region that established the pattern."""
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
                        _repeat_after(toks, keys, end, keys[i:i + width])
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
            out.append(_Node(toks[i], (keys[i], alignment_contexts[i])))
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
