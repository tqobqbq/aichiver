from __future__ import annotations

import math
from random import Random

import pytest

from aichiver.admission import (
    AdmissionAssessment,
    AdmissionSource,
    assess_admission_values,
    sample_admission_probability,
)
from aichiver.learning.discovery.policy import load_topic_learning_policy


def _policy_values(**overrides: float) -> dict[str, float]:
    values = {
        "threshold": 0.6,
        "floor": 0.2,
        "cold_exploration": 0.9,
        "mature_exploration": 0.02,
    }
    values.update(overrides)
    return values


def test_optimistic_value_clamps_each_normalized_input_before_combining() -> None:
    assessment = assess_admission_values(
        **_policy_values(),
        learning_available=True,
        predicted_total=-4.0,
        trust=-2.0,
        exploration_bonus=3.0,
    )

    assert assessment == AdmissionAssessment(
        source=AdmissionSource.MODEL,
        predicted_total=0.0,
        trust=0.0,
        exploration_bonus=1.0,
        optimistic_value=1.0,
        probability=1.0,
    )


def test_optimistic_value_uses_uncertainty_bonus_and_clamps_the_sum() -> None:
    assessment = assess_admission_values(
        **_policy_values(),
        learning_available=True,
        predicted_total=0.4,
        trust=0.25,
        exploration_bonus=0.4,
    )

    assert assessment.optimistic_value == pytest.approx(0.7)
    assert assessment.probability == 1.0


def test_probability_has_exact_threshold_floor_and_linear_semantics() -> None:
    policy = _policy_values()

    below_floor = assess_admission_values(
        **policy,
        learning_available=True,
        predicted_total=0.19,
        trust=1.0,
        exploration_bonus=0.0,
    )
    at_floor = assess_admission_values(
        **policy,
        learning_available=True,
        predicted_total=0.2,
        trust=1.0,
        exploration_bonus=0.0,
    )
    halfway = assess_admission_values(
        **policy,
        learning_available=True,
        predicted_total=0.4,
        trust=1.0,
        exploration_bonus=0.0,
    )
    at_threshold = assess_admission_values(
        **policy,
        learning_available=True,
        predicted_total=0.6,
        trust=1.0,
        exploration_bonus=0.0,
    )

    assert below_floor.probability == at_floor.probability == 0.02
    assert halfway.probability == pytest.approx(0.51)
    assert at_threshold.probability == 1.0


@pytest.mark.parametrize("field", ("predicted_total", "trust", "exploration_bonus"))
@pytest.mark.parametrize("value", (math.nan, math.inf, -math.inf))
def test_model_inputs_reject_non_finite_values(field: str, value: float) -> None:
    values: dict[str, object] = {
        "predicted_total": 0.5,
        "trust": 0.5,
        "exploration_bonus": 0.5,
    }
    values[field] = value

    with pytest.raises(ValueError, match="finite"):
        assess_admission_values(
            **_policy_values(),
            learning_available=True,
            **values,
        )


@pytest.mark.parametrize("value", (True, False, "0.5", None))
def test_available_model_inputs_require_exact_numeric_values(value: object) -> None:
    expected_error = ValueError if value is None else TypeError
    with pytest.raises(expected_error):
        assess_admission_values(
            **_policy_values(),
            learning_available=True,
            predicted_total=value,
            trust=0.5,
            exploration_bonus=0.5,
        )


def test_learning_unavailable_is_an_explicit_cold_high_recall_fallback() -> None:
    assessment = assess_admission_values(
        **_policy_values(),
        learning_available=False,
    )

    assert assessment == AdmissionAssessment(
        source=AdmissionSource.COLD_FALLBACK,
        predicted_total=None,
        trust=None,
        exploration_bonus=None,
        optimistic_value=None,
        probability=0.9,
    )


def test_unavailable_fallback_refuses_stale_model_values() -> None:
    with pytest.raises(ValueError, match="must not carry"):
        assess_admission_values(
            **_policy_values(),
            learning_available=False,
            predicted_total=0.8,
        )


@pytest.mark.parametrize(
    "overrides",
    (
        {"mature_exploration": 0.0},
        {"cold_exploration": 0.0},
        {"mature_exploration": 0.5, "cold_exploration": 0.4},
        {"floor": 0.6},
        {"threshold": math.nan},
    ),
)
def test_invalid_policy_values_fail_closed(
    overrides: dict[str, float],
) -> None:
    with pytest.raises(ValueError):
        assess_admission_values(
            **_policy_values(**overrides),
            learning_available=False,
        )


def test_sampling_is_deterministic_at_probability_one_without_rng() -> None:
    assessment = assess_admission_values(
        **_policy_values(),
        learning_available=True,
        predicted_total=1.0,
        trust=1.0,
        exploration_bonus=0.0,
    )

    assert sample_admission_probability(assessment) is True


def test_sampling_requires_an_injected_draw_below_probability_one() -> None:
    assessment = assess_admission_values(
        **_policy_values(),
        learning_available=False,
    )

    with pytest.raises(ValueError, match="requires an injected"):
        sample_admission_probability(assessment)
    assert sample_admission_probability(assessment, draw=lambda: 0.899) is True
    assert sample_admission_probability(assessment, draw=lambda: 0.9) is False
    assert sample_admission_probability(assessment, draw=Random(7).random) is True


def test_sampling_rejects_invalid_random_sources() -> None:
    assessment = assess_admission_values(
        **_policy_values(),
        learning_available=False,
    )

    with pytest.raises(ValueError, match="requires an injected"):
        sample_admission_probability(assessment, draw=0.1)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", (math.nan, math.inf, -math.inf, -0.1, 1.0, True))
def test_injected_draw_has_strict_half_open_unit_bounds(value: object) -> None:
    assessment = assess_admission_values(
        **_policy_values(),
        learning_available=False,
    )

    with pytest.raises((TypeError, ValueError)):
        sample_admission_probability(
            assessment,
            draw=lambda: value,  # type: ignore[return-value]
        )


def test_committed_topic_policy_admission_fields_drive_the_pure_policy() -> None:
    policy = load_topic_learning_policy().admission

    assessment = assess_admission_values(
        threshold=policy.threshold,
        floor=policy.floor,
        cold_exploration=policy.cold_exploration,
        mature_exploration=policy.mature_exploration,
        learning_available=False,
    )

    assert assessment.probability == policy.cold_exploration
    assert 0.0 < policy.mature_exploration <= policy.cold_exploration <= 1.0
