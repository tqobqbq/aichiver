"""Adaptive multilingual tokenization & clean term proposals.

Combines:
  1. A confirmed domain-lexicon longest-match prefix trie (confirmed primary,
     approved, and Tier-A mined phrases stay atomic during segmentation).
  2. MeCab (fugashi + unidic-lite) POS-guided noun & compound-noun chunking for
     Japanese text, eliminating particle-edge fragments and shattered names.
  3. Multilingual ICU BreakIterator + Latin compounds + balanced quote extraction
     for non-Japanese text and graceful fallback.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache

import regex

from aichiver.extract.primitives.lexical import (
    _lexical_words_normalized, compound_term_boundaries, grapheme_spans, lexical_words, normalize_text,
)
from aichiver.extract.primitives.unicode_scripts import has_no_space_content


_LETTER_NUMBER = regex.compile(r"[\p{L}\p{N}]")
_LATIN = regex.compile(r"[\p{Latin}\p{M}\p{N}]+\Z")
_HIRAGANA = regex.compile(r"[\p{Hiragana}\p{M}]+\Z")
_KANA = regex.compile(r"[\p{Hiragana}\p{Katakana}\p{M}\u30fc]+\Z")
_CORE_SCRIPT = regex.compile(r"[\p{Han}\p{Katakana}\p{M}\p{N}\u30fc]+\Z")
_GOOD_CONTENT = regex.compile(r"[\p{Han}\p{Katakana}\p{Latin}\p{Hangul}]")
_JAPANESE = regex.compile(r"[\p{Hiragana}\p{Katakana}]")
_OTHER_UNSPACED = regex.compile(
    r"[\p{Thai}\p{Lao}\p{Myanmar}\p{Khmer}\p{Hangul}][\p{Thai}\p{Lao}\p{Myanmar}\p{Khmer}\p{Hangul}\p{M}]*"
)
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


class _DomainTrie:
    """Compact longest-match prefix trie of confirmed domain phrases."""

    __slots__ = ("_root",)

    def __init__(self, terms: Iterable[str]) -> None:
        root: dict[str, dict] = {}
        for term in terms:
            if len(term) < 2:
                continue
            node = root
            for ch in term:
                node = node.setdefault(ch, {})
            node[""] = term
        self._root = root

    def spans(self, text: str):
        """Longest valid non-overlapping matches, including a shorter valid prefix."""
        boundaries = compound_term_boundaries(text)
        pos = 0
        while pos < len(text):
            node = self._root
            best = pos
            i = pos
            if boundaries[pos]:
                while i < len(text) and (node := node.get(text[i])) is not None:
                    i += 1
                    if "" in node and boundaries[i]:
                        best = i
            if best > pos:
                yield pos, best
                pos = best
            else:
                pos += 1


@lru_cache(maxsize=16)
def _cached_trie(terms: tuple[str, ...]) -> _DomainTrie:
    return _DomainTrie(terms)


@lru_cache(maxsize=1)
def _mecab_tagger():
    try:
        import fugashi
        return fugashi.Tagger()
    except Exception:
        return None


def _language_sections(text: str):
    """Keep dictionary-segmented Southeast Asian and Korean runs out of Japanese morphology."""
    cursor = 0
    if _JAPANESE.search(text):
        for run in _OTHER_UNSPACED.finditer(text):
            if cursor < run.start():
                yield cursor, text[cursor:run.start()]
            yield run.start(), run.group()
            cursor = run.end()
    if cursor < len(text):
        yield cursor, text[cursor:]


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


def sparse_lexical_tokens(
    text: str,
    *,
    confirmed_terms: tuple[str, ...] = (),
    max_chars: int = 4096,
) -> list[str]:
    """Adaptive content tokens for the sparse lexical view.

    Preserves confirmed domain phrases via longest-match trie, uses MeCab POS
    noun/verb/adjective chunks on Japanese text, and ICU words otherwise.
    """
    bounded = text[:max_chars]
    if not bounded:
        return []
    tokens: list[str] = []
    trie = _cached_trie(confirmed_terms) if confirmed_terms else None

    if trie is not None:
        tokens.extend(f"__dom__{bounded[start:end]}" for start, end in trie.spans(bounded))

    for _, section in _language_sections(bounded):
        tagger = _mecab_tagger() if _JAPANESE.search(section) else None
        if tagger is None:
            tokens.extend(word.value for word in lexical_words(section)
                          if len(word.value) >= 2 and not word.value.isdecimal())
            continue
        noun_run: list[str] = []
        for word in tagger(section):
            surf = word.surface.strip()
            if not surf:
                continue
            pos1 = getattr(word.feature, "pos1", "") or ""
            if pos1 == "名詞":
                tokens.append(surf)
                noun_run.append(surf)
            else:
                if len(noun_run) >= 2:
                    tokens.append("".join(noun_run[:3]))
                noun_run.clear()
                if pos1 in ("動詞", "形容詞", "形状詞", "感動詞") and len(surf) >= 2:
                    tokens.append(surf)
        if len(noun_run) >= 2:
            tokens.append("".join(noun_run[:3]))
    return tokens


def _tokens(text: str) -> list[_Token]:
    """Keep Latin connector compounds atomic instead of exposing their parts."""
    result: list[_Token] = []
    words = _lexical_words_normalized(text)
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
    confirmed_terms: tuple[str, ...] = (),
    text_limit: int = 8192,
    max_graphemes: int = 32,
    max_bytes: int = 96,
    max_phrase_tokens: int = 4,
) -> list[Proposal]:
    """Return unique clean proposals with offsets into ``prepare_text`` output.

    Japanese text uses MeCab POS noun/compound-noun chunking + balanced quotes
    (with confirmed domain terms kept atomic); other scripts use ICU + Latin
    compounds + structural phrases.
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
    locked = list(_cached_trie(confirmed_terms).spans(text)) if confirmed_terms else []
    for start, end in locked:
        cuts_atom.update(range(start + 1, end))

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

    # 1. Balanced quotes / titles (language-agnostic, strongest structural cue)
    stack: list[tuple[str, str, int]] = []
    for index, char in enumerate(text):
        if char in "\r\n\v\f\x85\u2028\u2029":
            stack.clear()
        elif char in ("'", "’") and 0 < index < len(text) - 1 and (
            text[index - 1].isalnum() and text[index + 1].isalnum()
        ):
            continue
        elif stack and char == stack[-1][1]:
            _, _, start = stack.pop()
            offer(start + 1, index, "paired_quote", 1.0)
        elif char in _QUOTE_PAIRS:
            stack.append((char, _QUOTE_PAIRS[char], index))
        elif char in _QUOTE_CLOSES:
            stack.clear()

    for start, end in locked:
        offer(start, end, "domain_term", 0.95)
    for offset, section in _language_sections(text):
        tagger = _mecab_tagger() if _JAPANESE.search(section) else None

        def offer_section(start, end, source, priority, *, section_offset=offset):
            offer(section_offset + start, section_offset + end, source, priority)

        if tagger is not None:
            local_locked = [(s - offset, e - offset) for s, e in locked if offset <= s < e <= offset + len(section)]
            _propose_mecab_chunks(section, tagger, local_locked, offer_section, max_phrase_tokens=max_phrase_tokens)
        else:
            _propose_icu_chunks(section, offset, start_indices, end_indices, offer_section, max_phrase_tokens=max_phrase_tokens)

    if len(distinct) <= limit:
        selected = list(distinct.values())
    else:
        quoted = [item for item in distinct.values() if item.source == "paired_quote"]
        selected = _spread(quoted, min(limit, len(quoted)))
        remaining = limit - len(selected)
        if remaining:
            groups = [
                [item for item in distinct.values() if item.source in ("mecab_noun", "icu_token", "latin_compound", "domain_term")],
                [item for item in distinct.values() if item.source in ("mecab_compound", "bounded_phrase", "script_compound", "mecab_interjection")],
                [item for item in distinct.values() if item.source in ("token_phrase", "unsegmented_span")],
            ]
            quotas = [remaining * 6 // 10, remaining * 3 // 10, remaining // 10]
            quotas = [min(count, len(group)) for count, group in zip(quotas, groups)]
            unspent = remaining - sum(quotas)
            while unspent:
                progressed = False
                for index, group in enumerate(groups):
                    if quotas[index] < len(group):
                        quotas[index] += 1
                        unspent -= 1
                        progressed = True
                        if not unspent:
                            break
                if not progressed:
                    break
            for group, count in zip(groups, quotas):
                selected.extend(_spread(group, count))
    return sorted(selected, key=lambda item: (-item.priority, item.start, item.end, item.term))


def _propose_mecab_chunks(
    text: str, tagger, locked_spans: list[tuple[int, int]], offer, *, max_phrase_tokens: int,
) -> None:
    """Extract clean noun tokens, contiguous noun compounds, and domain-aligned chunks."""
    locked_idx = 0

    # Walk MeCab tokens with exact offsets into `text`
    run: list[tuple[str, int, int]] = []

    def flush_run() -> None:
        if not run:
            return
        for surf, s, e in run:
            if len(surf) >= 2 and not surf.isdecimal() and _GOOD_CONTENT.search(surf):
                offer(s, e, "mecab_noun", 0.82)
        for i in range(len(run)):
            for j in range(i + 2, min(len(run), i + max_phrase_tokens) + 1):
                s, e = run[i][1], run[j - 1][2]
                # Must be contiguous (or middle dot / single space) without line breaks
                comp = text[s:e]
                if "\n" in comp or comp.isdecimal() or not _GOOD_CONTENT.search(comp):
                    continue
                if len(comp) >= 2:
                    prio = 0.90 if (i == 0 and j == len(run)) else 0.74
                    offer(s, e, "mecab_compound", prio)
        run.clear()

    cursor = 0
    for word in tagger(text):
        surf = word.surface
        if not surf:
            continue
        pos = text.find(surf, cursor)
        if pos < 0:
            flush_run()
            continue
        end = pos + len(surf)
        while locked_idx < len(locked_spans) and locked_spans[locked_idx][1] <= pos:
            locked_idx += 1
        if locked_idx < len(locked_spans):
            ls, le = locked_spans[locked_idx]
            if pos >= ls and end <= le:
                if not run or run[-1][1] != ls:
                    gap = text[cursor:ls]
                    if run and ("\n" in gap or (gap and gap not in (" ", "・", "·"))):
                        flush_run()
                    run.append((text[ls:le], ls, le))
                cursor = max(cursor, end)
                continue
        gap = text[cursor:pos]
        cursor = end
        if run and ("\n" in gap or (gap and gap not in (" ", "・", "·"))):
            flush_run()
        pos1 = getattr(word.feature, "pos1", "") or ""
        pos2 = getattr(word.feature, "pos2", "") or ""
        if pos1 == "名詞" and pos2 not in ("数詞", "非自立可能"):
            run.append((surf, pos, end))
        elif pos1 == "感動詞" and len(surf) >= 4:
            flush_run()
            offer(pos, end, "mecab_interjection", 0.76)
        else:
            flush_run()
    flush_run()

    # Propose short standalone closed lines (e.g. unquoted headings/titles) without punctuation
    line_start = 0
    for line in text.split("\n"):
        line_end = line_start + len(line)
        stripped = line.strip()
        if (
            stripped
            and len(stripped) >= 3
            and not stripped.isdecimal()
            and _GOOD_CONTENT.search(stripped)
            and not any(ch in stripped for ch in "、。,.!?;:()[]{}「」『』\"'・/+")
            and len(stripped.split()) <= max(4, max_phrase_tokens)
        ):
            s = line_start + line.find(stripped)
            offer(s, s + len(stripped), "bounded_phrase", 0.85)
        line_start = line_end + 1

    # Also propose Latin tokens & connector compounds inside mixed Japanese/English pages
    for tok in _tokens(text):
        if tok.latin_compound:
            offer(tok.start, tok.end, "latin_compound", 0.82)
        elif _LATIN.fullmatch(tok.value) and len(tok.value) >= 2 and not tok.value.isdecimal():
            offer(tok.start, tok.end, "icu_token", 0.78)


def _propose_icu_chunks(text: str, offset: int, start_indices: dict[int, int], end_indices: dict[int, int], offer, *, max_phrase_tokens: int) -> None:
    tokens = _tokens(text)
    for index, token in enumerate(tokens):
        start, end = start_indices.get(offset + token.start), end_indices.get(offset + token.end)
        if start is None or end is None:
            continue
        size = end - start
        if size == 1 and _KANA.fullmatch(token.value):
            continue
        if token.value.isdecimal():
            continue
        if size == 1 and _HAN.search(token.value):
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
        if size >= 10 and has_no_space_content(token.value):
            # ICU can leave a complete unspaced run as one word. A few weak
            # grapheme windows allow later cross-site evidence to learn its parts.
            edges = [token.start, *(token.start + e for _, e in grapheme_spans(token.value))]
            stride = max(1, (size + 63) // 64)
            for begin in range(0, size - 1, stride):
                for after in range(begin + 2, min(size, begin + 6) + 1):
                    offer(edges[begin], edges[after], "unsegmented_span", 0.25)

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


__all__ = ["Proposal", "prepare_text", "propose", "sparse_lexical_tokens"]
