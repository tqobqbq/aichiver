from __future__ import annotations

from dataclasses import fields, replace

import pytest

from aichiver.learning.scheduling.urgency import (
    UrgencyParameters,
    UrlUrgencyState,
    fetch_urgency,
)


PARAMETERS = UrgencyParameters(
    urgency_max=1_000_000,
    interest_floor=0.1,
    uncertainty_weight=0.5,
    base_interval_seconds=10.0,
    completion_exponent=1.0,
    urgency_scale=100.0,
)


def _state(**overrides: object) -> UrlUrgencyState:
    values: dict[str, object] = {
        "score": 100,
        "uncertainty": 0,
        "processing_completed_count": 0,
        "last_processing_attempted_at": 0,
        "last_fetch_attempted_at": None,
        "sweep_started_at": 100,
    }
    values.update(overrides)
    return UrlUrgencyState(**values)  # type: ignore[arg-type]


def test_never_processed_url_always_receives_maximum_urgency() -> None:
    state = _state(
        last_processing_attempted_at=None,
        last_fetch_attempted_at=99,
        score=-32_768,
        uncertainty=-32_768,
    )
    assert fetch_urgency(state, PARAMETERS) == PARAMETERS.urgency_max
    assert fetch_urgency(state, replace(PARAMETERS, urgency_scale=0.0)) == PARAMETERS.urgency_max


def test_fetch_urgency_uses_interest_age_interval_and_fixed_point_scale() -> None:
    assert fetch_urgency(_state(), PARAMETERS) == 1_000
    assert fetch_urgency(_state(score=0), PARAMETERS) == 100
    assert fetch_urgency(_state(score=0, uncertainty=100), PARAMETERS) == 550


def test_score_and_uncertainty_are_clamped_at_read_time() -> None:
    assert fetch_urgency(_state(score=32_767), PARAMETERS) == fetch_urgency(
        _state(score=100),
        PARAMETERS,
    )
    assert fetch_urgency(
        _state(score=-32_768, uncertainty=32_767),
        PARAMETERS,
    ) == fetch_urgency(_state(score=0, uncertainty=100), PARAMETERS)


def test_more_completed_processing_monotonically_reduces_urgency() -> None:
    values = [
        fetch_urgency(_state(processing_completed_count=count), PARAMETERS)
        for count in (0, 1, 3, 9)
    ]
    assert values == sorted(values, reverse=True)
    assert values == [1_000, 500, 250, 100]


def test_most_recent_processing_or_fetch_attempt_controls_age() -> None:
    old = fetch_urgency(
        _state(last_processing_attempted_at=10, last_fetch_attempted_at=20),
        PARAMETERS,
    )
    recent = fetch_urgency(
        _state(last_processing_attempted_at=10, last_fetch_attempted_at=90),
        PARAMETERS,
    )
    assert old == 800
    assert recent == 100
    assert recent < old


def test_future_or_current_attempt_has_zero_age_and_zero_urgency() -> None:
    assert fetch_urgency(_state(last_processing_attempted_at=100), PARAMETERS) == 0
    assert fetch_urgency(_state(last_fetch_attempted_at=101), PARAMETERS) == 0


def test_fixed_point_urgency_is_bounded_and_repeatable() -> None:
    state = _state(sweep_started_at=10**12)
    observed = [fetch_urgency(state, PARAMETERS) for _ in range(10)]
    assert observed == [PARAMETERS.urgency_max] * 10


def test_failure_facts_are_structurally_excluded_from_urgency_inputs() -> None:
    assert {field.name for field in fields(UrlUrgencyState)} == {
        "score",
        "uncertainty",
        "processing_completed_count",
        "last_processing_attempted_at",
        "last_fetch_attempted_at",
        "sweep_started_at",
    }


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("urgency_max", 0),
        ("interest_floor", -0.1),
        ("uncertainty_weight", 1.1),
        ("base_interval_seconds", 0.0),
        ("completion_exponent", -1.0),
        ("urgency_scale", float("nan")),
    ),
)
def test_invalid_urgency_parameters_are_rejected(field: str, value: object) -> None:
    values = {
        "urgency_max": 1_000,
        "interest_floor": 0.1,
        "uncertainty_weight": 0.5,
        "base_interval_seconds": 10.0,
        "completion_exponent": 1.0,
        "urgency_scale": 100.0,
    }
    values[field] = value
    with pytest.raises((TypeError, ValueError)):
        UrgencyParameters(**values)  # type: ignore[arg-type]


def test_invalid_urgency_state_is_rejected() -> None:
    with pytest.raises(ValueError, match="processing_completed_count"):
        _state(processing_completed_count=-1)
    with pytest.raises(ValueError, match="sweep_started_at"):
        _state(sweep_started_at=-1)
