from __future__ import annotations

import pytest

from site_package_sdk import FeatureVector, LearningPrediction

from aichiver.site_ai.extensions.discovery_feedback import (
    MAX_DISCOVERY_AUTHORITATIVE_VALUES,
    DiscoveryFeedbackSummary,
    DiscoverySummaryKind,
    SelectedDiscoveryFeedback,
)
from aichiver.site_ai.extensions.fast_feedback import (
    FastFeedbackHistory,
    FastFeedbackSelectionBranch,
)


def _selected_feedback(**overrides: object) -> SelectedDiscoveryFeedback:
    prediction = LearningPrediction(
        expected_value=0.6,
        model_confidence=0.7,
        trust=0.8,
        model_lineage="direct-v1",
        feature_schema_version=1,
        calibration_contract="unit-v1",
        served_update_counter=3,
    )
    values: dict[str, object] = {
        "url_id": 7,
        "submission_index": 0,
        "history": FastFeedbackHistory.NEW,
        "selection_branch": FastFeedbackSelectionBranch.HISTORY,
        "features": FeatureVector((1, 3)),
        "direct_prediction": prediction,
        "expansion_prediction": LearningPrediction.unavailable(),
        "frozen_child_values": (0.6, 0.9, 0.2),
        "grounded_child_values": (),
        "selected_frozen_index": 0,
        "selected_was_prediction_top1": False,
        "top_dominance": 0.2,
        "reservation_token": 11,
    }
    values.update(overrides)
    return SelectedDiscoveryFeedback(**values)  # type: ignore[arg-type]


def test_selected_feedback_binds_selected_slot_to_served_direct_value() -> None:
    _selected_feedback()

    with pytest.raises(ValueError, match="served direct prediction"):
        _selected_feedback(frozen_child_values=(0.7, 0.9, 0.2))


def test_exact_feedback_requires_the_full_authoritative_hybrid_snapshot() -> None:
    exact = _selected_feedback(
        exact_after_selected=True,
        existing_exact_trust=0.7,
        grounded_child_values=(0.9, 0.2),
    )
    assert exact.grounded_child_values == (0.9, 0.2)

    with pytest.raises(ValueError, match="every non-selected frozen value"):
        _selected_feedback(
            exact_after_selected=True,
            existing_exact_trust=0.7,
            grounded_child_values=(0.9,),
        )
    with pytest.raises(ValueError, match="every non-selected frozen value"):
        _selected_feedback(
            exact_after_selected=True,
            existing_exact_trust=0.7,
            grounded_child_values=(0.8, 0.2),
        )


def test_empty_and_fully_observed_summaries_are_exact() -> None:
    empty = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=0,
        authoritative_children=(),
    )
    observed = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=3,
        authoritative_children=((0.4, 0.7), (1.0, 0.8), (0.0, 0.9)),
    )

    assert empty.kind is DiscoverySummaryKind.EXACT
    assert empty.authoritative_child_values == ()
    assert empty.label_trust == 1.0
    assert observed.kind is DiscoverySummaryKind.EXACT
    assert observed.authoritative_child_values == (1.0, 0.4, 0.0)
    assert observed.label_trust == 0.7


def test_partial_and_unobserved_summaries_remain_distinct() -> None:
    partial = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=4,
        authoritative_children=((0.4, 0.6), (1.0, 0.8)),
    )
    unknown = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=4,
        authoritative_children=(),
    )

    assert partial.kind is DiscoverySummaryKind.GROUNDED_LOWER_BOUND
    assert partial.authoritative_child_values == (1.0, 0.4)
    assert partial.label_trust == 0.6
    assert unknown.kind is DiscoverySummaryKind.INCOMPLETE
    assert unknown.label_trust == 0.0


def test_summary_retains_only_the_bounded_highest_values() -> None:
    values = tuple(index / 100 for index in range(100))
    summary = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=100,
        authoritative_children=tuple((value, 0.5) for value in values),
    )

    assert summary.kind is DiscoverySummaryKind.EXACT
    assert len(summary.authoritative_child_values) == (
        MAX_DISCOVERY_AUTHORITATIVE_VALUES
    )
    assert summary.authoritative_child_values[0] == 0.99
    assert summary.authoritative_child_values[-1] == 0.36


@pytest.mark.parametrize(
    "values",
    (
        (float("nan"),),
        (float("inf"),),
        (-0.1,),
        (1.1,),
        (True,),
    ),
)
def test_summary_rejects_non_unit_authoritative_values(
    values: tuple[float, ...],
) -> None:
    with pytest.raises((TypeError, ValueError)):
        DiscoveryFeedbackSummary.from_authoritative_observations(
            eligible_child_count=1,
            authoritative_children=tuple((value, 1.0) for value in values),
        )


def test_summary_constructor_rejects_truncation_and_unsorted_values() -> None:
    with pytest.raises(ValueError, match="retain every"):
        DiscoveryFeedbackSummary(
            eligible_child_count=2,
            authoritative_child_count=2,
            authoritative_child_values=(1.0,),
            label_trust=1.0,
        )
    with pytest.raises(ValueError, match="descending"):
        DiscoveryFeedbackSummary(
            eligible_child_count=2,
            authoritative_child_count=2,
            authoritative_child_values=(0.2, 0.8),
            label_trust=1.0,
        )
