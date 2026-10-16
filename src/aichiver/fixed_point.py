"""Score normalization and fixed-point conversion."""

from __future__ import annotations

SCORE_MAX = 100


def normalize_url_score(value: int) -> float:
    """Normalize a persisted score; package-written values outside 0..100 saturate."""

    return max(0, min(SCORE_MAX, value)) / SCORE_MAX


def normalize_one_hop_score(value: int | None) -> float | None:
    """Preserve unknown E1 as ``None`` and normalize every known value."""

    return None if value is None else normalize_url_score(value)


def normalize_url_uncertainty(value: int) -> float:
    return normalize_url_score(value)


def clamp_unit_interval(value: float) -> float:
    return max(0.0, min(1.0, value))


def unit_to_url_score(value: float) -> int:
    """Convert a unit-scale value to the canonical persisted score."""

    return round(SCORE_MAX * clamp_unit_interval(value))


def clamp_fixed_point(value: float, *, minimum: int, maximum: int) -> int:
    """Round a finite value once, then clamp it to inclusive integer bounds."""

    return max(minimum, min(maximum, round(value)))


__all__ = [
    "SCORE_MAX",
    "clamp_fixed_point",
    "clamp_unit_interval",
    "normalize_one_hop_score",
    "normalize_url_score",
    "normalize_url_uncertainty",
    "unit_to_url_score",
]
