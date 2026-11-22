"""Shared ICU words, graphemes and exact domain-term spans for visible text.

ICU supplies multilingual base words. Domain terms add complete phrases without
removing the base words, so changing the lexicon never rewrites existing feature
identities. All offsets refer to normalized Python text, including non-BMP text.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from heapq import merge
from itertools import chain
from typing import Iterable, Iterator, Literal

import regex
from icu import BreakIterator, Locale

from aichiver.extract.primitives.unicode_scripts import has_no_space_content


TermMatchMode = Literal["word", "phrase", "no_space", "literal"]

_WHITESPACE_RE = regex.compile(r"\s+", regex.VERSION1)
_HORIZONTAL_SPACE_RE = regex.compile(r"\h+", regex.VERSION1)
_LINE_BREAK_RE = regex.compile(r"\R", regex.VERSION1)
_WORD_RE = regex.compile(r"[^\W_]+", regex.VERSION1)
_MAX_CACHED_TEXT_CHARS = 255


@dataclass(frozen=True, slots=True)
class LexicalWord:
    """A normalized word-like run and its span in normalized text."""

    value: str
    start: int
    end: int
    no_space: bool


@dataclass(frozen=True, slots=True)
class TermSpan:
    """A complete-grapheme term span in the normalized input text."""

    term: str
    start: int
    end: int


def normalize_text(value: str | None, *, preserve_newlines: bool = False) -> str:
    """Return the canonical text form shared by tokenization and matching."""

    if not value:
        return ""
    # Bound retained input size as well as entry count; never cache page bodies.
    normalize = _cached_normalize_text if len(value) <= _MAX_CACHED_TEXT_CHARS else _normalize_text
    return normalize(value, preserve_newlines)


def _normalize_text(value: str, preserve_newlines: bool) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    if preserve_newlines:
        return _HORIZONTAL_SPACE_RE.sub(" ", normalized).strip(" ")
    return _WHITESPACE_RE.sub(" ", normalized).strip()


_cached_normalize_text = lru_cache(maxsize=4096)(_normalize_text)


def grapheme_clusters(value: str | None) -> tuple[str, ...]:
    """Return UAX #29 extended grapheme clusters after normalization."""

    normalized = normalize_text(value)
    return tuple(normalized[start:end] for start, end in grapheme_spans(normalized))


def _icu_spans(text: str, *, words: bool = False) -> Iterator[tuple[int, int]]:
    iterator = (
        BreakIterator.createWordInstance(Locale.getRoot())
        if words else BreakIterator.createCharacterInstance(Locale.getRoot())
    )
    iterator.setText(text)
    # ICU offsets use UTF-16 code units. BMP-only text needs no offset map.
    offsets = None
    if any(ord(char) > 0xFFFF for char in text):
        offsets = [0]
        for index, char in enumerate(text):
            if ord(char) > 0xFFFF:
                offsets.append(index)
            offsets.append(index + 1)
    start = iterator.first()
    for end in iterator:
        if not words or iterator.getRuleStatus() >= 100:
            yield (start, end) if offsets is None else (offsets[start], offsets[end])
        start = end


def grapheme_spans(text: str) -> Iterator[tuple[int, int]]:
    """Yield complete ICU grapheme spans without normalizing or changing offsets."""

    yield from _icu_spans(text)


def lexical_words(
    value: str | None, *, domain_terms: Iterable[str] = (), preserve_newlines: bool = False,
) -> tuple[LexicalWord, ...]:
    """Return ICU base words and optional complete, overlapping domain terms."""

    normalized = normalize_text(value, preserve_newlines=preserve_newlines)
    base = _lexical_words_normalized(normalized)
    terms = tuple(domain_terms)
    if not terms:
        return base
    indexed = {(word.start, word.end): word for word in base}
    for span in term_occurrence_spans(normalized, terms, overlapping=True, preserve_newlines=preserve_newlines):
        indexed.setdefault(
            (span.start, span.end),
            LexicalWord(span.term, span.start, span.end, has_no_space_content(span.term)),
        )
    return tuple(indexed[key] for key in sorted(indexed))


def _lexical_words_normalized(normalized: str) -> tuple[LexicalWord, ...]:
    if not normalized:
        return ()

    words: list[LexicalWord] = []
    # Repeated graphemes share script checks within this call, never across pages.
    script_kind = lru_cache(maxsize=512)(has_no_space_content)
    clusters = iter(grapheme_spans(normalized))
    cluster = next(clusters, None)
    for start, end in _icu_spans(normalized, words=True):
        # Keep punctuation a hard feature boundary even where ICU treats an
        # apostrophe or connector as part of an alphabetic word.
        for match in _WORD_RE.finditer(normalized, start, end):
            if not any(char.isalnum() for char in match.group()):
                continue
            while cluster is not None and cluster[1] <= match.start():
                cluster = next(clusters, None)
            run_start = match.start()
            run_kind = script_kind(normalized[cluster[0]:cluster[1]])
            while cluster is not None and cluster[0] < match.end():
                left, right = cluster
                next_kind = script_kind(normalized[left:right])
                if next_kind != run_kind:
                    words.append(LexicalWord(normalized[run_start:left], run_start, left, run_kind))
                    run_start, run_kind = left, next_kind
                cluster = next(clusters, None)
            words.append(LexicalWord(normalized[run_start:match.end()], run_start, match.end(), run_kind))
    return tuple(words)


def balanced_tokens(values: Iterable[str], limit: int) -> tuple[str, ...]:
    """Select distinct tokens across the complete span, with deterministic ends."""

    distinct = tuple(dict.fromkeys(values))
    if len(distinct) <= limit:
        return distinct
    if limit <= 0:
        return ()
    if limit == 1:
        return (distinct[len(distinct) // 2],)
    return tuple(distinct[index * (len(distinct) - 1) // (limit - 1)] for index in range(limit))


def no_space_ngrams(value: str | None, *, limit: int) -> tuple[str, ...]:
    """Balanced 2–4 grapheme fallback across words, sizes and text positions."""

    return _no_space_ngrams_normalized(normalize_text(value), limit=limit)


def _no_space_ngrams_normalized(normalized: str, *, limit: int) -> tuple[str, ...]:
    streams: dict[int, list[str]] = {2: [], 3: [], 4: []}
    run: list[str] = []
    # Bound transient classification work without retaining the input text.
    script_kind = lru_cache(maxsize=512)(has_no_space_content)

    def flush() -> None:
        for size, tokens in streams.items():
            tokens.extend("".join(run[start:start + size]) for start in range(len(run) - size + 1))
        run.clear()

    for start, end in grapheme_spans(normalized):
        cluster = normalized[start:end]
        if script_kind(cluster):
            run.append(cluster)
        else:
            flush()
    flush()
    # Equal slots for each length; unused slots are offered to the remaining
    # streams. Sampling within a stream sees the entire text, not just its head.
    distinct = {size: tuple(dict.fromkeys(tokens)) for size, tokens in streams.items()}
    budgets = {size: 0 for size in streams}
    while sum(budgets.values()) < limit:
        progressed = False
        for size, tokens in distinct.items():
            if budgets[size] < len(tokens) and sum(budgets.values()) < limit:
                budgets[size] += 1
                progressed = True
        if not progressed:
            break
    return tuple(token for size, tokens in distinct.items() for token in balanced_tokens(tokens, budgets[size]))


def lexical_feature_tokens(
    value: str | None, *, domain_terms: Iterable[str] = (), limit: int = 64,
    max_token_bytes: int = 112,
) -> tuple[str, ...]:
    """One bounded word/phrase/domain/fallback contract shared by text fields."""

    normalized = normalize_text(value)
    words = _lexical_words_normalized(normalized)
    channels = (
        tuple(f"word:{word.value}" for word in words),
        tuple(f"phrase:{phrase}" for phrase in _word_phrases(normalized, words)),
        tuple(f"domain:{span.term}" for span in term_occurrence_spans(normalized, domain_terms)),
        tuple(f"ngram:{gram}" for gram in _no_space_ngrams_normalized(normalized, limit=limit)),
    )
    channels = tuple(tuple(dict.fromkeys(token for token in tokens if len(token.encode('utf-8')) <= max_token_bytes)) for tokens in channels)
    budgets = [0] * len(channels)
    while sum(budgets) < limit:
        progressed = False
        for index, tokens in enumerate(channels):
            if budgets[index] < len(tokens) and sum(budgets) < limit:
                budgets[index] += 1
                progressed = True
        if not progressed:
            break
    selected = tuple(balanced_tokens(tokens, count) for tokens, count in zip(channels, budgets))
    return tuple(tokens[position] for position in range(max(budgets, default=0)) for tokens in selected if position < len(tokens))



def word_tokens(value: str | None) -> list[str]:
    """Return normalized word-like tokens without subword expansion."""

    return [word.value for word in lexical_words(value)]


def _word_phrases(
    normalized: str, words: tuple[LexicalWord, ...], *, min_words: int = 2, max_words: int = 3,
) -> list[str]:
    """Build phrases from existing word spans without repeating ICU segmentation."""

    phrases: list[str] = []
    for size in range(min_words, max_words + 1):
        if len(words) < size:
            break
        for start in range(len(words) - size + 1):
            window = words[start : start + size]
            if not all(
                _is_whitespace_gap(normalized, left.end, right.start)
                for left, right in zip(window, window[1:])
            ):
                continue
            phrases.append(" ".join(word.value for word in window))
    return phrases


def term_match_mode(term: str | None) -> TermMatchMode | None:
    """Classify a profile term without invoking a language detector."""

    classify = _cached_term_match_mode if term is None or len(term) <= _MAX_CACHED_TEXT_CHARS else _term_match_mode
    return classify(term)


def _term_match_mode(term: str | None) -> TermMatchMode | None:
    normalized = normalize_text(term)
    if not normalized:
        return None
    if " " in normalized:
        # A phrase must consist entirely of word-like tokens separated by
        # whitespace.  Punctuation-bearing expressions such as ``C ++`` are
        # literal terms; otherwise the phrase matcher would silently reduce
        # them to the single word ``c``.
        words = lexical_words(normalized)
        if words and " ".join(word.value for word in words) == normalized:
            return "phrase"
    if has_no_space_content(normalized):
        return "no_space"
    return "word" if _WORD_RE.fullmatch(normalized) else "literal"


_cached_term_match_mode = lru_cache(maxsize=4096)(_term_match_mode)


def term_occurrence_counts(
    text: str | None,
    terms: Iterable[str],
) -> dict[str, int]:
    """Count normalized terms while parsing the input text only once.

    Keys are distinct normalized terms in input order, including terms with a
    zero count.  This is the page-scoring path for a growing approved lexicon;
    repeatedly running UAX segmentation for every term would make scoring cost
    grow with both page length and vocabulary size.
    """

    normalized_terms = tuple(
        dict.fromkeys(
            normalized
            for term in terms
            if (normalized := normalize_text(term))
        )
    )
    if not normalized_terms:
        return {}
    return _term_occurrence_counts_normalized(normalize_text(text), normalized_terms)


def _term_occurrence_counts_normalized(
    text: str, terms: Iterable[str], *, words: tuple[LexicalWord, ...] | None = None,
) -> dict[str, int]:
    """Count normalized text, optionally reusing its complete base-word spans."""
    counts = dict.fromkeys(terms, 0)
    for span in _term_occurrence_spans_normalized(text, tuple(counts), words=words):
        counts[span.term] += 1
    return counts


def term_occurrence_spans(
    text: str | None,
    terms: Iterable[str],
    *,
    overlapping: bool = False,
    preserve_newlines: bool = False,
) -> Iterator[TermSpan]:
    """Yield original matches ordered by their normalized ending offset.

    Matching uses the same word, phrase, no-space and literal rules as page
    scoring. This span view also requires complete graphemes. Preserved line
    breaks are hard boundaries, including for phrases; punctuation inside an
    explicit term remains significant. Only one pending match per term is kept.
    """

    normalized_text = normalize_text(text, preserve_newlines=preserve_newlines)
    normalized_terms = tuple(dict.fromkeys(
        normalized
        for term in terms
        if (normalized := normalize_text(term, preserve_newlines=preserve_newlines))
    ))
    if preserve_newlines and any(_LINE_BREAK_RE.search(term) for term in normalized_terms):
        raise ValueError("terms must contain no line breaks")
    yield from _term_occurrence_spans_normalized(
        normalized_text, normalized_terms,
        overlapping=overlapping, preserve_newlines=preserve_newlines,
    )


def _term_occurrence_spans_normalized(
    normalized_text: str,
    normalized_terms: tuple[str, ...],
    *,
    words: tuple[LexicalWord, ...] | None = None,
    overlapping: bool = False,
    preserve_newlines: bool = False,
) -> Iterator[TermSpan]:
    if not normalized_text or not normalized_terms:
        return
    # Phrase gaps also accept Python whitespace (including control separators
    # outside regex \s). This projection only filters; original offsets and
    # all boundary/overlap/line-break checks remain authoritative below.
    phrase_text = " ".join(normalized_text.split())
    normalized_terms = tuple(
        term for term in normalized_terms
        if term in normalized_text or (" " in term and term in phrase_text)
    )
    if not normalized_terms:
        return
    words = _lexical_words_normalized(normalized_text) if words is None else words
    boundaries = _term_boundaries(normalized_text)

    def matches(term: str) -> Iterator[TermSpan]:
        previous_end = -1
        # Filter before choosing non-overlapping matches: an incomplete
        # grapheme or cross-line hit must not hide a later valid occurrence.
        for start, end in _term_spans_normalized(
            normalized_text, term, words, overlapping=True,
        ):
            if not overlapping and start < previous_end:
                continue
            if not boundaries[start] or not boundaries[end]:
                continue
            if preserve_newlines and _LINE_BREAK_RE.search(normalized_text, start, end):
                continue
            previous_end = end
            yield TermSpan(term, start, end)

    yield from merge(
        *(matches(term) for term in normalized_terms),
        key=lambda span: (span.end, span.start, span.term),
    )


def _term_boundaries(text: str) -> bytearray:
    boundaries = bytearray(len(text) + 1)
    boundaries[0] = 1
    previous_alpha = False
    # Repeated graphemes share a script classification within this observation.
    # Keep the cache local: page text and its alphabet never become model state.
    alphabetic_clusters: dict[str, bool] = {}
    for start, end in grapheme_spans(text):
        cluster = text[start:end]
        alphabetic = alphabetic_clusters.get(cluster)
        if alphabetic is None:
            alphabetic = any(char.isalnum() for char in cluster) and not has_no_space_content(cluster)
            alphabetic_clusters[cluster] = alphabetic
        if alphabetic and previous_alpha:
            boundaries[start] = 0
        boundaries[end] = 1
        previous_alpha = alphabetic
    return boundaries


def lexical_tokens(value: str | None) -> list[str]:
    """Compact ICU words and adjacent no-space bigrams for density evidence.

    Bigrams include unknown characters that ICU emits as separate words.
    """

    normalized = normalize_text(value)
    result = [word.value for word in _lexical_words_normalized(normalized)]
    base_values = set(result)
    run: list[str] = []
    for start, end in chain(grapheme_spans(normalized), ((len(normalized), len(normalized)),)):
        cluster = normalized[start:end]
        if has_no_space_content(cluster):
            run.append(cluster)
        elif run:
            result.extend(
                token for index in range(len(run) - 1)
                if (token := "".join(run[index:index + 2])) not in base_values
            )
            run.clear()
    return result


def _is_whitespace_gap(text: str, start: int, end: int) -> bool:
    gap = text[start:end]
    return bool(gap) and all(char.isspace() for char in gap)


def _term_spans_normalized(
    normalized_text: str,
    normalized_term: str,
    words: tuple[LexicalWord, ...],
    *,
    overlapping: bool = False,
) -> Iterator[tuple[int, int]]:
    mode = term_match_mode(normalized_term)
    if mode == "no_space":
        cursor = 0
        while (start := normalized_text.find(normalized_term, cursor)) >= 0:
            end = start + len(normalized_term)
            yield start, end
            cursor = start + 1 if overlapping else end
        return
    if mode == "literal":
        yield from _literal_spans(normalized_text, normalized_term, overlapping=overlapping)
        return
    if mode == "phrase":
        target = tuple(word_tokens(normalized_term))
        if not target:
            return
        size = len(target)
        start = 0
        while start <= len(words) - size:
            window = words[start : start + size]
            matched = tuple(word.value for word in window) == target and all(
                _is_whitespace_gap(normalized_text, left.end, right.start)
                for left, right in zip(window, window[1:])
            )
            if matched:
                yield window[0].start, window[-1].end
                start += 1 if overlapping else size
            else:
                start += 1
        return
    for word in words:
        if word.value == normalized_term:
            yield word.start, word.end


def _literal_spans(
    text: str, term: str, *, overlapping: bool,
) -> Iterator[tuple[int, int]]:
    """Match punctuation-bearing terms only at alphanumeric boundaries."""

    cursor = 0
    while True:
        start = text.find(term, cursor)
        if start < 0:
            return
        end = start + len(term)
        left = text[start - 1] if start else ""
        right = text[end] if end < len(text) else ""
        if not _is_word_boundary_char(left) and not _is_word_boundary_char(right):
            yield start, end
        cursor = start + 1 if overlapping else end


def _is_word_boundary_char(value: str) -> bool:
    return bool(value) and (value.isalnum() or value == "_")


__all__ = [
    "LexicalWord",
    "TermMatchMode",
    "TermSpan",
    "balanced_tokens",
    "grapheme_clusters",
    "grapheme_spans",
    "lexical_tokens",
    "lexical_feature_tokens",
    "lexical_words",
    "normalize_text",
    "no_space_ngrams",
    "term_match_mode",
    "term_occurrence_counts",
    "term_occurrence_spans",
    "word_tokens",
]
