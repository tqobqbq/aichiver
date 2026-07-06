from __future__ import annotations

from webarchiver.extract.readable_text import readable_text_preview
from webarchiver.scoring.scale import clamp_score
from webarchiver.scoring.topic_profile import TopicProfile
from webarchiver.scoring.topic_terms import normalize_term


TOPIC_PAGE_SCORER_VERSION = "topic-page-rule-v1"

_PRIMARY_HIT = 25       # per distinct canonical/alias/transliteration term, up to 2
_APPROVED_HIT = 10      # per distinct approved term, up to 3
_DENSITY_BONUS = 20     # >= 5 total primary-term occurrences
_NEGATIVE_HIT = -25     # per distinct negative term, up to 2
_NEUTRAL_SCORE = 50     # no profile yet: keep admission and asset capture alive


def score_topic_page(html: str, profile: TopicProfile | None) -> int:
    """Rule-based 0-100 topical score of a captured HTML page's readable text."""
    if profile is None:
        return _NEUTRAL_SCORE
    text = normalize_term(readable_text_preview(html or ""))
    if not text:
        return 0
    primary = _distinct_occurrences(text, (profile.canonical_name, *profile.aliases, *profile.transliterations))
    approved = _distinct_occurrences(text, profile.approved_terms)
    negative = _distinct_occurrences(text, profile.negative_terms)
    return clamp_score(
        _PRIMARY_HIT * min(len(primary), 2)
        + _APPROVED_HIT * min(len(approved), 3)
        + (_DENSITY_BONUS if sum(primary.values()) >= 5 else 0)
        + _NEGATIVE_HIT * min(len(negative), 2)
    )


def _distinct_occurrences(text: str, terms: tuple[str, ...]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for term in terms:
        normalized = normalize_term(term)
        if normalized and normalized not in counts:
            hits = text.count(normalized)
            if hits:
                counts[normalized] = hits
    return counts
