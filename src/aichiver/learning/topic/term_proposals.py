"""Stateless proposals with explicit structural provenance, for streaming topic review.

There is no topic vocabulary, corpus-derived dictionary, label, or persistent
learning state here. Priorities are structural heuristics, not probabilities of
being a word. In particular, an ICU boundary is never a semantic completeness
label. The downstream learner must validate every proposed string separately.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass

import regex

from aichiver.extract.primitives.lexical import grapheme_spans, lexical_words, normalize_text
from aichiver.extract.primitives.unicode_scripts import has_no_space_content


_LETTER_NUMBER = regex.compile(r"[\p{L}\p{N}]")
_LATIN = regex.compile(r"[\p{Latin}\p{M}\p{N}]+\Z")
_HIRAGANA = regex.compile(r"[\p{Hiragana}\p{M}]+\Z")
_KANA = regex.compile(r"[\p{Hiragana}\p{Katakana}\p{M}\u30fc]+\Z")
_CORE_SCRIPT = regex.compile(r"[\p{Han}\p{Katakana}\p{M}\p{N}\u30fc]+\Z")
_HAN = regex.compile(r"\p{Han}")
_LINE_BREAK = regex.compile(r"\R")
_LATIN_JOINS = frozenset(("", "-", "‐", "'", "’"))
_QUOTE_PAIRS = {
    "「": "」", "『": "』", "“": "”", "‘": "’", "«": "»",
    "‹": "›", "《": "》", "〈": "〉", '"': '"', "'": "'",
}
_QUOTE_CLOSES = frozenset(_QUOTE_PAIRS.values())


@dataclass(slots=True, frozen=True)
class Proposal:
    term: str
    source: str
    start: int
    end: int
    priority: float


@dataclass(slots=True, frozen=True)
class _Token:
    value: str
    start: int
    end: int
    latin_compound: bool = False


def prepare_text(text: str, limit: int = 8192) -> str:
    """Normalize, then keep four word-aligned regions spread over a longer text."""

    text = normalize_text(text, preserve_newlines=True)
    if len(text) <= limit:
        return text
    if limit < 4:
        return ""
    width = max(1, (limit - 3) // 4)
    words = lexical_words(text, preserve_newlines=True)
    starts, ends = [word.start for word in words], [word.end for word in words]
    parts = []
    for start in (0, (len(text) - width) // 3, 2 * (len(text) - width) // 3, len(text) - width):
        first, last = bisect_left(starts, start), bisect_right(ends, start + width) - 1
        if first <= last:
            parts.append(text[starts[first]:ends[last]])
    return "\n".join(parts)


def _tokens(text: str) -> list[_Token]:
    """Keep Latin connector compounds atomic instead of exposing their parts."""

    result: list[_Token] = []
    words = lexical_words(text, preserve_newlines=True)
    index = 0
    while index < len(words):
        first = last = words[index]
        following = index + 1
        if _LATIN.fullmatch(first.value):
            while following < len(words):
                word = words[following]
                if (
                    text[last.end:word.start] not in _LATIN_JOINS
                    or not _LATIN.fullmatch(word.value)
                ):
                    break
                last = word
                following += 1
        result.append(_Token(
            text[first.start:last.end], first.start, last.end, following > index + 1,
        ))
        index = following
    return result


def _spread(items: list[Proposal], count: int) -> list[Proposal]:
    """Prefer stronger cues; spread equal-priority choices over the page."""

    if count <= 0:
        return []
    by_priority: dict[float, list[Proposal]] = defaultdict(list)
    for item in items:
        by_priority[item.priority].append(item)
    selected: list[Proposal] = []
    for priority in sorted(by_priority, reverse=True):
        group = sorted(by_priority[priority], key=lambda item: (item.start, item.end, item.term))
        needed = min(count - len(selected), len(group))
        if needed == len(group):
            selected.extend(group)
        elif needed == 1:
            selected.append(group[len(group) // 2])
        else:
            selected.extend(group[i * (len(group) - 1) // (needed - 1)] for i in range(needed))
        if len(selected) == count:
            break
    return selected


def propose(
    text: str,
    limit: int = 512,
    *,
    text_limit: int = 8192,
    max_graphemes: int = 32,
    max_bytes: int = 96,
    max_phrase_tokens: int = 4,
) -> list[Proposal]:
    """Return unique proposals, with offsets into ``prepare_text`` output.

    Sources, strongest first:
      paired_quote: the whole content of balanced quotation/title marks;
      bounded_phrase: a short complete punctuation/line-delimited token run;
      icu_token / latin_compound: a whole lexical token, with no character cuts;
      script_compound: an entire compact contiguous Han/Katakana token run;
      token_phrase: a tentative 2–4 complete-token span, never a raw substring.

    Quotes may contain internal punctuation; ordinary spans cannot cross it.
    Hyphens/apostrophes within Latin compounds and a middle dot between suitable
    name tokens are explicit connector exceptions. Nothing crosses a newline.
    Unquoted sentence fragments can still be proposed: provenance is evidence
    to inspect, not confirmation that a string is a name or a useful keyword.

    Quoted spans get first budget access. Of the remainder, approximately 60%
    is reserved for lexical tokens, 30% for closed/compound spans and 10% for
    tentative phrases; unused slots are redistributed. These are fixed research
    defaults, not parameters fitted to the previous reference terms.
    """

    if min(limit, text_limit, max_graphemes, max_bytes) <= 0:
        return []
    text = prepare_text(text, limit=text_limit)
    if not text:
        return []
    spans = tuple(grapheme_spans(text))
    clusters = tuple(text[start:end] for start, end in spans)
    start_indices = {start: index for index, (start, _) in enumerate(spans)}
    end_indices = {end: index + 1 for index, (_, end) in enumerate(spans)}
    cuts_atom = {
        spans[index][0]
        for index in range(1, len(spans))
        if _LETTER_NUMBER.search(clusters[index - 1])
        and _LETTER_NUMBER.search(clusters[index])
        and not has_no_space_content(clusters[index - 1])
        and not has_no_space_content(clusters[index])
    }
    distinct: dict[str, Proposal] = {}

    def offer(start: int, end: int, source: str, priority: float) -> None:
        while start < end and text[start] == " ":
            start += 1
        while end > start and text[end - 1] == " ":
            end -= 1
        if start >= end or start in cuts_atom or end in cuts_atom:
            return
        first, after = start_indices.get(start), end_indices.get(end)
        if first is None or after is None or after - first > max_graphemes:
            return
        term = text[start:end]
        if _LINE_BREAK.search(term) or not _LETTER_NUMBER.search(term):
            return
        if len(term.encode("utf-8")) > max_bytes:
            return
        previous = distinct.get(term)
        if previous is not None and (-previous.priority, previous.start) <= (-priority, start):
            return
        distinct[term] = Proposal(term, source, start, end, priority)

    stack: list[tuple[str, str, int]] = []
    for index, char in enumerate(text):
        if char in "\r\n\v\f\x85\u2028\u2029":
            stack.clear()
        elif char in ("'", "’") and 0 < index < len(text) - 1 and (
            text[index - 1].isalnum() and text[index + 1].isalnum()
        ):
            continue  # apostrophe inside a lexical item, not a quote boundary
        elif stack and char == stack[-1][1]:
            _, _, start = stack.pop()
            offer(start + 1, index, "paired_quote", 1.0)
        elif char in _QUOTE_PAIRS:
            stack.append((char, _QUOTE_PAIRS[char], index))
        elif char in _QUOTE_CLOSES:
            stack.clear()  # mismatched delimiters are not evidence of closure

    tokens = _tokens(text)
    for index, token in enumerate(tokens):
        size = end_indices[token.end] - start_indices[token.start]
        if size == 1 and _KANA.fullmatch(token.value):
            continue
        if token.value.isdecimal():
            continue
        if size == 1 and _HAN.search(token.value):
            # A lone Han token in a contiguous Han/Katakana name is weak evidence;
            # its combined run below is preferable to each one-character part.
            neighbors = tokens[max(0, index - 1):index] + tokens[index + 1:index + 2]
            if any(
                _CORE_SCRIPT.fullmatch(other.value)
                and (other.end == token.start or token.end == other.start)
                for other in neighbors
            ):
                continue
        priority = 0.8 if size > 1 or _HAN.search(token.value) else 0.35
        offer(
            token.start, token.end,
            "latin_compound" if token.latin_compound else "icu_token", priority,
        )

    runs: list[list[_Token]] = []
    for token in tokens:
        if runs:
            previous = runs[-1][-1]
            gap = text[previous.end:token.start]
            connects = gap in ("", " ") or (
                gap in ("・", "·")
                and _CORE_SCRIPT.fullmatch(previous.value)
                and _CORE_SCRIPT.fullmatch(token.value)
            )
            if connects:
                runs[-1].append(token)
                continue
        runs.append([token])

    for run in runs:
        if 2 <= len(run) <= max(8, max_phrase_tokens) and any(
            not _HIRAGANA.fullmatch(token.value) and not token.value.isdecimal() for token in run
        ):
            offer(run[0].start, run[-1].end, "bounded_phrase", 0.86)

        # Maximal script runs avoid creating every interior character/window.
        index = 0
        while index < len(run):
            after = index
            while after < len(run) and _CORE_SCRIPT.fullmatch(run[after].value):
                if after > index and text[run[after - 1].end:run[after].start] not in ("", "・", "·"):
                    break
                after += 1
            if 2 <= after - index <= max_phrase_tokens:
                offer(run[index].start, run[after - 1].end, "script_compound", 0.74)
            index = max(index + 1, after)

        for start in range(len(run)):
            for after in range(start + 2, min(len(run), start + max_phrase_tokens) + 1):
                window = run[start:after]
                if all(_HIRAGANA.fullmatch(token.value) or token.value.isdecimal() for token in window):
                    continue
                hiragana_edge = _HIRAGANA.fullmatch(window[0].value) or _HIRAGANA.fullmatch(window[-1].value)
                offer(window[0].start, window[-1].end, "token_phrase", 0.3 if hiragana_edge else 0.45)

    if len(distinct) <= limit:
        selected = list(distinct.values())
    else:
        quoted = [item for item in distinct.values() if item.source == "paired_quote"]
        selected = _spread(quoted, min(limit, len(quoted)))
        remaining = limit - len(selected)
        if remaining:
            groups = [
                [item for item in distinct.values() if item.source in ("icu_token", "latin_compound")],
                [item for item in distinct.values() if item.source in ("bounded_phrase", "script_compound")],
                [item for item in distinct.values() if item.source == "token_phrase"],
            ]
            quotas = [remaining * 6 // 10, remaining * 3 // 10, remaining // 10]
            quotas = [min(count, len(group)) for count, group in zip(quotas, groups)]
            unspent = remaining - sum(quotas)
            while unspent:
                for index, group in enumerate(groups):
                    if quotas[index] < len(group):
                        quotas[index] += 1
                        unspent -= 1
                        if not unspent:
                            break
            for group, count in zip(groups, quotas):
                selected.extend(_spread(group, count))
    return sorted(selected, key=lambda item: (-item.priority, item.start, item.end, item.term))


__all__ = ["Proposal", "prepare_text", "propose"]
