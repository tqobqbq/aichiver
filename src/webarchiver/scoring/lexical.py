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
from typing import Iterable, Iterator, Literal

import regex

from webarchiver.scoring.unicode_scripts import is_no_space_char


TermMatchMode = Literal["word", "phrase", "no_space", "literal"]

_WHITESPACE_RE = regex.compile(r"\s+", regex.VERSION1)
_GRAPHEME_RE = regex.compile(r"\X", regex.VERSION1)
_WORD_RE = regex.compile(r"[^\W_]+", regex.VERSION1)


@dataclass(frozen=True, slots=True)
class LexicalWord:
    """A normalized word-like run and its span in normalized text."""

    value: str
    start: int
    end: int
    no_space: bool


def normalize_text(value: str | None) -> str:
    """Return the canonical text form shared by tokenization and matching."""

    if not value:
        return ""
    normalized = unicodedata.normalize("NFKC", value).casefold()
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

    normalized = normalize_text(value)
    if not normalized:
        return ()

    words: list[LexicalWord] = []
    for match in _WORD_RE.finditer(normalized):
        clusters = tuple(_GRAPHEME_RE.finditer(match.group(0)))
        if not clusters or not any(_cluster_has_word_content(item.group(0)) for item in clusters):
            continue
        run_start = 0
        run_kind = _cluster_is_no_space(clusters[0].group(0))
        for index in range(1, len(clusters) + 1):
            next_kind = (
                _cluster_is_no_space(clusters[index].group(0))
                if index < len(clusters)
                else None
            )
            if next_kind == run_kind:
                continue
            first = clusters[run_start]
            last = clusters[index - 1]
            start = match.start() + first.start()
            end = match.start() + last.end()
            words.append(
                LexicalWord(
                    value=normalized[start:end],
                    start=start,
                    end=end,
                    no_space=bool(run_kind),
                )
            )
            run_start = index
            run_kind = next_kind
    return tuple(words)


def compact_grapheme_runs(value: str | None) -> tuple[LexicalWord, ...]:
    """Return contiguous word-content runs without splitting script changes.

    This view is for no-space candidate discovery.  Digits and adjacent
    no-space characters therefore stay together (``第2章``), while whitespace
    and punctuation terminate a run (``foo-bar`` becomes two runs).  The
    ordinary :func:`lexical_words` view remains split by script kind for stable
    word features and readable-text signatures.
    """

    normalized = normalize_text(value)
    if not normalized:
        return ()
    clusters = tuple(_GRAPHEME_RE.finditer(normalized))
    runs: list[LexicalWord] = []
    start_cluster: int | None = None
    for index, match in enumerate(clusters):
        cluster = match.group(0)
        if _cluster_has_word_content(cluster):
            if start_cluster is None:
                start_cluster = index
            continue
        if start_cluster is not None:
            runs.append(_compact_run(normalized, clusters, start_cluster, index))
            start_cluster = None
    if start_cluster is not None:
        runs.append(_compact_run(normalized, clusters, start_cluster, len(clusters)))
    return tuple(runs)


def word_tokens(value: str | None) -> list[str]:
    """Return normalized word-like tokens without subword expansion."""

    return [word.value for word in lexical_words(value)]


def grapheme_ngrams(
    value: str | None,
    *,
    min_n: int = 2,
    max_n: int = 6,
    no_space_only: bool = False,
    unique: bool = False,
) -> list[str]:
    """Generate bounded grapheme n-grams inside each lexical run.

    N-grams never cross a whitespace or punctuation boundary.  ``no_space_only``
    is useful for an explainable term miner; the online link model can leave it
    false to get the same subword fallback for every script.
    """

    if min_n < 1 or max_n < min_n:
        raise ValueError("grapheme n-gram bounds are invalid")
    result: list[str] = []
    seen: set[str] = set()
    for word in compact_grapheme_runs(value):
        clusters = tuple(_GRAPHEME_RE.findall(word.value))
        for n in range(min_n, max_n + 1):
            if len(clusters) < n:
                break
            for start in range(len(clusters) - n + 1):
                if no_space_only and not any(
                    _cluster_is_no_space(cluster)
                    for cluster in clusters[start : start + n]
                ):
                    continue
                gram = "".join(clusters[start : start + n])
                if unique and gram in seen:
                    continue
                result.append(gram)
                seen.add(gram)
    return result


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
    clusters = tuple(_GRAPHEME_RE.findall(normalized))
    if any(_cluster_is_no_space(cluster) for cluster in clusters):
        return "no_space"
    return "word" if _WORD_RE.fullmatch(normalized) else "literal"


def term_matches(text: str | None, term: str | None) -> bool:
    """Match a profile term using its explicit lexical boundary mode."""

    return term_occurrences(text, term) > 0


def term_occurrences(text: str | None, term: str | None) -> int:
    """Count non-overlapping, lexically valid occurrences of ``term``.

    Word and phrase terms count token/span matches; no-space terms intentionally
    use ordinary substring semantics.  Keeping the count beside ``term_matches``
    prevents page scoring and link scoring from drifting apart.
    """

    normalized_term = normalize_text(term)
    normalized_text = normalize_text(text)
    if not normalized_term or not normalized_text:
        return 0
    return _term_occurrences_normalized(
        normalized_text,
        normalized_term,
        lexical_words(normalized_text),
    )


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
        term: _term_occurrences_normalized(normalized_text, term, words)
        for term in normalized_terms
    }


def any_terms_match(text: str | None, terms: tuple[str, ...] | list[str]) -> bool:
    """Match many terms while tokenizing the input text only once."""

    normalized_text = normalize_text(text)
    if not normalized_text:
        return False
    words = lexical_words(normalized_text)
    for term in terms:
        normalized_term = normalize_text(term)
        if normalized_term and _term_occurrences_normalized(
            normalized_text,
            normalized_term,
            words,
        ) > 0:
            return True
    return False


def lexical_tokens(
    value: str | None,
    *,
    include_no_space_ngrams: bool = True,
    min_no_space_n: int = 2,
    max_no_space_n: int = 2,
) -> list[str]:
    """Compatibility token stream used by readable-text signatures.

    The default remains the historical full-run plus bigram stream.  Callers
    that need a wider feature range should use :func:`grapheme_ngrams`
    directly, which makes the budget explicit.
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


def _cluster_is_no_space(cluster: str) -> bool:
    return any(is_no_space_char(char) for char in cluster)


def has_no_space_grapheme(value: str | None) -> bool:
    """Whether a value contains at least one grapheme from a no-space script."""

    return any(_cluster_is_no_space(cluster) for cluster in grapheme_clusters(value))


def _cluster_has_word_content(cluster: str) -> bool:
    """Reject format-only clusters such as a standalone zero-width joiner."""

    return any(char.isalnum() or is_no_space_char(char) for char in cluster)


def _compact_run(
    normalized: str,
    clusters: tuple[regex.Match[str], ...],
    start: int,
    end: int,
) -> LexicalWord:
    first = clusters[start]
    last = clusters[end - 1]
    value = normalized[first.start() : last.end()]
    return LexicalWord(
        value=value,
        start=first.start(),
        end=last.end(),
        no_space=any(_cluster_is_no_space(item.group(0)) for item in clusters[start:end]),
    )


def _is_whitespace_gap(text: str, start: int, end: int) -> bool:
    gap = text[start:end]
    return bool(gap) and all(char.isspace() for char in gap)


def _term_occurrences_normalized(
    normalized_text: str,
    normalized_term: str,
    words: tuple[LexicalWord, ...],
) -> int:
    mode = term_match_mode(normalized_term)
    if mode == "no_space":
        return normalized_text.count(normalized_term)
    if mode == "literal":
        return _literal_occurrences(normalized_text, normalized_term)
    if mode == "phrase":
        target = tuple(word_tokens(normalized_term))
        if not target:
            return 0
        occurrences = 0
        size = len(target)
        start = 0
        while start <= len(words) - size:
            window = words[start : start + size]
            matched = tuple(word.value for word in window) == target and all(
                _is_whitespace_gap(normalized_text, left.end, right.start)
                for left, right in zip(window, window[1:])
            )
            if matched:
                occurrences += 1
                start += size
            else:
                start += 1
        return occurrences
    return sum(word.value == normalized_term for word in words)


def _literal_occurrences(text: str, term: str) -> int:
    """Count punctuation-bearing terms only at alphanumeric boundaries."""

    count = 0
    cursor = 0
    while True:
        start = text.find(term, cursor)
        if start < 0:
            return count
        end = start + len(term)
        left = text[start - 1] if start else ""
        right = text[end] if end < len(text) else ""
        if not _is_word_boundary_char(left) and not _is_word_boundary_char(right):
            count += 1
        cursor = end


def _is_word_boundary_char(value: str) -> bool:
    return bool(value) and (value.isalnum() or value == "_" or is_no_space_char(value))


__all__ = [
    "LexicalWord",
    "TermMatchMode",
    "any_terms_match",
    "compact_grapheme_runs",
    "grapheme_clusters",
    "grapheme_ngrams",
    "has_no_space_grapheme",
    "lexical_tokens",
    "lexical_words",
    "normalize_text",
    "term_match_mode",
    "term_matches",
    "term_occurrence_counts",
    "term_occurrences",
    "word_phrases",
    "word_tokens",
]
