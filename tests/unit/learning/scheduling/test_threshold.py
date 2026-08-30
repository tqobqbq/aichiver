from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from aichiver.learning.scheduling.threshold import (
    RoundThresholdController,
    ThresholdParameters,
)


PARAMETERS = ThresholdParameters(
    threshold_min=1,
    urgency_max=1_000,
    target_fraction=0.1,
    adapt_rate=0.5,
    deadband=0.05,
    min_change_factor=0.8,
    max_change_factor=1.25,
)


def test_current_threshold_is_immutable_and_only_ordinary_observations_count() -> None:
    controller = RoundThresholdController(threshold_round=100)
    selected = controller.observe_ordinary(selected=True)
    skipped = selected.observe_ordinary(selected=False)
    assert controller.considered_count == 0
    assert controller.selected_count == 0
    assert skipped.considered_count == 2
    assert skipped.selected_count == 1
    assert skipped.threshold_round == controller.threshold_round
    with pytest.raises(FrozenInstanceError):
        controller.threshold_round = 50  # type: ignore[misc]


def test_recovered_or_empty_round_keeps_the_current_threshold() -> None:
    recovered = RoundThresholdController(
        threshold_round=100,
        recovered_round=True,
        considered_count=100,
        selected_count=100,
    )
    empty = RoundThresholdController(threshold_round=100)
    assert recovered.next_threshold(PARAMETERS) == 100
    assert empty.next_threshold(PARAMETERS) == 100


def test_target_is_ceil_fraction_and_not_a_selection_budget() -> None:
    controller = RoundThresholdController(threshold_round=100)
    for _ in range(11):
        controller = controller.observe_ordinary(selected=True)
    assert controller.target_count(PARAMETERS) == 2
    assert controller.selected_count == 11
    assert controller.next_threshold(PARAMETERS) > controller.threshold_round


def test_deadband_is_inclusive() -> None:
    parameters = ThresholdParameters(
        threshold_min=1,
        urgency_max=1_000,
        target_fraction=0.9,
        adapt_rate=0.5,
        deadband=0.1,
        min_change_factor=0.8,
        max_change_factor=1.25,
    )
    lower = RoundThresholdController(
        threshold_round=100,
        considered_count=10,
        selected_count=8,
    )
    upper = RoundThresholdController(
        threshold_round=100,
        considered_count=10,
        selected_count=10,
    )
    assert lower.next_threshold(parameters) == 100
    assert upper.next_threshold(parameters) == 100


def test_threshold_moves_in_the_correct_direction_with_single_round_caps() -> None:
    too_few = RoundThresholdController(
        threshold_round=100,
        considered_count=100,
        selected_count=0,
    )
    too_many = RoundThresholdController(
        threshold_round=100,
        considered_count=100,
        selected_count=100,
    )
    assert too_few.next_threshold(PARAMETERS) == 80
    assert too_many.next_threshold(PARAMETERS) == 125


def test_next_threshold_stays_in_the_reachable_configured_range() -> None:
    upper = RoundThresholdController(
        threshold_round=900,
        considered_count=100,
        selected_count=100,
    )
    lower = RoundThresholdController(
        threshold_round=10,
        considered_count=100,
        selected_count=0,
    )
    parameters = ThresholdParameters(
        threshold_min=9,
        urgency_max=1_000,
        target_fraction=0.1,
        adapt_rate=0.5,
        deadband=0.05,
        min_change_factor=0.8,
        max_change_factor=1.25,
    )
    assert upper.next_threshold(parameters) == 1_000
    assert lower.next_threshold(parameters) == 9


def test_invalid_controller_counts_and_threshold_range_are_rejected() -> None:
    with pytest.raises(ValueError, match="selected_count"):
        RoundThresholdController(
            threshold_round=100,
            considered_count=1,
            selected_count=2,
        )
    outside = RoundThresholdController(threshold_round=1_001)
    with pytest.raises(ValueError, match="outside"):
        outside.next_threshold(PARAMETERS)


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("threshold_min", -1),
        ("urgency_max", 0),
        ("target_fraction", 0.0),
        ("adapt_rate", 1.1),
        ("deadband", 1.0),
        ("min_change_factor", 1.1),
        ("max_change_factor", 0.9),
    ),
)
def test_invalid_threshold_parameters_are_rejected(field: str, value: object) -> None:
    values = {
        "threshold_min": 1,
        "urgency_max": 1_000,
        "target_fraction": 0.1,
        "adapt_rate": 0.5,
        "deadband": 0.05,
        "min_change_factor": 0.8,
        "max_change_factor": 1.25,
    }
    values[field] = value
    with pytest.raises((TypeError, ValueError)):
        ThresholdParameters(**values)  # type: ignore[arg-type]
