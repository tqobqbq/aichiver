from __future__ import annotations

from dataclasses import fields, replace


from aichiver.learning.scheduling.urgency import (
    UrgencyParameters,
    UrlUrgencyState,
    fetch_urgency,
)


PARAMETERS = UrgencyParameters(
    urgency_max=1_000_000,
    interest_floor=0.1,
    base_interval_seconds=10.0,
    completion_exponent=1.0,
    urgency_scale=100.0,
)


def _state(**overrides: object) -> UrlUrgencyState:
    values: dict[str, object] = {
        "score": 100,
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
    )
    assert fetch_urgency(state, PARAMETERS) == PARAMETERS.urgency_max
    assert fetch_urgency(state, replace(PARAMETERS, urgency_scale=0.0)) == PARAMETERS.urgency_max


def test_fetch_urgency_uses_interest_age_interval_and_fixed_point_scale() -> None:
    assert fetch_urgency(_state(), PARAMETERS) == 1_000
    assert fetch_urgency(_state(score=0), PARAMETERS) == 100
    assert fetch_urgency(_state(score=50), PARAMETERS) == 550


def test_score_saturates_at_read_time() -> None:
    assert fetch_urgency(_state(score=32_767), PARAMETERS) == fetch_urgency(_state(score=100), PARAMETERS)
    assert fetch_urgency(_state(score=-32_768), PARAMETERS) == fetch_urgency(_state(score=0), PARAMETERS)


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
    state = _state(sweep_started_at=2**31 - 1)
    observed = [fetch_urgency(state, PARAMETERS) for _ in range(10)]
    assert observed == [PARAMETERS.urgency_max] * 10


def test_consecutive_failures_exponentially_reduce_recrawl_urgency() -> None:
    healthy = fetch_urgency(_state(processing_completed_count=1, processing_consecutive_failures=0), PARAMETERS)
    failing_once = fetch_urgency(_state(processing_completed_count=0, processing_consecutive_failures=1), PARAMETERS)
    failing_thrice = fetch_urgency(_state(processing_completed_count=0, processing_consecutive_failures=3), PARAMETERS)
    failing_many = fetch_urgency(_state(processing_completed_count=0, processing_consecutive_failures=20), PARAMETERS)
    assert failing_once == 500
    assert failing_thrice == 125
    assert failing_thrice < healthy
    assert failing_many == fetch_urgency(_state(processing_completed_count=0, processing_consecutive_failures=10), PARAMETERS)
    assert {field.name for field in fields(UrlUrgencyState)} == {
        "score",
        "processing_completed_count",
        "last_processing_attempted_at",
        "last_fetch_attempted_at",
        "sweep_started_at",
        "processing_consecutive_failures",
    }
