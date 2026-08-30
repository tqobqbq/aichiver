"""Pure, plane-neutral URL admission probability primitives."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
import math


class AdmissionSource(str, Enum):
    MODEL = "model"
    COLD_FALLBACK = "cold_fallback"


@dataclass(frozen=True, slots=True)
class AdmissionAssessment:
    source: AdmissionSource
    predicted_total: float | None
    trust: float | None
    exploration_bonus: float | None
    optimistic_value: float | None
    probability: float


def assess_admission_values(
    *,
    threshold: float,
    floor: float,
    cold_exploration: float,
    mature_exploration: float,
    learning_available: bool,
    predicted_total: int | float | None = None,
    trust: int | float | None = None,
    exploration_bonus: int | float | None = None,
) -> AdmissionAssessment:
    """Compute one normalized per-observation admission probability."""

    threshold_value = _probability(threshold, label="threshold")
    floor_value = _probability(floor, label="floor")
    cold = _probability(
        cold_exploration,
        label="cold_exploration",
        positive=True,
    )
    mature = _probability(
        mature_exploration,
        label="mature_exploration",
        positive=True,
    )
    if floor_value >= threshold_value:
        raise ValueError("floor must be lower than threshold")
    if mature > cold:
        raise ValueError("mature_exploration must not exceed cold_exploration")
    if type(learning_available) is not bool:
        raise TypeError("learning_available must be an exact bool")

    model_values = (predicted_total, trust, exploration_bonus)
    if not learning_available:
        if any(value is not None for value in model_values):
            raise ValueError(
                "unavailable learning must not carry model-dependent values"
            )
        return AdmissionAssessment(
            source=AdmissionSource.COLD_FALLBACK,
            predicted_total=None,
            trust=None,
            exploration_bonus=None,
            optimistic_value=None,
            probability=cold,
        )
    if any(value is None for value in model_values):
        raise ValueError(
            "available learning requires prediction, trust, and bonus"
        )
    prediction = _clamped_unit(predicted_total, label="predicted_total")
    normalized_trust = _clamped_unit(trust, label="trust")
    bonus = _clamped_unit(exploration_bonus, label="exploration_bonus")
    optimistic = _clamp(prediction + bonus * (1.0 - normalized_trust))
    if optimistic >= threshold_value:
        probability = 1.0
    elif optimistic < floor_value:
        probability = mature
    else:
        position = (optimistic - floor_value) / (
            threshold_value - floor_value
        )
        probability = _clamp(mature + (1.0 - mature) * position)
    return AdmissionAssessment(
        source=AdmissionSource.MODEL,
        predicted_total=prediction,
        trust=normalized_trust,
        exploration_bonus=bonus,
        optimistic_value=optimistic,
        probability=probability,
    )


def sample_admission_probability(
    assessment: AdmissionAssessment,
    *,
    draw: Callable[[], int | float] | None = None,
) -> bool:
    if type(assessment) is not AdmissionAssessment:
        raise TypeError("assessment must be AdmissionAssessment")
    probability = _probability(
        assessment.probability,
        label="assessment.probability",
        positive=True,
    )
    if probability == 1.0:
        return True
    if not callable(draw):
        raise ValueError("probabilistic admission requires an injected draw")
    observed = _number(draw(), label="draw result")
    if not 0.0 <= observed < 1.0:
        raise ValueError("draw result must be in [0, 1)")
    return observed < probability


def _clamped_unit(value: object, *, label: str) -> float:
    return _clamp(_number(value, label=label))


def _probability(
    value: object,
    *,
    label: str,
    positive: bool = False,
) -> float:
    result = _number(value, label=label)
    minimum = math.nextafter(0.0, 1.0) if positive else 0.0
    if not minimum <= result <= 1.0:
        interval = "(0, 1]" if positive else "[0, 1]"
        raise ValueError(f"{label} must be in {interval}")
    return result


def _number(value: object, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be numeric")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} must be finite") from exc
    if not math.isfinite(result):
        raise ValueError(f"{label} must be finite")
    return result


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


__all__ = [
    "AdmissionAssessment",
    "AdmissionSource",
    "assess_admission_values",
    "sample_admission_probability",
]
