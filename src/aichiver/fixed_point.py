"""Plane-neutral score normalization and fixed-point conversion."""

from __future__ import annotations

import math

SCORE_MAX = 100


def normalize_url_score(value: int) -> float:
    """Normalize a persisted SMALLINT score at the formula boundary."""

    return _normalize_score(value, label="score")


def normalize_one_hop_score(value: int | None) -> float | None:
    """Preserve unknown E1 as ``None`` and normalize every known value."""

    if value is None:
        return None
    return _normalize_score(value, label="one_hop_score")


def normalize_url_uncertainty(value: int) -> float:
    """Normalize a persisted SMALLINT uncertainty at the formula boundary."""

    return _normalize_score(value, label="uncertainty")


def clamp_unit_interval(value: int | float, *, label: str = "value") -> float:
    """Return a finite numeric input clamped to ``[0, 1]``."""

    result = require_finite_number(value, label=label)
    return max(0.0, min(1.0, result))


def require_unit_interval(value: object, *, label: str = "value") -> float:
    """Return a finite number already inside the closed unit interval."""

    result = require_finite_number(value, label=label)
    if not 0.0 <= result <= 1.0:
        raise ValueError(f"{label} must be in 0..1")
    return result


def unit_to_url_score(value: int | float) -> int:
    """Convert a unit-scale value to the canonical persisted score."""

    normalized = clamp_unit_interval(value, label="unit score")
    return clamp_fixed_point(
        SCORE_MAX * normalized,
        minimum=0,
        maximum=SCORE_MAX,
    )


def clamp_fixed_point(
    value: int | float,
    *,
    minimum: int,
    maximum: int,
) -> int:
    """Round a finite value once, then clamp it to inclusive integer bounds."""

    lower = require_exact_int(minimum, label="minimum")
    upper = require_exact_int(maximum, label="maximum")
    if lower > upper:
        raise ValueError("minimum must not exceed maximum")
    numeric = require_finite_number(value, label="value")
    return max(lower, min(upper, round(numeric)))


def _normalize_score(value: int, *, label: str) -> float:
    score = require_exact_int(value, label=label)
    return max(0, min(SCORE_MAX, score)) / SCORE_MAX


def require_exact_int(value: object, *, label: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{label} must be an integer")
    return value


def require_finite_number(value: object, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be a number")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} must be finite") from exc
    if not math.isfinite(result):
        raise ValueError(f"{label} must be finite")
    return result


__all__ = [
    "SCORE_MAX",
    "clamp_fixed_point",
    "clamp_unit_interval",
    "normalize_one_hop_score",
    "normalize_url_score",
    "normalize_url_uncertainty",
    "require_exact_int",
    "require_finite_number",
    "require_unit_interval",
    "unit_to_url_score",
]
