"""Deterministic first-generation scoring for non-HTML references."""

from __future__ import annotations

from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.parsing.links import ExtractedAsset


_REPLAY_POINTS = {
    "attachment": 0,
    "audio": 0,
    "embed": 15,
    "font": 40,
    "image": 8,
    "script": 45,
    "stylesheet": 50,
    "track": 10,
    "video": 0,
}
_TYPE_COST = {
    "attachment": 8,
    "audio": 15,
    "embed": 12,
    "font": 3,
    "image": 5,
    "script": 6,
    "stylesheet": 3,
    "track": 2,
    "video": 20,
}


def score_asset(
    reference: ExtractedAsset,
    *,
    source_direct_score: int,
    matcher: KeywordMatcherSnapshot | None = None,
) -> int:
    """Score topic usefulness and replay necessity without an ML model."""

    bounded_source = max(0, min(100, source_direct_score))
    source_points = round(25 * bounded_source / 100)
    semantic_points = _semantic_points(reference)
    keyword_points = _keyword_points(reference.semantic_text, matcher)
    replay_points = _REPLAY_POINTS[reference.kind]
    cost_penalty = _TYPE_COST[reference.kind]
    raw_score = (
        10
        + source_points
        + semantic_points
        + keyword_points
        + replay_points
        - cost_penalty
    )
    return max(0, min(100, raw_score))


def _semantic_points(reference: ExtractedAsset) -> int:
    region_points = {
        "article": 12,
        "main": 12,
        "related": 2,
        "body": 0,
        "aside": -4,
        "sidebar": -8,
        "comment": -6,
        "footer": -10,
        "nav": -10,
        "unknown": 0,
    }.get(reference.dom.region, 0)
    text_points = 4 if reference.semantic_text else 0
    role_points = 12 if reference.kind == "attachment" else 5 if reference.kind == "track" else 0
    return region_points + text_points + role_points


def _keyword_points(
    text: str | None,
    matcher: KeywordMatcherSnapshot | None,
) -> int:
    if matcher is None or not text:
        return 0
    matched = matcher.match(text)
    positive = 20 if matched.primary_hits else 10 if matched.approved_hits else 0
    negative = 20 if matched.negative_hits else 0
    return positive - negative


__all__ = ["score_asset"]
