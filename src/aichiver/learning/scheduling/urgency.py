"""Deterministic fetch urgency for the ascending-ID frontier scan."""

from __future__ import annotations

from dataclasses import dataclass
import math

from aichiver.fixed_point import (
    clamp_fixed_point,
    normalize_url_score,
    normalize_url_uncertainty,
    require_exact_int,
    require_finite_number,
)

URGENCY_MAX = 1_000_000


@dataclass(frozen=True, slots=True)
class UrlUrgencyState:
    """Only durable facts that are allowed to influence fetch urgency."""

    score: int
    uncertainty: int
    processing_completed_count: int
    last_processing_attempted_at: int | None
    last_fetch_attempted_at: int | None
    sweep_started_at: int

    def __post_init__(self) -> None:
        require_exact_int(self.score, label="score")
        require_exact_int(self.uncertainty, label="uncertainty")
        completed = require_exact_int(
            self.processing_completed_count,
            label="processing_completed_count",
        )
        if completed < 0:
            raise ValueError("processing_completed_count must be non-negative")
        _optional_second(
            self.last_processing_attempted_at,
            label="last_processing_attempted_at",
        )
        _optional_second(
            self.last_fetch_attempted_at,
            label="last_fetch_attempted_at",
        )
        _second(self.sweep_started_at, label="sweep_started_at")


@dataclass(frozen=True, slots=True)
class UrgencyParameters:
    """One immutable urgency formula contract."""

    urgency_max: int
    interest_floor: float
    uncertainty_weight: float
    base_interval_seconds: float
    completion_exponent: float
    urgency_scale: float

    def __post_init__(self) -> None:
        maximum = require_exact_int(self.urgency_max, label="urgency_max")
        if maximum <= 0:
            raise ValueError("urgency_max must be positive")
        floor = require_finite_number(self.interest_floor, label="interest_floor")
        if not 0.0 <= floor <= 1.0:
            raise ValueError("interest_floor must be in [0, 1]")
        uncertainty_weight = require_finite_number(
            self.uncertainty_weight,
            label="uncertainty_weight",
        )
        if not 0.0 <= uncertainty_weight <= 1.0:
            raise ValueError("uncertainty_weight must be in [0, 1]")
        base_interval = require_finite_number(
            self.base_interval_seconds,
            label="base_interval_seconds",
        )
        if base_interval <= 0.0:
            raise ValueError("base_interval_seconds must be positive")
        completion_exponent = require_finite_number(
            self.completion_exponent,
            label="completion_exponent",
        )
        if completion_exponent < 0.0:
            raise ValueError("completion_exponent must be non-negative")
        urgency_scale = require_finite_number(
            self.urgency_scale,
            label="urgency_scale",
        )
        if urgency_scale < 0.0:
            raise ValueError("urgency_scale must be non-negative")
        object.__setattr__(self, "interest_floor", floor)
        object.__setattr__(self, "uncertainty_weight", uncertainty_weight)
        object.__setattr__(self, "base_interval_seconds", base_interval)
        object.__setattr__(self, "completion_exponent", completion_exponent)
        object.__setattr__(self, "urgency_scale", urgency_scale)


def fetch_urgency(
    state: UrlUrgencyState,
    parameters: UrgencyParameters,
) -> int:
    """Compute fixed-point urgency without failure-derived backoff."""

    if type(state) is not UrlUrgencyState:
        raise TypeError("state must be a UrlUrgencyState")
    if type(parameters) is not UrgencyParameters:
        raise TypeError("parameters must be UrgencyParameters")
    if state.last_processing_attempted_at is None:
        return parameters.urgency_max

    effective_last_attempt = max(
        state.last_processing_attempted_at,
        state.last_fetch_attempted_at
        if state.last_fetch_attempted_at is not None
        else state.last_processing_attempted_at,
    )
    age = max(0, state.sweep_started_at - effective_last_attempt)
    if age == 0 or parameters.urgency_scale == 0.0:
        return 0

    value = normalize_url_score(state.score)
    uncertainty = normalize_url_uncertainty(state.uncertainty)
    signal = value + parameters.uncertainty_weight * uncertainty * (1.0 - value)
    interest = parameters.interest_floor + (1.0 - parameters.interest_floor) * signal
    if interest <= 0.0:
        return 0

    try:
        completion_factor = math.pow(
            1.0 + state.processing_completed_count,
            parameters.completion_exponent,
        )
    except OverflowError:
        return 0
    raw = (
        parameters.urgency_scale
        * interest
        * (age / parameters.base_interval_seconds)
        / completion_factor
    )
    if math.isinf(raw) and raw > 0.0:
        return parameters.urgency_max
    return clamp_fixed_point(raw, minimum=0, maximum=parameters.urgency_max)


def _optional_second(value: object, *, label: str) -> int | None:
    if value is None:
        return None
    return _second(value, label=label)


def _second(value: object, *, label: str) -> int:
    result = require_exact_int(value, label=label)
    if result < 0:
        raise ValueError(f"{label} must be non-negative")
    return result


__all__ = ["URGENCY_MAX", "UrgencyParameters", "UrlUrgencyState", "fetch_urgency"]
