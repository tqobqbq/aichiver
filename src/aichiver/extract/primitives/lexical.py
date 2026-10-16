"""Shared, language-neutral lexical primitives for visible text.

The crawler does not need a language-specific tokenizer in its hot path.  It
does need one stable Unicode boundary layer, though: all consumers must agree
on normalization, word boundaries and what a character means for scripts that
do not use spaces.  This module deliberately exposes small deterministic
building blocks rather than a learned vocabulary.

``regex`` is used for UAX #29 extended grapheme clusters (``\\X``).  Word
boundaries are deliberately punctuation-safe; a separate compact-run view is
available for mixed scripts such as ``第2章`` without allowing ``foo-bar`` to
become one n-gram stream.  No URL or HTML attribute is ever passed through
this module.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from heapq import merge
from typing import Iterable, Iterator, Literal

import regex

from aichiver.extract.primitives.unicode_scripts import has_no_space_content


TermMatchMode = Literal["word", "phrase", "no_space", "literal"]

_WHITESPACE_RE = regex.compile(r"\s+", regex.VERSION1)
_HORIZONTAL_SPACE_RE = regex.compile(r"\h+", regex.VERSION1)
_LINE_BREAK_RE = regex.compile(r"\R", regex.VERSION1)
_GRAPHEME_RE = regex.compile(r"\X", regex.VERSION1)
_WORD_RE = regex.compile(r"[^\W_]+", regex.VERSION1)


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
    normalized = unicodedata.normalize("NFKC", value).casefold()
    if preserve_newlines:
        return _HORIZONTAL_SPACE_RE.sub(" ", normalized).strip(" ")
    return _WHITESPACE_RE.sub(" ", normalized).strip()


def grapheme_clusters(value: str | None) -> tuple[str, ...]:
    """Return UAX #29 extended grapheme clusters after normalization."""

    normalized = normalize_text(value)
    return tuple(_GRAPHEME_RE.findall(normalized))


def lexical_words(value: str | None) -> tuple[LexicalWord, ...]:
    """Extract bounded word-like runs, splitting adjacent scripts safely.

    ``regex`` may return a single run for ``中文hello``.  Splitting that run
    by grapheme cluster rather than code point keeps combining marks and ZWJ
    sequences attached to their base while still giving the model separate
    script evidence.
    """

    return _lexical_words_normalized(normalize_text(value))


def _lexical_words_normalized(normalized: str) -> tuple[LexicalWord, ...]:
    if not normalized:
        return ()

    words: list[LexicalWord] = []
    for match in _WORD_RE.finditer(normalized):
        value = match.group(0)
        if not any(char.isalnum() for char in value):
            continue
        clusters = _GRAPHEME_RE.finditer(value)
        run_start = match.start()
        run_kind = has_no_space_content(next(clusters).group(0))
        for cluster in clusters:
            next_kind = has_no_space_content(cluster.group(0))
            if next_kind == run_kind:
                continue
            end = match.start() + cluster.start()
            words.append(
                LexicalWord(
                    value=normalized[run_start:end],
                    start=run_start,
                    end=end,
                    no_space=run_kind,
                )
            )
            run_start = end
            run_kind = next_kind
        words.append(
            LexicalWord(
                value=normalized[run_start:match.end()],
                start=run_start,
                end=match.end(),
                no_space=run_kind,
            )
        )
    return tuple(words)



def word_tokens(value: str | None) -> list[str]:
    """Return normalized word-like tokens without subword expansion."""

    return [word.value for word in lexical_words(value)]


def word_phrases(
    value: str | None,
    *,
    min_words: int = 2,
    max_words: int = 3,
) -> list[str]:
    """Return adjacent whitespace-delimited word phrases.

    Punctuation is a hard boundary.  This prevents a phrase candidate from
    joining the end of one sentence to the beginning of another merely because
    readable text was flattened from the DOM.
    """

    if min_words < 2 or max_words < min_words:
        raise ValueError("word phrase bounds are invalid")
    normalized = normalize_text(value)
    words = lexical_words(normalized)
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
    normalized_text = normalize_text(text)
    if not normalized_text:
        return {term: 0 for term in normalized_terms}
    words = lexical_words(normalized_text)
    return {
        term: sum(1 for _ in _term_spans_normalized(normalized_text, term, words))
        for term in normalized_terms
    }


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
    if not normalized_text or not normalized_terms:
        return
    words = _lexical_words_normalized(normalized_text)
    boundaries = bytearray(len(normalized_text) + 1)
    boundaries[0] = 1
    for match in _GRAPHEME_RE.finditer(normalized_text):
        boundaries[match.end()] = 1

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


def any_terms_match(text: str | None, terms: tuple[str, ...] | list[str]) -> bool:
    """Match many terms while tokenizing the input text only once."""

    normalized_text = normalize_text(text)
    if not normalized_text:
        return False
    words = lexical_words(normalized_text)
    for term in terms:
        normalized_term = normalize_text(term)
        if normalized_term and next(
            _term_spans_normalized(normalized_text, normalized_term, words), None,
        ) is not None:
            return True
    return False


def lexical_tokens(
    value: str | None,
    *,
    include_no_space_ngrams: bool = True,
    min_no_space_n: int = 2,
    max_no_space_n: int = 2,
) -> list[str]:
    """Compact token stream used by readable-text density evidence.

    The default emits each full run plus bigrams.
    """

    if min_no_space_n < 1 or max_no_space_n < min_no_space_n:
        raise ValueError("no-space n-gram bounds are invalid")
    result: list[str] = []
    for word in lexical_words(value):
        result.append(word.value)
        if not include_no_space_ngrams or not word.no_space:
            continue
        clusters = tuple(_GRAPHEME_RE.findall(word.value))
        if len(clusters) > max_no_space_n:
            result.extend(
                _ngrams_for_word(
                    word.value,
                    min_n=min_no_space_n,
                    max_n=max_no_space_n,
                )
            )
    return result


def _ngrams_for_word(value: str, *, min_n: int, max_n: int) -> Iterator[str]:
    clusters = tuple(_GRAPHEME_RE.findall(value))
    if min_n < 1 or max_n < min_n:
        raise ValueError("grapheme n-gram bounds are invalid")
    for n in range(min_n, max_n + 1):
        if len(clusters) < n:
            break
        for start in range(len(clusters) - n + 1):
            yield "".join(clusters[start : start + n])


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
    "any_terms_match",
    "grapheme_clusters",
    "lexical_tokens",
    "lexical_words",
    "normalize_text",
    "term_match_mode",
    "term_occurrence_counts",
    "term_occurrence_spans",
    "word_phrases",
    "word_tokens",
]
