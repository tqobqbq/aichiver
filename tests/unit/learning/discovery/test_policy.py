from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
import json
import math
from pathlib import Path

import pytest

from aichiver.feedback_limits import MAX_AGGREGATE_TOP_K
from aichiver.learning.scheduling.urgency import URGENCY_MAX
from aichiver.learning.discovery.policy import (
    LearningMode,
    PolicyError,
    load_topic_learning_policy,
    topic_learning_policy_from_json,
)


def _payload() -> dict[str, object]:
    return {
        "version": "test-v2",
        "mode": "disabled",
        "value": {
            "aggregate_top_k": 8,
            "aggregate_power": 4.0,
            "aggregate_saturation": 1.6,
            "lower_bound_expansion_floor": 0.8,
            "weak_expansion_scale": 0.2,
            "weak_expansion_min_weight": 0.05,
        },
        "admission": {
            "threshold": 0.6,
            "floor": 0.2,
            "cold_exploration": 0.9,
            "mature_exploration": 0.02,
        },
        "fast_feedback": {
            "fast_feedback_probability": 0.5,
            "uniform_exploration_probability": 0.1,
        },
        "sweep": {
            "threshold_initial": 1_000_000,
            "threshold_min": 1,
            "target_fraction": 0.1,
            "adapt_rate": 0.25,
            "deadband": 0.05,
            "min_change_factor": 0.8,
            "max_change_factor": 1.25,
            "interest_floor": 0.05,
            "uncertainty_weight": 0.5,
            "base_interval_seconds": 86_400.0,
            "completion_exponent": 0.5,
            "urgency_scale": 1_000_000.0,
        },
    }


def test_default_policy_is_explicitly_disabled() -> None:
    policy = load_topic_learning_policy()

    assert policy.mode is LearningMode.DISABLED
    assert not policy.mode.predicts
    assert not policy.mode.updates
    assert not policy.mode.changes_admission
    assert not policy.mode.gates_sweep
    assert not policy.mode.uses_expansion_value


@pytest.mark.parametrize(
    ("mode", "flags"),
    [
        ("shadow", (True, False, False, False, False)),
        ("training", (True, True, False, False, False)),
        ("admission", (True, True, True, False, False)),
        ("active", (True, True, True, True, False)),
        ("expansion_active", (True, True, True, True, True)),
    ],
)
def test_rollout_modes_have_one_frozen_capability_matrix(
    mode: str,
    flags: tuple[bool, bool, bool, bool, bool],
) -> None:
    payload = _payload()
    payload["mode"] = mode
    parsed = topic_learning_policy_from_json(payload).mode

    assert (
        parsed.predicts,
        parsed.updates,
        parsed.changes_admission,
        parsed.gates_sweep,
        parsed.uses_expansion_value,
    ) == flags


def test_policy_rejects_missing_unknown_and_cross_field_values() -> None:
    missing = _payload()
    del missing["value"]
    with pytest.raises(PolicyError, match="value: Field required"):
        topic_learning_policy_from_json(missing)

    unknown = _payload()
    unknown["generation"] = 1
    with pytest.raises(PolicyError, match="generation: Unexpected keyword argument"):
        topic_learning_policy_from_json(unknown)

    inverted = _payload()
    admission = dict(inverted["admission"])
    admission["floor"] = admission["threshold"]
    inverted["admission"] = admission
    with pytest.raises(PolicyError, match="floor must be lower"):
        topic_learning_policy_from_json(inverted)


@pytest.mark.parametrize(
    ("section", "field", "value", "message"),
    [
        (
            "value",
            "aggregate_top_k",
            MAX_AGGREGATE_TOP_K + 1,
            "value.aggregate_top_k",
        ),
        ("sweep", "deadband", 1.0, "sweep.deadband"),
    ],
)
def test_policy_rejects_values_its_production_consumers_cannot_execute(
    section: str,
    field: str,
    value: object,
    message: str,
) -> None:
    payload = _payload()
    values = dict(payload[section])  # type: ignore[arg-type]
    values[field] = value
    payload[section] = values

    with pytest.raises(PolicyError, match=message):
        topic_learning_policy_from_json(payload)


def test_policy_accepts_the_exact_production_consumer_boundaries() -> None:
    payload = _payload()
    value = dict(payload["value"])  # type: ignore[arg-type]
    value["aggregate_top_k"] = MAX_AGGREGATE_TOP_K
    payload["value"] = value
    sweep = dict(payload["sweep"])  # type: ignore[arg-type]
    sweep["deadband"] = math.nextafter(1.0, 0.0)
    payload["sweep"] = sweep

    parsed = topic_learning_policy_from_json(payload)

    assert parsed.value.aggregate_top_k == MAX_AGGREGATE_TOP_K
    assert parsed.sweep.deadband < 1.0


@pytest.mark.parametrize("probability", [0, 0.5, math.nextafter(1.0, 0.0)])
def test_fast_feedback_probability_accepts_zero_and_values_below_one(
    probability: float,
) -> None:
    payload = _payload()
    payload["fast_feedback"]["fast_feedback_probability"] = probability

    policy = topic_learning_policy_from_json(payload)

    assert policy.fast_feedback.fast_feedback_probability == probability


@pytest.mark.parametrize(
    "probability",
    [-0.01, 1, 1.01, math.inf, -math.inf, math.nan, True, False, "0.5", None],
)
def test_fast_feedback_probability_rejects_invalid_numbers(
    probability: object,
) -> None:
    payload = _payload()
    payload["fast_feedback"]["fast_feedback_probability"] = probability

    with pytest.raises(PolicyError, match="fast_feedback.fast_feedback_probability"):
        topic_learning_policy_from_json(payload)


@pytest.mark.parametrize("probability", [0.0, 1.0])
def test_uniform_exploration_probability_keeps_both_inclusive_boundaries(
    probability: float,
) -> None:
    payload = _payload()
    payload["fast_feedback"]["uniform_exploration_probability"] = probability

    policy = topic_learning_policy_from_json(payload)

    assert policy.fast_feedback.uniform_exploration_probability == probability


def test_fast_feedback_probability_is_required() -> None:
    payload = _payload()
    del payload["fast_feedback"]["fast_feedback_probability"]

    with pytest.raises(PolicyError, match="fast_feedback.fast_feedback_probability: Field required"):
        topic_learning_policy_from_json(payload)


@pytest.mark.parametrize("field", ["capacity", "max_burst"])
def test_policy_rejects_removed_fast_feedback_lane_fields(field: str) -> None:
    payload = _payload()
    payload["fast_feedback"][field] = 8

    with pytest.raises(PolicyError, match=f"fast_feedback.{field}: Unexpected keyword argument"):
        topic_learning_policy_from_json(payload)


def test_policy_json_rejects_duplicate_keys_and_non_finite_values(tmp_path) -> None:
    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text('{"version":"a","version":"b"}', encoding="utf-8")
    with pytest.raises(PolicyError, match="duplicate JSON object key"):
        load_topic_learning_policy(duplicate)

    non_finite = tmp_path / "nan.json"
    non_finite.write_text('{"version":NaN}', encoding="utf-8")
    with pytest.raises(PolicyError, match="non-finite JSON value"):
        load_topic_learning_policy(non_finite)


def test_sweep_digest_depends_on_scheduler_values_not_marketing_version() -> None:
    first = _payload()
    parsed = topic_learning_policy_from_json(first)
    assert json.loads(parsed.urgency_policy_state)["urgency_max"] == URGENCY_MAX
    renamed = deepcopy(first)
    renamed["version"] = "renamed-only"
    assert (
        topic_learning_policy_from_json(renamed).urgency_policy_state
        == parsed.urgency_policy_state
    )

    changed = deepcopy(first)
    sweep = dict(changed["sweep"])
    sweep["uncertainty_weight"] = 0.75
    changed["sweep"] = sweep
    assert (
        topic_learning_policy_from_json(changed).urgency_policy_state
        != parsed.urgency_policy_state
    )


def test_policy_payload_is_strict_json_serializable() -> None:
    encoded = json.dumps(_payload(), allow_nan=False, sort_keys=True)
    assert topic_learning_policy_from_json(json.loads(encoded)).version == "test-v2"


def test_default_learning_policy_loader_preserves_every_configured_value() -> None:
    root = Path(__file__).resolve().parents[4]
    payload = json.loads(
        (root / "config/topic-learning-policy.json").read_text(encoding="utf-8")
    )

    learning = load_topic_learning_policy()

    assert (learning.version, learning.mode.value) == (payload["version"], payload["mode"])
    for section in ("value", "admission", "fast_feedback", "sweep"):
        assert asdict(getattr(learning, section)) == payload[section]
