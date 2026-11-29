"""Deterministic recrawl urgency for the ascending-ID recrawl round."""

from __future__ import annotations

from dataclasses import dataclass
import math

from aichiver.fixed_point import clamp_fixed_point, normalize_url_score

URGENCY_MAX = 1_000_000


@dataclass(frozen=True, slots=True)
class UrlUrgencyState:
    """Only durable facts that are allowed to influence fetch urgency."""

    score: int
    processing_completed_count: int
    last_processing_attempted_at: int | None
    last_fetch_attempted_at: int | None
    sweep_started_at: int
    processing_consecutive_failures: int = 0


@dataclass(frozen=True, slots=True)
class UrgencyParameters:
    """One immutable urgency formula contract."""

    urgency_max: int
    interest_floor: float
    base_interval_seconds: float
    completion_exponent: float
    urgency_scale: float


def fetch_urgency(
    state: UrlUrgencyState,
    parameters: UrgencyParameters,
) -> int:
    """Compute fixed-point urgency with exponential backoff for consecutive failures."""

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

    interest = parameters.interest_floor + (1.0 - parameters.interest_floor) * normalize_url_score(state.score)
    if interest <= 0.0:
        return 0

    try:
        completion_factor = math.pow(
            1.0 + state.processing_completed_count,
            parameters.completion_exponent,
        )
    except OverflowError:
        return 0
    failure_backoff = math.pow(2.0, min(max(0, state.processing_consecutive_failures), 10))
    raw = (
        parameters.urgency_scale
        * interest
        * (age / parameters.base_interval_seconds)
        / (completion_factor * failure_backoff)
    )
    if math.isinf(raw) and raw > 0.0:
        return parameters.urgency_max
    return clamp_fixed_point(raw, minimum=0, maximum=parameters.urgency_max)


__all__ = ["URGENCY_MAX", "UrgencyParameters", "UrlUrgencyState", "fetch_urgency"]
