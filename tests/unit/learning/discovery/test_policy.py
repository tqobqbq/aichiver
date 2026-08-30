from __future__ import annotations

from copy import deepcopy
import json
import math

import pytest

from aichiver.feedback_limits import (
    MAX_AGGREGATE_TOP_K,
    MAX_FAST_FEEDBACK_BURST,
    MAX_FAST_FEEDBACK_LANE_CAPACITY,
)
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
            "uniform_exploration_probability": 0.1,
            "capacity": 256,
            "max_burst": 8,
        },
        "sweep": {
            "urgency_max": 1_000_000,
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
    with pytest.raises(PolicyError, match="missing fields: value"):
        topic_learning_policy_from_json(missing)

    unknown = _payload()
    unknown["generation"] = 1
    with pytest.raises(PolicyError, match="unknown fields: generation"):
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
        (
            "fast_feedback",
            "capacity",
            MAX_FAST_FEEDBACK_LANE_CAPACITY + 1,
            "fast_feedback.capacity",
        ),
        (
            "fast_feedback",
            "max_burst",
            MAX_FAST_FEEDBACK_BURST + 1,
            "fast_feedback.max_burst",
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
    fast = dict(payload["fast_feedback"])  # type: ignore[arg-type]
    fast["capacity"] = MAX_FAST_FEEDBACK_LANE_CAPACITY
    fast["max_burst"] = MAX_FAST_FEEDBACK_BURST
    payload["fast_feedback"] = fast
    sweep = dict(payload["sweep"])  # type: ignore[arg-type]
    sweep["deadband"] = math.nextafter(1.0, 0.0)
    payload["sweep"] = sweep

    parsed = topic_learning_policy_from_json(payload)

    assert parsed.value.aggregate_top_k == MAX_AGGREGATE_TOP_K
    assert parsed.fast_feedback.capacity == MAX_FAST_FEEDBACK_LANE_CAPACITY
    assert parsed.fast_feedback.max_burst == MAX_FAST_FEEDBACK_BURST
    assert parsed.sweep.deadband < 1.0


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
    renamed = deepcopy(first)
    renamed["version"] = "renamed-only"
    assert (
        topic_learning_policy_from_json(renamed).urgency_policy_version
        == parsed.urgency_policy_version
    )

    changed = deepcopy(first)
    sweep = dict(changed["sweep"])
    sweep["uncertainty_weight"] = 0.75
    changed["sweep"] = sweep
    assert (
        topic_learning_policy_from_json(changed).urgency_policy_version
        != parsed.urgency_policy_version
    )


def test_policy_payload_is_strict_json_serializable() -> None:
    encoded = json.dumps(_payload(), allow_nan=False, sort_keys=True)
    assert topic_learning_policy_from_json(json.loads(encoded)).version == "test-v2"
