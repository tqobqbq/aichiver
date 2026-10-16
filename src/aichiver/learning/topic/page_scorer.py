from __future__ import annotations

from aichiver.extract.primitives.lexical import normalize_text, term_occurrence_counts
from aichiver.keyword_matcher import KeywordMatcherSnapshot


_PRIMARY_HIT = 25       # per distinct canonical/alias/transliteration term, up to 2
_APPROVED_HIT = 10      # per distinct approved term, up to 3
_DENSITY_BONUS = 20     # >= 5 total primary-term occurrences
_NEGATIVE_HIT = -25     # per distinct negative term, up to 2


def score_topic_text(text: str, vocabulary: KeywordMatcherSnapshot) -> int:
    """Rule-based 0-100 topical score of plain text without HTML parsing."""
    text = normalize_text(text)
    if not text:
        return 0
    counts = term_occurrence_counts(
        text,
        (*vocabulary.primary_terms, *vocabulary.approved_terms, *vocabulary.negative_terms),
    )
    primary = [counts[term] for term in vocabulary.primary_terms if counts[term]]
    approved = sum(1 for term in vocabulary.approved_terms if counts[term])
    negative = sum(1 for term in vocabulary.negative_terms if counts[term])
    return max(0, min(100, round(
        _PRIMARY_HIT * min(len(primary), 2)
        + _APPROVED_HIT * min(approved, 3)
        + (_DENSITY_BONUS if sum(primary) >= 5 else 0)
        + _NEGATIVE_HIT * min(negative, 2)
    )))
