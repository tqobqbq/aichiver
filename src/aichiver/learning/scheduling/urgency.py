"""Deterministic recrawl urgency for the ascending-ID recrawl round."""

from __future__ import annotations

from dataclasses import dataclass
import math

from aichiver.fixed_point import clamp_fixed_point, normalize_url_score

URGENCY_MAX = 1_000_000
# Posterior logit sd (hundredths) at which a page counts as fully unlearned.
EPISTEMIC_SATURATION_HUNDREDTHS = 200


@dataclass(frozen=True, slots=True)
class UrlUrgencyState:
    """Only durable facts that are allowed to influence fetch urgency."""

    score: int
    epistemic: int
    processing_completed_count: int
    last_processing_attempted_at: int | None
    last_fetch_attempted_at: int | None
    sweep_started_at: int


@dataclass(frozen=True, slots=True)
class UrgencyParameters:
    """One immutable urgency formula contract."""

    urgency_max: int
    interest_floor: float
    uncertainty_weight: float
    base_interval_seconds: float
    completion_exponent: float
    urgency_scale: float


def fetch_urgency(
    state: UrlUrgencyState,
    parameters: UrgencyParameters,
) -> int:
    """Compute fixed-point urgency without failure-derived backoff."""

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
    uncertainty = min(1.0, state.epistemic / EPISTEMIC_SATURATION_HUNDREDTHS)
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


__all__ = ["EPISTEMIC_SATURATION_HUNDREDTHS", "URGENCY_MAX", "UrgencyParameters", "UrlUrgencyState", "fetch_urgency"]
