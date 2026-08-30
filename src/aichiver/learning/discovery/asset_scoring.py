"""Deterministic first-generation scoring for non-HTML references."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.parsing.links import ExtractedAsset


ASSET_SCORER_VERSION = "asset-rules-v1"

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


@dataclass(frozen=True, slots=True)
class AssetScore:
    score: int
    raw_score: int
    source_points: int
    semantic_points: int
    keyword_points: int
    replay_points: int
    cost_penalty: int
    scorer_version: str = ASSET_SCORER_VERSION

    def __post_init__(self) -> None:
        if not 0 <= self.score <= 100:
            raise ValueError("asset score must be in 0..100")
        if self.score != max(0, min(100, self.raw_score)):
            raise ValueError("asset score does not match its clamped breakdown")


def score_asset(
    reference: ExtractedAsset,
    *,
    source_direct_score: int,
    matcher: KeywordMatcherSnapshot | None = None,
    estimated_bytes: int | None = None,
) -> AssetScore:
    """Score topic usefulness and replay necessity without an ML model."""

    if type(reference) is not ExtractedAsset:
        raise TypeError("reference must be ExtractedAsset")
    if isinstance(source_direct_score, bool) or not isinstance(source_direct_score, int):
        raise TypeError("source_direct_score must be an integer")
    if matcher is not None and type(matcher) is not KeywordMatcherSnapshot:
        raise TypeError("matcher must be KeywordMatcherSnapshot or None")
    if estimated_bytes is not None and (
        isinstance(estimated_bytes, bool)
        or not isinstance(estimated_bytes, int)
        or estimated_bytes < 0
    ):
        raise ValueError("estimated_bytes must be a non-negative integer or None")

    bounded_source = max(0, min(100, source_direct_score))
    source_points = round(25 * bounded_source / 100)
    semantic_points = _semantic_points(reference)
    keyword_points = _keyword_points(reference.semantic_text, matcher)
    replay_points = _REPLAY_POINTS[reference.kind]
    cost_penalty = _TYPE_COST[reference.kind] + _size_penalty(estimated_bytes)
    raw_score = (
        10
        + source_points
        + semantic_points
        + keyword_points
        + replay_points
        - cost_penalty
    )
    return AssetScore(
        score=max(0, min(100, raw_score)),
        raw_score=raw_score,
        source_points=source_points,
        semantic_points=semantic_points,
        keyword_points=keyword_points,
        replay_points=replay_points,
        cost_penalty=cost_penalty,
    )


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


def _size_penalty(estimated_bytes: int | None) -> int:
    if estimated_bytes is None or estimated_bytes <= 512 * 1024:
        return 0
    if estimated_bytes <= 2 * 1024 * 1024:
        return 5
    if estimated_bytes <= 10 * 1024 * 1024:
        return 10
    return 15


__all__ = [
    "ASSET_SCORER_VERSION",
    "AssetScore",
    "score_asset",
]
