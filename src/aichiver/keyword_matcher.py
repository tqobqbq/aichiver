"""Plane-neutral immutable keyword matching snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from aichiver.extract.primitives.lexical import normalize_text, term_occurrence_counts
from aichiver.learning.topic.term_tokens import (
    MAX_TERM_BYTES as MAX_MATCHER_TERM_BYTES,
    MAX_TERM_CODEPOINTS,
)


MAX_MATCHER_TERMS = 4_096
MAX_MATCHER_SNAPSHOT_BYTES = 128 * 1_024
MAX_MATCH_TEXT_CHARS = 2_048
MAX_MATCHER_VERSION_BYTES = 128


@dataclass(frozen=True, slots=True)
class KeywordMatch:
    primary_hits: tuple[str, ...] = ()
    approved_hits: tuple[str, ...] = ()
    negative_hits: tuple[str, ...] = ()
    domain_hits: tuple[str, ...] = ()

    @property
    def has_positive(self) -> bool:
        return bool(self.primary_hits or self.approved_hits)


@dataclass(frozen=True, slots=True)
class KeywordMatcherSnapshot:
    """A normalized vocabulary that can be shared safely by readers."""

    version: str
    primary_terms: tuple[str, ...] = ()
    approved_terms: tuple[str, ...] = ()
    negative_terms: tuple[str, ...] = ()
    domain_terms: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        version = _version(self.version)
        primary = _normalize_terms(self.primary_terms)
        primary_set = set(primary)
        approved = tuple(
            term for term in _normalize_terms(self.approved_terms) if term not in primary_set
        )
        positive = primary_set | set(approved)
        negative = _normalize_terms(self.negative_terms)
        domain = tuple(
            term for term in _normalize_terms(self.domain_terms)
            if term not in positive and term not in negative
        )
        overlap = positive.intersection(negative)
        if overlap:
            raise ValueError(
                "positive and negative matcher terms overlap: "
                + ", ".join(sorted(overlap))
            )
        if len(primary) + len(approved) + len(negative) + len(domain) > MAX_MATCHER_TERMS:
            raise ValueError(f"matcher snapshot exceeds {MAX_MATCHER_TERMS} terms")
        encoded_size = sum(
            len(term.encode("utf-8")) + 1
            for term in (*primary, *approved, *negative, *domain)
        )
        if encoded_size > MAX_MATCHER_SNAPSHOT_BYTES:
            raise ValueError(
                "matcher snapshot exceeds "
                f"{MAX_MATCHER_SNAPSHOT_BYTES} UTF-8 bytes"
            )
        object.__setattr__(self, "version", version)
        object.__setattr__(self, "primary_terms", primary)
        object.__setattr__(self, "approved_terms", approved)
        object.__setattr__(self, "negative_terms", negative)
        object.__setattr__(self, "domain_terms", domain)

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
        domain_terms: Iterable[str] = (),
    ) -> KeywordMatcherSnapshot:
        return cls(
            version=version,
            primary_terms=(canonical_name, *aliases, *transliterations),
            approved_terms=tuple(approved_terms),
            negative_terms=tuple(negative_terms),
            domain_terms=tuple(domain_terms),
        )

    def match(self, text: str | None) -> KeywordMatch:
        bounded = (text or "")[:MAX_MATCH_TEXT_CHARS]
        all_terms = (*self.primary_terms, *self.approved_terms, *self.negative_terms, *self.domain_terms)
        if not bounded or not all_terms:
            return KeywordMatch()
        counts = term_occurrence_counts(bounded, all_terms)
        return KeywordMatch(
            primary_hits=tuple(term for term in self.primary_terms if counts[term] > 0),
            approved_hits=tuple(term for term in self.approved_terms if counts[term] > 0),
            negative_hits=tuple(term for term in self.negative_terms if counts[term] > 0),
            domain_hits=tuple(term for term in self.domain_terms if counts[term] > 0),
        )


class AtomicKeywordMatcher:
    """Single-reference owner; readers never wait for snapshot publication."""

    __slots__ = ("_snapshot",)

    def __init__(self, snapshot: KeywordMatcherSnapshot) -> None:
        if type(snapshot) is not KeywordMatcherSnapshot:
            raise TypeError("snapshot must be KeywordMatcherSnapshot")
        self._snapshot = snapshot

    def snapshot(self) -> KeywordMatcherSnapshot:
        return self._snapshot

    def replace(self, snapshot: KeywordMatcherSnapshot) -> KeywordMatcherSnapshot:
        if type(snapshot) is not KeywordMatcherSnapshot:
            raise TypeError("snapshot must be KeywordMatcherSnapshot")
        previous = self._snapshot
        self._snapshot = snapshot
        return previous

    def match(self, text: str | None) -> KeywordMatch:
        return self.snapshot().match(text)


def _normalize_terms(values: Iterable[str]) -> tuple[str, ...]:
    normalized: dict[str, None] = {}
    for raw in values:
        if not isinstance(raw, str):
            raise TypeError("matcher terms must be text")
        term = normalize_text(raw)
        if not term:
            continue
        if len(term.encode("utf-8")) > MAX_MATCHER_TERM_BYTES:
            raise ValueError(
                f"matcher term exceeds {MAX_MATCHER_TERM_BYTES} UTF-8 bytes"
            )
        if len(term) > MAX_TERM_CODEPOINTS:
            raise ValueError(
                f"matcher term exceeds {MAX_TERM_CODEPOINTS} characters"
            )
        normalized.setdefault(term, None)
    return tuple(normalized)


def _version(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("matcher version must be non-empty text")
    normalized = value.strip()
    if len(normalized.encode("utf-8")) > MAX_MATCHER_VERSION_BYTES:
        raise ValueError(
            f"matcher version exceeds {MAX_MATCHER_VERSION_BYTES} UTF-8 bytes"
        )
    if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
        raise ValueError("matcher version must not contain control characters")
    return normalized


__all__ = [
    "AtomicKeywordMatcher",
    "KeywordMatch",
    "KeywordMatcherSnapshot",
    "MAX_MATCHER_TERMS",
    "MAX_MATCHER_SNAPSHOT_BYTES",
    "MAX_MATCHER_TERM_BYTES",
    "MAX_MATCH_TEXT_CHARS",
]
