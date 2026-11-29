"""Bounded transient page observations built only from page content."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Literal

import numpy as np
from selectolax.parser import HTMLParser

from aichiver.extract.primitives.lexical import (
    normalize_text,
    _lexical_words_normalized,
    _term_occurrence_counts_normalized,
)
from aichiver.extract.readable_text import page_text_views
from aichiver.keyword_matcher import KeywordMatcherSnapshot


PAGE_MAX_DOCUMENT_CHARS = 500_000
PAGE_MAX_READABLE_CHARS = 65_536
PAGE_MAX_LABEL_CHARS = 200_000
PAGE_MAX_KEYWORDS_PER_KIND = 256
PAGE_MIN_LABEL_TEXT_CHARS = 40
PAGE_MIN_LABEL_TOKENS = 5
SCALAR_FEATURE_COUNT = 6

PageKeywordKind = Literal["approved", "negative"]


@dataclass(frozen=True, slots=True)
class PageKeywordMatch:
    term: str
    kind: PageKeywordKind
    occurrences: int


@dataclass(frozen=True, slots=True)
class PageDomEvidence:
    """Small review/provider projection; it contains no raw DOM or attributes."""

    is_probably_readable: bool
    paragraph_count: int
    content_block_count: int
    template_noise_ratio: float
    region_counts: tuple[tuple[str, int], ...]
    language: str | None = None


@dataclass(frozen=True, slots=True)
class PageFeatureExtraction:
    """One bounded observation shared by label providers and the dual-view page model."""

    readable_text: str
    keyword_matches: tuple[PageKeywordMatch, ...]
    dom: PageDomEvidence
    readable_char_count: int
    token_count: int
    truncated: bool
    keyword_score: float = 0.0
    label_text: str = ""
    label_skip_reason: Literal["html_character_limit", "label_text_character_limit"] | None = None
    primary_distinct: int = 0
    primary_occurrences: int = 0
    approved_weighted_score: float = 0.0
    context_weighted_score: float = 0.0
    negative_hits: int = 0

    @property
    def has_sufficient_label_evidence(self) -> bool:
        return (
            self.readable_char_count >= PAGE_MIN_LABEL_TEXT_CHARS
            and self.token_count >= PAGE_MIN_LABEL_TOKENS
        )

    def scalar_features(self) -> np.ndarray:
        """Compact 6-element decomposed keyword + negative + density + structure vector."""
        log_len = math.log1p(self.readable_char_count)
        pos_mass = self.primary_occurrences + self.approved_weighted_score + self.context_weighted_score
        return np.array([
            2.5 * math.log1p(3.0 * self.primary_distinct + 0.05 * math.log1p(self.primary_occurrences)),
            1.5 * math.log1p(self.approved_weighted_score),
            1.5 * math.log1p(self.context_weighted_score),
            math.log1p(self.negative_hits),
            math.log1p(pos_mass) / max(1.0, log_len),
            (log_len - 7.0) / 3.0 - (self.dom.template_noise_ratio - 0.2),
        ], dtype=np.float64)


def extract_vocabulary_page_features(
    document: str, vocabulary: KeywordMatcherSnapshot | None, *, tree: HTMLParser | None = None,
) -> PageFeatureExtraction:
    """Share the normalized two-tier vocabulary between prediction and training."""
    bounded_document = document[:PAGE_MAX_DOCUMENT_CHARS]
    document_truncated = len(document) > len(bounded_document)
    raw_readable, raw_label_text, signal = page_text_views(bounded_document, None if document_truncated else tree)
    label_skip_reason = (
        "html_character_limit" if document_truncated else
        "label_text_character_limit" if len(raw_label_text) > PAGE_MAX_LABEL_CHARS else None
    )
    readable = normalize_text(raw_readable)
    readable_text = readable[:PAGE_MAX_READABLE_CHARS].strip()
    readable_truncated = len(readable) > len(readable_text)
    return features_from_readable_text(
        readable_text, vocabulary, dom=_dom_evidence(signal),
        truncated=document_truncated or readable_truncated,
        label_text=raw_label_text.strip() if label_skip_reason is None else "",
        label_skip_reason=label_skip_reason,
    )


def features_from_readable_text(
    readable_text: str, vocabulary: KeywordMatcherSnapshot | None, *,
    dom: PageDomEvidence = PageDomEvidence(False, 0, 0, 0.2, ()),
    truncated: bool = False, label_text: str = "",
    label_skip_reason: Literal["html_character_limit", "label_text_character_limit"] | None = None,
) -> PageFeatureExtraction:
    """Score normalized readable text. Text-only archives have neutral DOM noise."""
    primary = approved = negative = ()
    weight_map: dict[str, float] = {}
    context_map: dict[str, float] = {}
    if vocabulary is not None:
        primary = vocabulary.primary_terms
        approved = (*primary, *vocabulary.approved_terms)
        negative = vocabulary.negative_terms
        weight_map = dict(vocabulary.term_weights)
        context_map = dict(vocabulary.context_terms)
    all_words = _lexical_words_normalized(readable_text)
    term_counts = _term_occurrence_counts_normalized(
        readable_text, (*approved, *negative, *context_map), words=all_words,
    )
    keyword_matches, keyword_truncated = _keyword_matches(term_counts, approved, negative)
    primary_set = set(primary)
    primary_hits = [term_counts.get(term, 0) for term in primary if term_counts.get(term, 0)]
    other_weighted = sum(
        weight_map.get(match.term, 1.0)
        for match in keyword_matches
        if match.kind == "approved" and match.term not in primary_set
    )
    context_weighted = sum(
        weight for term, weight in context_map.items() if term_counts.get(term, 0) > 0
    )
    neg_hits = sum(1 for match in keyword_matches if match.kind == "negative")
    kw_score = 3 * len(primary_hits) + other_weighted + context_weighted + 0.01 * math.log1p(sum(primary_hits))
    return PageFeatureExtraction(
        readable_text=readable_text,
        keyword_matches=keyword_matches,
        dom=dom,
        readable_char_count=len(readable_text),
        token_count=len(all_words),
        truncated=truncated or keyword_truncated,
        keyword_score=kw_score,
        label_text=label_text,
        label_skip_reason=label_skip_reason,
        primary_distinct=len(primary_hits),
        primary_occurrences=sum(primary_hits),
        approved_weighted_score=other_weighted,
        context_weighted_score=context_weighted,
        negative_hits=neg_hits,
    )


def _keyword_matches(
    counts: dict[str, int],
    approved: tuple[str, ...],
    negative: tuple[str, ...],
) -> tuple[tuple[PageKeywordMatch, ...], bool]:
    matches: list[PageKeywordMatch] = []
    truncated = False
    for kind, terms in (("approved", approved), ("negative", negative)):
        matched = sorted(term for term in terms if counts.get(term, 0) > 0)
        truncated |= len(matched) > PAGE_MAX_KEYWORDS_PER_KIND
        matches.extend(
            PageKeywordMatch(term=term, kind=kind, occurrences=counts[term])
            for term in matched[:PAGE_MAX_KEYWORDS_PER_KIND]
        )
    return tuple(matches), truncated


def _dom_evidence(signal: dict[str, object]) -> PageDomEvidence:
    return PageDomEvidence(
        is_probably_readable=signal["is_probably_readable"],
        paragraph_count=signal["paragraph_count"],
        content_block_count=signal["content_block_count"],
        template_noise_ratio=signal["template_noise_ratio"],
        region_counts=tuple(sorted(signal["region_counts"].items())),
        language=signal.get("derived_metadata", {}).get("language"),
    )


__all__ = [
    "PAGE_MAX_DOCUMENT_CHARS",
    "PAGE_MAX_KEYWORDS_PER_KIND",
    "PAGE_MAX_READABLE_CHARS",
    "PAGE_MIN_LABEL_TEXT_CHARS",
    "PAGE_MIN_LABEL_TOKENS",
    "SCALAR_FEATURE_COUNT",
    "PageDomEvidence",
    "PageFeatureExtraction",
    "PageKeywordKind",
    "PageKeywordMatch",
    "extract_vocabulary_page_features",
    "features_from_readable_text",
]
