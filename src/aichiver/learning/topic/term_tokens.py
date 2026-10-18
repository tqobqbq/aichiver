"""Bounded original-span candidates on an effective Unicode grapheme clock.

Alphabetic words stay whole; scripts without dependable word spaces also get
grapheme windows. Candidate generation never consults an approved vocabulary.
The normalized text and its word atoms are linear in input size, while emitted
occurrences remain lazy and ordered by their ending effective unit.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from heapq import merge

import regex

from aichiver.extract.primitives.lexical import grapheme_spans, normalize_text, term_occurrence_spans
from aichiver.extract.primitives.unicode_scripts import has_no_space_content


MAX_TERM_CODEPOINTS = 255
MAX_TERM_BYTES = 512

_LETTER_OR_NUMBER = regex.compile(r"[\p{L}\p{N}]")
_LINE_BREAK = regex.compile(r"\R")
_CONNECTORS = frozenset(("-", "‐", "'", "’", "_", "・", "·"))
_JOINS = _CONNECTORS | {"", " "}


@dataclass(frozen=True, slots=True)
class TokenizationParameters:
    max_term_graphemes: int = 32
    max_phrase_words: int = 5
    min_word_graphemes: int = 2
    min_cjk_graphemes: int = 2
    max_cjk_graphemes: int = 12

@dataclass(frozen=True, slots=True)
class TermOccurrence:
    term: str
    end_unit: int

@dataclass(frozen=True, slots=True)
class TokenizedText:
    """Text exposure and a repeatable, lazy, ordered occurrence iterable."""

    units: int
    occurrences: Iterable[TermOccurrence]

@dataclass(frozen=True, slots=True)
class _Atom:
    start: int
    end: int
    graphemes: int
    end_unit: int
    no_space: bool
    join: str | None


@dataclass(frozen=True, slots=True)
class _Occurrences:
    text: str
    atoms: list[_Atom]
    parameters: TokenizationParameters
    tracked_terms: tuple[str, ...]

    def __iter__(self) -> Iterator[TermOccurrence]:
        automatic = _occurrences(self.text, self.atoms, self.parameters)
        if not self.tracked_terms or not self.atoms:
            return automatic
        return _unique_occurrences(merge(
            automatic, _tracked_occurrences(self.text, self.atoms, self.tracked_terms),
            key=lambda occurrence: occurrence.end_unit,
        ))


def _normalize(text: str) -> str:
    return normalize_text(text, preserve_newlines=True)


def _atoms(text: str) -> tuple[int, list[_Atom]]:
    atoms: list[_Atom] = []
    units = 0
    for start, end in grapheme_spans(text):
        grapheme = text[start:end]
        if not _LETTER_OR_NUMBER.search(grapheme):
            continue
        units += 1
        no_space = has_no_space_content(grapheme)
        previous = atoms[-1] if atoms else None
        gap = text[previous.end : start] if previous else None
        if previous and not no_space and not previous.no_space and gap == "":
            atoms[-1] = _Atom(
                previous.start,
                end,
                previous.graphemes + 1,
                units,
                False,
                previous.join,
            )
        else:
            atoms.append(
                _Atom(
                    start,
                    end,
                    1,
                    units,
                    no_space,
                    gap if gap in _JOINS else None,
                )
            )
    return units, atoms


def _occurrences(
    text: str, atoms: list[_Atom], params: TokenizationParameters
) -> Iterator[TermOccurrence]:
    for end_index, last in enumerate(atoms):
        graphemes = content_graphemes = spaces = 0
        has_word = False
        for start_index in range(end_index, -1, -1):
            first = atoms[start_index]
            if start_index < end_index:
                join = atoms[start_index + 1].join
                if join is None:
                    break
                graphemes += len(join)
                spaces += join == " "
            graphemes += first.graphemes
            content_graphemes += first.graphemes
            if (
                graphemes > params.max_term_graphemes
                or spaces >= params.max_phrase_words
                or last.end - first.start > MAX_TERM_CODEPOINTS
            ):
                break
            has_word |= not first.no_space
            if has_word:
                if (
                    start_index == end_index
                    and content_graphemes < params.min_word_graphemes
                ):
                    continue
            elif not (
                params.min_cjk_graphemes
                <= content_graphemes
                <= params.max_cjk_graphemes
            ):
                continue
            term = text[first.start : last.end]
            if len(term.encode("utf-8")) > MAX_TERM_BYTES:
                break
            # Every atom span is visited once, including overlapping repeats.
            yield TermOccurrence(term=term, end_unit=last.end_unit)


def _tracked_vocabulary(terms: Iterable[str]) -> tuple[str, ...]:
    distinct: dict[str, None] = {}
    for term in terms:
        normalized = _normalize(term)
        # Pure symbols have no effective clock position. They remain available
        # to the rule matcher but do not participate in these statistics.
        if not _LETTER_OR_NUMBER.search(normalized):
            continue
        if len(normalized) > MAX_TERM_CODEPOINTS or len(normalized.encode("utf-8")) > MAX_TERM_BYTES:
            raise ValueError("tracked term exceeds its serialized size limit")
        if _LINE_BREAK.search(normalized):
            raise ValueError("tracked terms must contain no line breaks")
        distinct[normalized] = None
    return tuple(distinct)


def _tracked_occurrences(
    text: str, atoms: list[_Atom], terms: tuple[str, ...],
) -> Iterator[TermOccurrence]:
    ends = tuple(atom.end for atom in atoms)

    def cuts_atom(position: int) -> bool:
        index = bisect_right(ends, position)
        return index < len(atoms) and atoms[index].start < position

    for span in term_occurrence_spans(
        text, terms, overlapping=True, preserve_newlines=True,
    ):
        # Explicit terms may exceed discovery budgets or contain punctuation,
        # but approving a term must never enable a partial alphabetic word.
        if cuts_atom(span.start) or cuts_atom(span.end):
            continue
        last = bisect_right(ends, span.end) - 1
        if last >= 0:
            yield TermOccurrence(span.term, atoms[last].end_unit)


def _unique_occurrences(occurrences: Iterable[TermOccurrence]) -> Iterator[TermOccurrence]:
    end_unit = 0
    terms: set[str] = set()
    for occurrence in occurrences:
        if occurrence.end_unit != end_unit:
            end_unit = occurrence.end_unit
            terms.clear()
        if occurrence.term not in terms:
            terms.add(occurrence.term)
            yield occurrence


def tokenize_text(
    text: str,
    params: TokenizationParameters = TokenizationParameters(),
    *,
    tracked_terms: Iterable[str] = (),
) -> TokenizedText:
    """Normalize a page and lazily generate bounded original-span terms.

    Each grapheme containing a Unicode letter or number advances the clock,
    even when it emits no candidate. All other graphemes have zero exposure.
    Horizontal spaces and a single internal connector join adjacent content;
    every other gap, including line breaks, prevents a spanning candidate.
    Phrase length counts whitespace-separated parts, keeping connectors intact.

    Explicit tracked terms bypass discovery length and punctuation budgets,
    while retaining complete word/grapheme boundaries and line boundaries.
    Their spans join the unchanged automatic stream without double counting.
    """

    tracked = _tracked_vocabulary(tracked_terms)
    normalized = _normalize(text)
    units, atoms = _atoms(normalized)
    return TokenizedText(units, _Occurrences(normalized, atoms, params, tracked))


__all__ = [
    "MAX_TERM_BYTES",
    "MAX_TERM_CODEPOINTS",
    "TermOccurrence",
    "TokenizationParameters",
    "TokenizedText",
    "tokenize_text",
]
