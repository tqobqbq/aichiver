from __future__ import annotations

from tests.helpers.learning_features import link_features

from site_package_sdk import FeatureVector, LearningPrediction

from aichiver.crawl.learning.discovery_feedback import (
    MAX_DISCOVERY_AUTHORITATIVE_VALUES,
    DiscoveryFeedbackSummary,
    DiscoverySummaryKind,
    SelectedDiscoveryFeedback,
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
        "features": FeatureVector(link_features(1, 3)),
        "direct_prediction": prediction,
        "expansion_prediction": LearningPrediction.unavailable(),
        "frozen_child_values": (0.6, 0.9, 0.2),
        "grounded_child_values": (),
        "selected_frozen_index": 0,
        "selected_was_prediction_top1": False,
        "top_dominance": 0.2,
    }
    values.update(overrides)
    return SelectedDiscoveryFeedback(**values)  # type: ignore[arg-type]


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
