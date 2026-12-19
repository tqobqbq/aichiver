"""Plane-neutral immutable keyword matching snapshots with two-tier weights."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from aichiver.extract.primitives.lexical import normalize_text, _term_occurrence_counts_normalized


MAX_TERM_CODEPOINTS = 255
MAX_MATCHER_TERM_BYTES = 512
MAX_MATCHER_TERMS = 4_096
MAX_MATCHER_SNAPSHOT_BYTES = 128 * 1_024
MAX_MATCH_TEXT_CHARS = 2_048
MAX_MATCHER_VERSION_BYTES = 128
MIN_LINK_ADMISSION_WEIGHT = 0.5


@dataclass(frozen=True, slots=True)
class KeywordMatch:
    primary_hits: tuple[str, ...] = ()
    approved_hits: tuple[str, ...] = ()
    negative_hits: tuple[str, ...] = ()

    @property
    def has_positive(self) -> bool:
        return bool(self.primary_hits or self.approved_hits)


@dataclass(frozen=True, slots=True)
class KeywordMatcherSnapshot:
    """A normalized vocabulary shared safely by readers, admission, tokenizer, and page features.

    - ``primary_terms``: canonical name, aliases, transliterations (highest weight, link admission).
    - ``approved_terms``: base profile approved terms + pinned + Tier-A high-precision mined terms
      (link admission + adaptive tokenizer dictionary + page scoring).
    - ``context_terms``: Tier-B topic-correlated weighted terms for page scoring only (never link admission).
    - ``term_weights``: audited/calibrated continuous weights for approved terms (e.g. downweighting noisy
      profile terms like generic category words, weighting mined Tier-A terms by conservative log-odds).
    - ``negative_terms``: profile negative terms + mined hard-negative disambiguators.
    """

    version: str
    primary_terms: tuple[str, ...] = ()
    approved_terms: tuple[str, ...] = ()
    negative_terms: tuple[str, ...] = ()
    term_weights: tuple[tuple[str, float], ...] = ()
    context_terms: tuple[tuple[str, float], ...] = ()
    description: str = ""

    def __post_init__(self) -> None:
        version = _version(self.version)
        description = self.description.strip()
        if len(description.encode("utf-8")) > 4096:
            raise ValueError("matcher description exceeds 4096 UTF-8 bytes")
        primary = _normalize_terms(self.primary_terms)
        primary_set = set(primary)
        approved = tuple(
            term for term in _normalize_terms(self.approved_terms) if term not in primary_set
        )
        positive = primary_set | set(approved)
        negative = _normalize_terms(self.negative_terms)
        overlap = positive.intersection(negative)
        if overlap:
            raise ValueError(
                "positive and negative matcher terms overlap: "
                + ", ".join(sorted(overlap))
            )
        negative_set = set(negative)
        weights_map: dict[str, float] = {}
        for raw_term, weight in self.term_weights:
            norm = normalize_text(raw_term)
            if norm in positive and weight > 0.0:
                weights_map[norm] = float(weight)
        context_map: dict[str, float] = {}
        for raw_term, weight in self.context_terms:
            norm = _single_term(raw_term)
            if norm and norm not in positive and norm not in negative_set and weight > 0.0:
                context_map.setdefault(norm, float(weight))

        all_terms = (*primary, *approved, *negative, *context_map)
        if len(all_terms) > MAX_MATCHER_TERMS:
            raise ValueError(f"matcher snapshot exceeds {MAX_MATCHER_TERMS} terms")
        encoded_size = sum(len(term.encode("utf-8")) + 1 for term in all_terms)
        if encoded_size > MAX_MATCHER_SNAPSHOT_BYTES:
            raise ValueError(
                f"matcher snapshot exceeds {MAX_MATCHER_SNAPSHOT_BYTES} UTF-8 bytes"
            )
        object.__setattr__(self, "version", version)
        object.__setattr__(self, "primary_terms", primary)
        object.__setattr__(self, "approved_terms", approved)
        object.__setattr__(self, "negative_terms", negative)
        object.__setattr__(self, "term_weights", tuple(sorted(weights_map.items())))
        object.__setattr__(self, "context_terms", tuple(sorted(context_map.items())))
        object.__setattr__(self, "description", description)

    @classmethod
    def from_terms(
        cls,
        *,
        version: str,
        canonical_name: str = "",
        aliases: Iterable[str] = (),
        transliterations: Iterable[str] = (),
        approved_terms: Iterable[str] = (),
        negative_terms: Iterable[str] = (),
        term_weights: Iterable[tuple[str, float]] = (),
        context_terms: Iterable[tuple[str, float]] = (),
        description: str = "",
    ) -> KeywordMatcherSnapshot:
        return cls(
            version=version,
            primary_terms=(canonical_name, *aliases, *transliterations),
            approved_terms=tuple(approved_terms),
            negative_terms=tuple(negative_terms),
            term_weights=tuple(term_weights),
            context_terms=tuple(context_terms),
            description=description,
        )

    @property
    def confirmed_dictionary(self) -> tuple[str, ...]:
        """Atomic domain phrases fed back into the adaptive tokenizer."""
        return (*self.primary_terms, *self.approved_terms)

    def weight_of(self, term: str) -> float:
        for name, weight in self.term_weights:
            if name == term:
                return weight
        return 1.0

    def match(self, text: str | None) -> KeywordMatch:
        """Link/anchor matching uses primary + high-precision approved (weight >= 0.5) + negative."""
        bounded = (text or "")[:MAX_MATCH_TEXT_CHARS]
        admissible_approved = tuple(
            term for term in self.approved_terms if self.weight_of(term) >= MIN_LINK_ADMISSION_WEIGHT
        )
        all_terms = (*self.primary_terms, *admissible_approved, *self.negative_terms)
        if not bounded or not all_terms:
            return KeywordMatch()
        counts = _term_occurrence_counts_normalized(normalize_text(bounded), all_terms)
        return KeywordMatch(
            primary_hits=tuple(term for term in self.primary_terms if counts[term] > 0),
            approved_hits=tuple(term for term in admissible_approved if counts[term] > 0),
            negative_hits=tuple(term for term in self.negative_terms if counts[term] > 0),
        )


def _single_term(raw: object) -> str:
    if not isinstance(raw, str):
        raise TypeError("matcher terms must be text")
    term = normalize_text(raw)
    if not term:
        return ""
    if len(term.encode("utf-8")) > MAX_MATCHER_TERM_BYTES:
        raise ValueError(f"matcher term exceeds {MAX_MATCHER_TERM_BYTES} UTF-8 bytes")
    if len(term) > MAX_TERM_CODEPOINTS:
        raise ValueError(f"matcher term exceeds {MAX_TERM_CODEPOINTS} characters")
    return term


def _normalize_terms(values: Iterable[str]) -> tuple[str, ...]:
    normalized: dict[str, None] = {}
    for raw in values:
        term = _single_term(raw)
        if term:
            normalized.setdefault(term, None)
    return tuple(normalized)


def _version(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("matcher version must be non-empty text")
    normalized = value.strip()
    if len(normalized.encode("utf-8")) > MAX_MATCHER_VERSION_BYTES:
        raise ValueError(f"matcher version exceeds {MAX_MATCHER_VERSION_BYTES} UTF-8 bytes")
    if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
        raise ValueError("matcher version must not contain control characters")
    return normalized


__all__ = [
    "KeywordMatch",
    "KeywordMatcherSnapshot",
    "MAX_MATCHER_TERMS",
    "MAX_MATCHER_SNAPSHOT_BYTES",
    "MAX_MATCHER_TERM_BYTES",
    "MAX_MATCH_TEXT_CHARS",
    "MAX_TERM_CODEPOINTS",
]
