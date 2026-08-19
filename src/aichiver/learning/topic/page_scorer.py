from __future__ import annotations

from collections.abc import Iterable

from aichiver.extract.readable_text import readable_text_preview
from aichiver.extract.primitives.lexical import normalize_text, term_occurrence_counts
from aichiver.learning.topic.profile import TopicProfile
from aichiver.learning.topic.scale import clamp_score


TOPIC_PAGE_SCORER_VERSION = "topic-page-rule-v2"

_PRIMARY_HIT = 25       # per distinct canonical/alias/transliteration term, up to 2
_APPROVED_HIT = 10      # per distinct approved term, up to 3
_DENSITY_BONUS = 20     # >= 5 total primary-term occurrences
_NEGATIVE_HIT = -25     # per distinct negative term, up to 2
_NEUTRAL_SCORE = 50     # no profile yet: keep admission and asset capture alive


def score_topic_page(html: str, profile: TopicProfile | None) -> int:
    """Rule-based 0-100 topical score of a captured HTML page's readable text."""
    if profile is None:
        return _NEUTRAL_SCORE
    text = normalize_text(readable_text_preview(html or ""))
    if not text:
        return 0
    primary_terms = _normalized_terms(
        (profile.canonical_name, *profile.aliases, *profile.transliterations)
    )
    approved_terms = _normalized_terms(profile.approved_terms)
    negative_terms = _normalized_terms(profile.negative_terms)
    counts = term_occurrence_counts(
        text,
        (*primary_terms, *approved_terms, *negative_terms),
    )
    primary = _present_occurrences(counts, primary_terms)
    approved = _present_occurrences(counts, approved_terms)
    negative = _present_occurrences(counts, negative_terms)
    return clamp_score(
        _PRIMARY_HIT * min(len(primary), 2)
        + _APPROVED_HIT * min(len(approved), 3)
        + (_DENSITY_BONUS if sum(primary.values()) >= 5 else 0)
        + _NEGATIVE_HIT * min(len(negative), 2)
    )


def _normalized_terms(terms: Iterable[str]) -> tuple[str, ...]:
    normalized_terms: dict[str, None] = {}
    for term in terms:
        normalized = normalize_text(term)
        if normalized:
            normalized_terms.setdefault(normalized, None)
    return tuple(normalized_terms)


def _present_occurrences(
    counts: dict[str, int],
    terms: tuple[str, ...],
) -> dict[str, int]:
    return {term: counts[term] for term in terms if counts.get(term, 0) > 0}
