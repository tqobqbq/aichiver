from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
import random

import pytest

from aichiver.crawl.frontier.state import SWEEP_START_CURSOR
from aichiver.integer_limits import SIGNED_INT32_MIN
from benchmarks.g2.learning_frontier.experiment import (
    EXPERIMENT_CONFIG_PROFILE,
    EXPERIMENT_PROFILE,
    SEALED_GOLD_ROW_PROFILE,
    SEALED_INPUT_ROW_PROFILE,
    SEALED_OUTPUT_ROW_PROFILE,
    ExperimentConfig,
    canonical_experiment_config_snapshot,
    canonical_experiment_input_snapshot,
    experiment_config_from_json,
    experiment_config_to_json,
    experiment_result_from_json,
    join_sealed_learning_frontier_records,
    prepare_throughput_workload,
    run_learning_frontier_experiment,
    run_sealed_learning_frontier_replay,
    validate_experiment_records,
)
from benchmarks.g2.learning_frontier.experiment_records import (
    _partition_sealed_records as partition_sealed_records,
)
from benchmarks.g2.learning_frontier.experiment_replay import (
    _stable_seed,
    _stable_uniform,
)
from benchmarks.g2.learning_frontier.throughput import (
    THROUGHPUT_ENVIRONMENT_PROFILE,
    THROUGHPUT_EVIDENCE_PROFILE,
    ThroughputEvidence,
    ThroughputRunSpec,
    run_learning_frontier_throughput,
)
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.discovery.policy import topic_learning_policy_from_json


@pytest.mark.parametrize(
    ("fast_feedback_probability", "expected_fast_override"),
    ((0.0, False), (0.99, True)),
)
def test_producer_trains_then_replays_every_wp01_family_from_raw_evidence(
    fast_feedback_probability: float,
    expected_fast_override: bool,
) -> None:
    train, validation = _complete_inputs()

    result = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=_config(fast_feedback_probability=fast_feedback_probability),
    )

    assert result.status == "complete", result.reasons
    assert result.reasons == ()
    assert result.bindings is not None
    assert result.bindings.config_snapshot == canonical_experiment_config_snapshot(
        _config(fast_feedback_probability=fast_feedback_probability)
    )
    assert result.bindings.train_input_snapshot == train
    assert result.validation_records_snapshot == validation
    assert dict(result.bindings.model_update_counts)["one_hop_weak"] == (
        dict(result.bindings.model_update_counts)["one_hop_shadow"] + 1
    )
    snapshots = result.bindings.model_snapshot
    assert snapshots["page_direct"]["class_count"] == snapshots["html_link_direct"]["class_count"] == 3
    assert snapshots["one_hop_weak"]["calibration"]["soft_updates"] == 1
    assert snapshots["one_hop_weak"]["calibration"]["reward"]["count"] == (
        snapshots["one_hop_shadow"]["calibration"]["reward"]["count"]
    )

    by_kind: dict[str, list[dict[str, object]]] = {}
    for row in result.metric_records:
        by_kind.setdefault(str(row["kind"]), []).append(row)
    assert set(by_kind) == {
        "page",
        "html_link_direct",
        "one_hop",
        "admission",
        "urgency",
    }
    assert {row["sample_type"] for row in by_kind["one_hop"]} == {
        "exact",
        "lower_bound",
        "weak_correction",
        "weak_evaluation",
    }
    assert all(
        0.0 <= float(row[field]) <= 1.0
        for row in by_kind["one_hop"]
        for field in (
            ["prediction"]
            if row["sample_type"] != "weak_evaluation"
            else ["shadow_prediction", "weak_prediction"]
        )
    )
    assert next(
        row for row in by_kind["one_hop"] if row["sample_type"] == "lower_bound"
    )["lower_bound"] > 0.75
    correction = next(
        row
        for row in by_kind["one_hop"]
        if row["sample_type"] == "weak_correction"
    )
    assert correction["selected_was_prediction_top1"] is True
    assert correction["weak_eligible"] is True
    assert float(correction["sample_weight"]) > 0.0
    assert correction["gold_source"] == "top1_correction_not_benchmark_gold"

    admission = result.diagnostics["validation"]["admission"]
    assert set(admission["baselines"]) == {
        "all_admit",
        "keyword_rule",
        "direct_model",
        "direct_plus_expansion_shadow",
        "optimistic_bonus",
        "normal_plus_fast_override",
    }
    assert admission["high_value_count"] == 1
    assert any(row["fast_override"] for row in by_kind["admission"]) is (
        expected_fast_override
    )
    assert all(row["disabled_baseline_admitted"] for row in by_kind["admission"])
    assert sum(float(row["cost_units"]) for row in by_kind["admission"]) == 2.0
    assert all(
        row["final_admitted"] == (row["normal_admitted"] or row["fast_override"])
        for row in by_kind["admission"]
    )
    page = by_kind["page"][0]
    assert page["noisy"] is False
    assert page["strong_gold"] is True
    assert page["human_label"] == "strong"
    assert page["llm_label"] is None
    assert all(row["fetched"] is True for row in by_kind["html_link_direct"])

    urgency = result.diagnostics["validation"]["urgency"]
    assert urgency["failure_fact_count"] > 0
    assert urgency["failure_invariance"] is True
    assert urgency["failure_invariance_pair_count"] > 0
    assert urgency["age_recovery_pair_count"] > 0
    assert urgency["age_recovery_violation_count"] == 0
    assert urgency["restart_round_count"] > 0
    assert urgency["restart_reuse_violation_count"] == 0
    assert urgency["threshold_direction_violation_count"] == 0
    assert urgency["unreachable_round_count"] == 0
    never = [
        row
        for row in by_kind["urgency"]
        if row["sample_type"] == "never_attempted_candidate"
    ]
    rounds = [
        row
        for row in by_kind["urgency"]
        if row["sample_type"] == "threshold_round"
    ]
    assert never and not any(row["starved"] for row in never)
    assert rounds and all(row["threshold_reachable"] for row in rounds)
    rollover = next(
        row
        for row in by_kind["urgency"]
        if row["sample_type"] == "candidate"
        and row["candidate_id"] == "aged"
        and row["round_id"] == "round-2"
    )
    assert rollover["baseline_selected"] is True
    assert rollover["rollover_consistent"] is True

    throughput = result.diagnostics["validation"]["throughput"]
    assert throughput == {
        "workload_count": 1,
        "candidate_operation_count": 2,
        "measurement_artifact_required": True,
    }
    assert result.diagnostics["strict_train_then_validation"] is True
    assert result.diagnostics["validation_model_unchanged"] is True
    payload = result.as_dict()
    assert payload["profile"] == EXPERIMENT_PROFILE
    assert payload["validation_records_snapshot"] == list(validation)


def test_prediction_and_replay_outcome_fields_cannot_be_injected() -> None:
    train, validation = _complete_inputs()
    poisoned = list(deepcopy(validation))
    poisoned[0]["prediction"] = 1.0

    result = run_learning_frontier_experiment(
        train_records=train,
        validation_records=tuple(poisoned),
        config=_config(),
    )

    assert result.status == "unavailable"
    assert result.bindings is None
    assert result.metric_records == ()
    assert result.reasons[0][0] == "experiment_input_invalid"
    assert "unknown=prediction" in result.reasons[0][1]


def test_authoritative_targets_resolve_latest_and_keep_pairing() -> None:
    train, validation = _complete_inputs()
    changed = list(deepcopy(validation))
    page = next(row for row in changed if row["kind"] == "page")
    page["label_observations"] = [
        *_labels(
            "strong",
            record_id=SIGNED_INT32_MIN,
            created_at="2026-02-01T00:00:02Z",
            source_kind="llm",
            sample_weight=0.7,
            provider="provider-a",
            model="model-a",
            prompt_version="prompt-v1",
        ),
        *_labels(
            "irrelevant",
            record_id=-1,
            created_at="2026-01-01T00:00:00Z",
        ),
        *_labels(
            "weak",
            record_id=0,
            created_at="2026-02-01T00:00:01Z",
        ),
    ]

    result = run_learning_frontier_experiment(
        train_records=train,
        validation_records=tuple(changed),
        config=_config(),
    )

    assert result.status == "complete", result.reasons
    metric = next(row for row in result.metric_records if row["kind"] == "page")
    assert metric["gold_label"] == "strong"
    assert metric["strong_gold"] is True
    assert metric["human_label"] == "weak"
    assert metric["llm_label"] == "strong"


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (
            lambda row: row["label_observations"][0].update(
                source_kind="llm",
            ),
            "LLM labels require provider/model/prompt_version",
        ),
        (
            lambda row: row["label_observations"][0].update(label="abstain"),
            "label must be strong, weak, or irrelevant",
        ),
        (
            lambda row: row.update(gold_label="strong"),
            "unknown=gold_label",
        ),
    ],
)
def test_unprovenanced_or_scalar_label_claims_fail_closed(
    mutation: object,
    message: str,
) -> None:
    train, validation = _complete_inputs()
    changed = list(deepcopy(validation))
    page = next(row for row in changed if row["kind"] == "page")
    assert callable(mutation)
    mutation(page)

    result = run_learning_frontier_experiment(
        train_records=train,
        validation_records=tuple(changed),
        config=_config(),
    )

    assert result.status == "unavailable"
    assert message in result.reasons[0][1]


def test_page_noisy_fact_and_page_length_vocabulary_are_strict() -> None:
    train, validation = _complete_inputs()
    missing_noisy = list(deepcopy(validation))
    next(row for row in missing_noisy if row["kind"] == "page").pop("noisy")
    invalid_length = list(deepcopy(validation))
    invalid_length[0]["group"]["page_length"] = "tiny"

    missing = run_learning_frontier_experiment(
        train_records=train,
        validation_records=tuple(missing_noisy),
        config=_config(),
    )
    invalid = run_learning_frontier_experiment(
        train_records=train,
        validation_records=tuple(invalid_length),
        config=_config(),
    )

    assert missing.status == "unavailable"
    assert "missing=noisy" in missing.reasons[0][1]
    assert invalid.status == "unavailable"
    assert "short, medium, or long" in invalid.reasons[0][1]


def test_one_hop_child_identity_is_a_canonical_target_url() -> None:
    train, validation = _complete_inputs()
    changed = list(deepcopy(validation))
    one_hop = next(row for row in changed if row["kind"] == "one_hop")
    one_hop["children"][0]["child_id"] = "https://EXAMPLE.test/raw#fragment"

    result = run_learning_frontier_experiment(
        train_records=train,
        validation_records=tuple(changed),
        config=_config(),
    )

    assert result.status == "unavailable"
    assert "child_id must be a canonical target URL" in result.reasons[0][1]


def test_listed_known_children_are_not_exact_without_complete_census() -> None:
    train, validation = _complete_inputs()
    changed = list(deepcopy(validation))
    exact = next(
        row for row in changed if row["record_id"] == "validation-exact"
    )
    exact["observation_complete"] = False
    exact["eligible_child_count"] = 3

    result = run_learning_frontier_experiment(
        train_records=train,
        validation_records=tuple(changed),
        config=_config(),
    )

    assert result.status == "unavailable"
    assert result.reasons == (
        (
            "validation_evidence_missing",
            "validation produced no exact one-hop validation observations",
        ),
    )


def test_missing_real_family_evidence_fails_closed_without_partial_output() -> None:
    train, validation = _complete_inputs()
    validation = tuple(row for row in validation if row["kind"] != "feature_throughput")

    result = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=_config(),
    )

    assert result.status == "unavailable"
    assert result.reasons[0][0] == "validation_evidence_missing"
    assert result.metric_records == ()
    assert result.validation_records_snapshot == ()


def test_train_validation_time_and_leakage_identity_are_enforced() -> None:
    train, validation = _complete_inputs()
    leaked = list(deepcopy(validation))
    leaked[0]["group"]["apex"] = train[0]["group"]["apex"]

    leakage = run_learning_frontier_experiment(
        train_records=train,
        validation_records=tuple(leaked),
        config=_config(),
    )
    reversed_window = list(deepcopy(validation))
    for row in reversed_window:
        row["observed_at"] = "2025-12-01T00:00:00Z"
    overlap = run_learning_frontier_experiment(
        train_records=train,
        validation_records=tuple(reversed_window),
        config=_config(),
    )

    assert leakage.status == "unavailable"
    assert leakage.reasons[0][0] == "train_validation_group_leakage"
    assert overlap.status == "unavailable"
    assert overlap.reasons[0][0] == "train_validation_window_overlap"


def test_snapshots_bind_config_inputs_features_and_actual_trained_model() -> None:
    train, validation = _complete_inputs()
    first = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=_config(seed="seed-a"),
    )
    second = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=_config(seed="seed-b"),
    )
    changed_train = list(deepcopy(train))
    direct = next(row for row in changed_train if row["kind"] == "html_link_direct")
    direct["label_observations"][0]["label"] = "weak"
    third = run_learning_frontier_experiment(
        train_records=tuple(changed_train),
        validation_records=validation,
        config=_config(seed="seed-a"),
    )

    assert first.status == second.status == third.status == "complete"
    assert first.bindings is not None
    assert second.bindings is not None
    assert third.bindings is not None
    assert first.bindings.feature_schema_snapshot == second.bindings.feature_schema_snapshot
    assert first.bindings.config_snapshot != second.bindings.config_snapshot
    # The seed affects replay choices, not the deterministic training algorithm.
    assert first.bindings.model_snapshot == second.bindings.model_snapshot
    assert first.bindings.train_input_snapshot != third.bindings.train_input_snapshot
    assert first.bindings.model_snapshot != third.bindings.model_snapshot
    assert first.as_dict() != second.as_dict() != third.as_dict()


def test_result_json_and_public_input_snapshot_verify_the_pipeline_seam() -> None:
    train, validation = _complete_inputs()
    produced = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=_config(),
    )
    encoded = json.dumps(produced.as_dict(), allow_nan=False, sort_keys=True)

    loaded = experiment_result_from_json(encoded)

    assert loaded == produced
    assert loaded.verify_inputs(
        train_records=train,
        validation_records=validation,
    )
    assert loaded.bindings is not None
    assert loaded.bindings.train_input_snapshot == canonical_experiment_input_snapshot(train)
    changed = list(deepcopy(validation))
    changed[0]["label_observations"][0]["label"] = "irrelevant"
    assert not loaded.verify_inputs(
        train_records=train,
        validation_records=tuple(changed),
    )

    tampered = produced.as_dict()
    tampered["metric_records"][0]["prediction"] = 1.0
    with pytest.raises(ValueError, match="replayed evidence"):
        experiment_result_from_json(json.dumps(tampered))
    with pytest.raises(ValueError, match="duplicate JSON key"):
        experiment_result_from_json('{"profile":"x","profile":"y"}')


def test_config_json_is_strict_complete_and_keeps_original_values() -> None:
    config = _config()
    encoded = experiment_config_to_json(config)

    loaded = experiment_config_from_json(encoded)

    assert loaded == config
    assert json.loads(encoded)["profile"] == EXPERIMENT_CONFIG_PROFILE
    assert "throughput_repetitions" not in json.loads(encoded)
    assert canonical_experiment_config_snapshot(config) == json.loads(encoded)
    assert canonical_experiment_config_snapshot(loaded) == (
        canonical_experiment_config_snapshot(config)
    )
    unknown = json.loads(encoded)
    unknown["legacy_alias"] = True
    with pytest.raises(ValueError, match="unknown=legacy_alias"):
        experiment_config_from_json(json.dumps(unknown))
    with pytest.raises(ValueError, match="non-finite JSON constant"):
        experiment_config_from_json(encoded.replace('"alpha":0.05', '"alpha":NaN'))


def test_public_record_validator_enforces_split_names() -> None:
    train, validation = _complete_inputs()
    assert validate_experiment_records(train, split="train") == (
        canonical_experiment_input_snapshot(train)
    )
    assert validate_experiment_records(validation, split="frozen_test") == (
        canonical_experiment_input_snapshot(validation)
    )
    with pytest.raises(ValueError, match="split must be"):
        validate_experiment_records(validation, split="test")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "mutate",
    (
        lambda payload: payload["diagnostics"].update(strict_train_then_validation=1),
        lambda payload: payload["bindings"]["model_snapshot"]["page_direct"].update(
            sample_count=True
        ),
        lambda payload: payload["bindings"]["feature_schema_snapshot"].update(version=True),
        lambda payload: payload["bindings"]["validation_input_snapshot"][0].update(
            label_observations=[]
        ),
    ),
)
def test_result_decoder_replays_instead_of_trusting_snapshot_or_output_claims(
    mutate: object,
) -> None:
    train, validation = _complete_inputs()
    result = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=_config(),
    )
    assert result.status == "complete", result.reasons
    payload = result.as_dict()
    assert callable(mutate)
    mutate(payload)

    with pytest.raises(ValueError, match="replayed evidence"):
        experiment_result_from_json(json.dumps(payload))


def test_validation_gold_stays_in_evaluator_result_and_snapshots_are_detached() -> None:
    train, validation = _complete_inputs()
    result = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=_config(),
    )
    assert result.bindings is not None
    sealed_input, _gold = partition_sealed_records(validation)
    assert result.bindings.validation_input_snapshot == tuple(_jsonl(sealed_input))
    assert not _contains_key(
        list(result.bindings.validation_input_snapshot),
        {"gold", "label_observations", "scheduler_observation", "cost_units"},
    )
    assert _contains_key(list(result.validation_records_snapshot), {"label_observations"})

    payload = result.bindings.as_dict()
    payload["train_input_snapshot"][0]["label_observations"][0]["label"] = "irrelevant"
    assert result.bindings.train_input_snapshot == train
    train[0]["label_observations"][0]["label"] = "irrelevant"
    assert result.bindings.train_input_snapshot != train
    assert not result.verify_inputs(train_records=train, validation_records=validation)


@pytest.mark.parametrize(
    "changed",
    ("calibration", "member_parameter_type", "integer_type", "signed_zero", "nonfinite", "weights"),
)
def test_validation_replay_must_leave_all_frozen_model_state_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    changed: str,
) -> None:
    from benchmarks.g2.learning_frontier import experiment as module

    train, validation = _complete_inputs()
    original = module._replay

    def mutating_replay(models, records, *, config):
        output = original(models, records, config=config)
        if changed == "calibration":
            models.page.calibration.direction.absolute_error_sum += 1.0
        elif changed == "integer_type":
            models.page.ensemble.members[0].coordinates[0].beta = 1
        elif changed == "signed_zero":
            models.page.ensemble.members[0].coordinates[0].l1 = -0.0
        elif changed == "nonfinite":
            models.page.ensemble.members[0].coordinates[0].beta = float("nan")
        elif changed == "weights":
            weights = models.page.ensemble.members[0].coordinates[0].z
            weights[next(iter(weights))] += 1.0
        else:
            models.page.ensemble.members[0].coordinates[0].beta = True
        return output

    monkeypatch.setattr(module, "_replay", mutating_replay)
    with pytest.raises(RuntimeError, match="mutated a frozen training model"):
        run_learning_frontier_experiment(
            train_records=train,
            validation_records=validation,
            config=_config(),
        )


def test_trial_seed_framing_is_reversible_and_preserves_field_boundaries() -> None:
    values = ("seed\0雪", "admission", "record\0id")
    seed = _stable_seed(*values)
    encoded = seed.to_bytes((seed.bit_length() + 7) // 8, "big")
    assert encoded[:1] == b"\x01"
    decoded: list[str] = []
    offset = 1
    while offset < len(encoded):
        size = int.from_bytes(encoded[offset : offset + 8], "big")
        offset += 8
        decoded.append(encoded[offset : offset + size].decode("utf-8"))
        offset += size
    assert tuple(decoded) == values
    assert _stable_seed("a\0b", "c") != _stable_seed("a", "b\0c")
    assert _stable_uniform(*values) == random.Random(seed).random()
    assert _stable_uniform(*values) == _stable_uniform(*values)
    assert 0.0 <= _stable_uniform(*values) < 1.0


def test_sealed_partition_is_canonical_one_to_one_and_removes_all_gold() -> None:
    _train, validation = _complete_inputs()
    changed = list(deepcopy(validation))
    next(row for row in changed if row["kind"] == "page")[
        "label_observations"
    ][0]["label"] = "irrelevant"
    next(row for row in changed if row["kind"] == "html_link_direct")[
        "label_observations"
    ][0]["label"] = "weak"
    exact = next(
        row
        for row in changed
        if row["kind"] == "one_hop" and row["record_id"] == "validation-exact"
    )
    exact["children"][0]["label_observations"][0]["label"] = "weak"
    next(row for row in changed if row["kind"] == "admission")[
        "label_observations"
    ][0]["label"] = "irrelevant"

    sealed_input, gold = partition_sealed_records(validation)
    changed_input, changed_gold = partition_sealed_records(tuple(changed))
    input_rows = _jsonl(sealed_input)
    gold_rows = _jsonl(gold)

    assert sealed_input == changed_input
    assert gold != changed_gold
    assert [row["record_id"] for row in input_rows] == sorted(
        row["record_id"] for row in input_rows
    )
    assert [row["record_id"] for row in input_rows] == [
        row["record_id"] for row in gold_rows
    ]
    assert {row["profile"] for row in input_rows} == {SEALED_INPUT_ROW_PROFILE}
    assert {row["profile"] for row in gold_rows} == {SEALED_GOLD_ROW_PROFILE}
    direct_input = next(
        row for row in input_rows if row["kind"] == "html_link_direct"
    )
    direct_gold = next(
        row for row in gold_rows if row["kind"] == "html_link_direct"
    )
    assert set(direct_input) >= {"ranking_id", "rank_k"}
    assert set(direct_gold["gold"]) == {"fetched", "label_observations"}
    assert not _contains_key(
        input_rows,
        {
            "gold",
            "label_observations",
            "sample_weight",
            "selected_child_id",
            "eligible_child_count",
            "observation_complete",
            "prediction",
        },
    )
    assert _contains_key(
        gold_rows,
        {
            "label_observations",
            "selected_child_id",
            "eligible_child_count",
            "observation_complete",
        },
    )

    ranking_changed = list(deepcopy(validation))
    for row in ranking_changed:
        if row["kind"] == "html_link_direct":
            row["ranking_id"] = "another-ranking"
            row["rank_k"] = 1
    ranking_input, ranking_gold = partition_sealed_records(tuple(ranking_changed))
    assert ranking_input != sealed_input
    assert ranking_gold == gold


def test_sealed_replay_retrains_verified_model_and_never_consumes_gold() -> None:
    train, validation = _complete_inputs()
    experiment = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=_config(),
    )
    assert experiment.bindings is not None
    sealed_input, _gold = partition_sealed_records(validation)

    output = run_sealed_learning_frontier_replay(
        train_records=train,
        sealed_input=sealed_input,
        config=_config(),
        expected_bindings=experiment.bindings,
    )
    rows = _jsonl(output)

    assert {row["profile"] for row in rows} == {SEALED_OUTPUT_ROW_PROFILE}
    assert {row["kind"] for row in rows} == {
        "page",
        "html_link_direct",
        "one_hop",
        "admission",
        "urgency",
        "feature_throughput",
    }
    assert [row["output_id"] for row in rows] == sorted(
        row["output_id"] for row in rows
    )
    assert not _contains_key(
        rows,
        {
            "gold",
            "label_observations",
            "sample_weight",
        },
    )
    one_hop = next(row for row in rows if row["kind"] == "one_hop")
    assert set(one_hop) >= {
        "prediction",
        "shadow_prediction",
        "weak_prediction",
    }
    page = next(row for row in rows if row["kind"] == "page")
    assert set(page) == {
        "profile",
        "output_id",
        "source_record_id",
        "kind",
        "prediction",
    }

    with pytest.raises(ValueError, match="config_snapshot"):
        run_sealed_learning_frontier_replay(
            train_records=train,
            sealed_input=sealed_input,
            config=_config(seed="wrong-seed"),
            expected_bindings=experiment.bindings,
        )
    noncanonical = sealed_input.replace(b'"kind":"page"', b'"kind": "page"', 1)
    with pytest.raises(ValueError, match="canonical JSONL"):
        run_sealed_learning_frontier_replay(
            train_records=train,
            sealed_input=noncanonical,
            config=_config(),
            expected_bindings=experiment.bindings,
        )


def test_sealed_gold_joins_only_after_one_to_one_durable_output() -> None:
    train, validation = _complete_inputs()
    config = _config()
    experiment = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=config,
    )
    assert experiment.bindings is not None
    sealed_input, gold = partition_sealed_records(validation)
    durable_output = run_sealed_learning_frontier_replay(
        train_records=train,
        sealed_input=sealed_input,
        config=config,
        expected_bindings=experiment.bindings,
    )

    metrics = join_sealed_learning_frontier_records(
        sealed_input=sealed_input,
        sealed_gold=gold,
        durable_output=durable_output,
        config=config,
    )

    assert {row["kind"] for row in metrics} == {
        "page",
        "html_link_direct",
        "one_hop",
        "admission",
        "urgency",
    }
    assert {row["sample_type"] for row in metrics if row["kind"] == "one_hop"} == {
        "exact",
        "lower_bound",
        "weak_correction",
        "weak_evaluation",
    }
    assert any(row.get("high_value") is True for row in metrics)
    assert all("profile" not in row for row in metrics)
    assert next(row for row in metrics if row["kind"] == "page")["noisy"] is False
    direct_input = next(
        row for row in _jsonl(sealed_input) if row["kind"] == "html_link_direct"
    )
    direct_metric = next(
        row
        for row in metrics
        if row["kind"] == "html_link_direct"
        and row["record_id"] == direct_input["record_id"]
    )
    assert direct_metric["ranking_id"] == direct_input["ranking_id"]
    assert direct_metric["rank_k"] == direct_input["rank_k"]

    missing = _jsonl(durable_output)
    missing.pop()
    with pytest.raises(ValueError, match="strict one-to-one join"):
        join_sealed_learning_frontier_records(
            sealed_input=sealed_input,
            sealed_gold=gold,
            durable_output=_encode_jsonl(missing),
            config=config,
        )
    extra = _jsonl(durable_output)
    duplicate = deepcopy(extra[0])
    duplicate["output_id"] += "-extra"
    extra.append(duplicate)
    extra.sort(key=lambda row: row["output_id"])
    with pytest.raises(ValueError, match="duplicate or unknown"):
        join_sealed_learning_frontier_records(
            sealed_input=sealed_input,
            sealed_gold=gold,
            durable_output=_encode_jsonl(extra),
            config=config,
        )

    poisoned = _jsonl(durable_output)
    page = next(row for row in poisoned if row["kind"] == "page")
    page["noisy"] = True
    with pytest.raises(ValueError, match="sealed output row"):
        join_sealed_learning_frontier_records(
            sealed_input=sealed_input,
            sealed_gold=gold,
            durable_output=_encode_jsonl(poisoned),
            config=config,
        )

    poisoned_gold = _jsonl(gold)
    direct_gold = next(
        row for row in poisoned_gold if row["kind"] == "html_link_direct"
    )
    direct_gold["gold"]["ranking_id"] = "attacker-controlled"
    with pytest.raises(ValueError, match="direct gold"):
        join_sealed_learning_frontier_records(
            sealed_input=sealed_input,
            sealed_gold=_encode_jsonl(poisoned_gold),
            durable_output=durable_output,
            config=config,
        )


def test_runtime_throughput_is_measured_in_process_and_bound_as_raw_samples(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    train, validation = _complete_inputs()
    config = _config()
    experiment = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=config,
    )
    assert experiment.bindings is not None
    sealed_input, _gold = partition_sealed_records(validation)
    clock = iter((100, 1_100, 2_000, 4_000))
    monkeypatch.setattr(
        "benchmarks.g2.learning_frontier.throughput.time.perf_counter_ns",
        lambda: next(clock),
    )

    evidence = run_learning_frontier_throughput(
        train_records=train,
        sealed_input=sealed_input,
        config=config,
        expected_bindings=experiment.bindings,
        run_spec=ThroughputRunSpec(
            sample_count=2,
            repetitions=2,
            warmup_repetitions=1,
        ),
    )

    assert evidence.elapsed_ns_samples == (1_000, 2_000)
    assert evidence.candidate_count == 2
    assert evidence.operation_count_per_sample == 4
    assert evidence.candidates_per_second == pytest.approx(8e9 / 3_000)
    payload = evidence.as_dict()
    assert payload["profile"] == THROUGHPUT_EVIDENCE_PROFILE
    assert payload["environment"]["profile"] == THROUGHPUT_ENVIRONMENT_PROFILE
    assert "candidates_per_second" not in payload
    assert payload["sealed_input_snapshot"] == _jsonl(sealed_input)
    assert payload["workload_snapshot"]["records"] == [
        row for row in _jsonl(sealed_input) if row["kind"] == "feature_throughput"
    ]
    assert payload["bindings"] == experiment.bindings.as_dict()
    assert evidence.bindings is not experiment.bindings
    experiment.bindings.model_snapshot.clear()
    assert evidence.bindings.model_snapshot == payload["bindings"]["model_snapshot"]
    with pytest.raises(TypeError):
        ThroughputEvidence(elapsed_ns_samples=(1,))  # type: ignore[call-arg]


def test_runtime_throughput_rejects_nonadvancing_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    train, validation = _complete_inputs()
    config = _config()
    experiment = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=config,
    )
    assert experiment.bindings is not None
    sealed_input, _gold = partition_sealed_records(validation)
    monkeypatch.setattr(
        "benchmarks.g2.learning_frontier.throughput.time.perf_counter_ns",
        lambda: 1,
    )

    with pytest.raises(RuntimeError, match="timer did not advance"):
        run_learning_frontier_throughput(
            train_records=train,
            sealed_input=sealed_input,
            config=config,
            expected_bindings=experiment.bindings,
            run_spec=ThroughputRunSpec(
                sample_count=1,
                repetitions=1,
                warmup_repetitions=0,
            ),
        )


@pytest.mark.parametrize("changed", ("calibration", "member_parameter_type"))
def test_throughput_rebuild_rejects_wrong_model_and_detects_later_mutation(changed: str) -> None:
    train, validation = _complete_inputs()
    config = _config()
    experiment = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=config,
    )
    assert experiment.bindings is not None
    sealed_input, _gold = partition_sealed_records(validation)
    wrong_model = deepcopy(experiment.bindings.model_snapshot)
    wrong_model["page_direct"]["sample_count"] += 1
    with pytest.raises(ValueError, match="model does not match"):
        prepare_throughput_workload(
            train_records=train,
            sealed_input=sealed_input,
            config=config,
            expected_bindings=replace(experiment.bindings, model_snapshot=wrong_model),
        )

    workload = prepare_throughput_workload(
        train_records=train,
        sealed_input=sealed_input,
        config=config,
        expected_bindings=experiment.bindings,
    )
    workload.execute_once()
    workload.assert_frozen()
    if changed == "calibration":
        workload._models.page.calibration.direction.absolute_error_sum += 1.0
    else:
        workload._models.page.ensemble.members[0].coordinates[0].beta = True
    with pytest.raises(RuntimeError, match="mutated the frozen model"):
        workload.assert_frozen()


def test_throughput_freeze_checks_feature_schema_of_every_model_member() -> None:
    train, validation = _complete_inputs()
    config = _config()
    experiment = run_learning_frontier_experiment(
        train_records=train,
        validation_records=validation,
        config=config,
    )
    assert experiment.bindings is not None
    sealed_input, _gold = partition_sealed_records(validation)
    workload = prepare_throughput_workload(
        train_records=train,
        sealed_input=sealed_input,
        config=config,
        expected_bindings=experiment.bindings,
    )
    member = workload._models.direct.ensemble.members[1].coordinates[2]
    member.feature_schema = replace(member.feature_schema, contract="another-extractor")

    with pytest.raises(RuntimeError, match="inconsistent feature schemas"):
        workload.assert_frozen()


def test_sealed_replay_rejects_type_changes_to_frozen_model_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from benchmarks.g2.learning_frontier import experiment_sealed as module

    train, validation = _complete_inputs()
    config = _config()
    experiment = run_learning_frontier_experiment(
        train_records=train, validation_records=validation, config=config,
    )
    assert experiment.bindings is not None
    sealed_input, _gold = partition_sealed_records(validation)
    original = module._replay_sealed_inputs

    def mutating_replay(models, records, *, config):
        output = original(models, records, config=config)
        models.page.ensemble.members[0].coordinates[0].beta = True
        return output

    monkeypatch.setattr(module, "_replay_sealed_inputs", mutating_replay)
    with pytest.raises(RuntimeError, match="mutated a frozen training model"):
        run_sealed_learning_frontier_replay(
            train_records=train, sealed_input=sealed_input,
            config=config, expected_bindings=experiment.bindings,
        )


def _config(
    *,
    seed: str = "offline-experiment-seed",
    fast_feedback_probability: float = 0.5,
) -> ExperimentConfig:
    policy = topic_learning_policy_from_json(
        {
            "version": "offline-test-v1",
            "mode": "disabled",
            "value": {
                "aggregate_top_k": 3,
                "aggregate_power": 4.0,
                "aggregate_saturation": 1.6094379124341003,
                "lower_bound_expansion_floor": 0.75,
                "weak_expansion_scale": 1.0,
                "weak_expansion_min_weight": 0.0,
            },
            "admission": {
                "threshold": 0.75,
                "floor": 0.5,
                "cold_exploration": 0.2,
                "mature_exploration": 0.01,
            },
            "fast_feedback": {
                "fast_feedback_probability": fast_feedback_probability,
                "uniform_exploration_probability": 0.0,
            },
            "sweep": {
                "threshold_initial": 1_000_000,
                "threshold_min": 1,
                "target_fraction": 0.25,
                "adapt_rate": 0.25,
                "deadband": 0.05,
                "min_change_factor": 0.8,
                "max_change_factor": 1.25,
                "interest_floor": 0.05,
                "uncertainty_weight": 0.5,
                "base_interval_seconds": 100.0,
                "completion_exponent": 0.5,
                "urgency_scale": 1_000_000.0,
            },
        }
    )
    return ExperimentConfig(
        policy=policy,
        matcher=KeywordMatcherSnapshot.from_terms(
            version="matcher-test-v1",
            canonical_name="alpha",
            approved_terms=("research", "evidence"),
            negative_terms=("spam", "noise"),
        ),
        seed=seed,
    )


def _complete_inputs() -> tuple[tuple[dict[str, object], ...], tuple[dict[str, object], ...]]:
    train: list[dict[str, object]] = []
    for index in range(8):
        train.append(
            {
                **_common(f"train-page-{index}", "2026-01-01T00:00:00Z", train=True),
                "kind": "page",
                "document": _document(positive=index % 2 == 0),
                "noisy": index % 2 != 0,
                "label_observations": _labels(
                    "strong" if index % 2 == 0 else "irrelevant",
                    record_id=index + 1,
                ),
            }
        )
    for index in range(40):
        positive = index % 2 == 0
        train.append(
            {
                **_common(f"train-direct-{index}", "2026-01-02T00:00:00Z", train=True),
                "kind": "html_link_direct",
                "ranking_id": f"train-ranking-{index // 2}",
                "rank_k": 2,
                "fetched": None,
                "label_observations": _labels(
                    "strong" if positive else "irrelevant",
                    record_id=100 + index,
                ),
                "link": _link(positive=positive),
            }
        )
    for index in range(24):
        train.append(
            {
                **_common(f"train-exact-{index}", "2026-01-03T00:00:00Z", train=True),
                "kind": "one_hop",
                "parent_link": _link(positive=True),
                "children": [
                    _child("known-a", positive=True, value=1.0),
                    _child("known-b", positive=True, value=0.4),
                ],
                "selected_child_id": None,
                "eligible_child_count": 2,
                "observation_complete": True,
                "intent": None,
            }
        )
    train.append(
        {
            **_common("train-weak", "2026-01-04T00:00:00Z", train=True),
            "kind": "one_hop",
            "parent_link": _link(positive=True),
            "children": [
                _child("selected-alpha", positive=True, value=0.0),
                _child("unknown-noise", positive=False, value=None),
            ],
            "selected_child_id": _target_id("selected-alpha"),
            "eligible_child_count": 2,
            "observation_complete": False,
            "intent": None,
        }
    )

    validation: list[dict[str, object]] = [
        {
            **_common("validation-page", "2026-02-01T00:00:00Z"),
            "kind": "page",
            "document": _document(positive=True),
            "noisy": False,
            "label_observations": _labels("strong"),
        },
        {
            **_common("validation-direct-good", "2026-02-02T00:00:00Z"),
            "kind": "html_link_direct",
            "ranking_id": "validation-ranking",
            "rank_k": 2,
            "fetched": True,
            "label_observations": _labels("strong"),
            "link": _link(positive=True),
        },
        {
            **_common("validation-direct-bad", "2026-02-02T00:00:01Z"),
            "kind": "html_link_direct",
            "ranking_id": "validation-ranking",
            "rank_k": 2,
            "fetched": True,
            "label_observations": _labels("irrelevant"),
            "link": _link(positive=False),
        },
        {
            **_common("validation-exact", "2026-02-03T00:00:00Z"),
            "kind": "one_hop",
            "parent_link": _link(positive=True),
            "children": [
                _child("exact-a", positive=True, value=1.0),
                _child("exact-b", positive=False, value=0.0),
            ],
            "selected_child_id": None,
            "eligible_child_count": 2,
            "observation_complete": True,
            "intent": "search",
        },
        {
            **_common("validation-lower", "2026-02-03T00:00:01Z"),
            "kind": "one_hop",
            "parent_link": _link(positive=True),
            "children": [
                _child("lower-known", positive=True, value=1.0),
                _child("lower-unknown", positive=False, value=None),
            ],
            "selected_child_id": None,
            "eligible_child_count": 3,
            "observation_complete": False,
            "intent": "navigation",
        },
        {
            **_common("validation-weak", "2026-02-03T00:00:02Z"),
            "kind": "one_hop",
            "parent_link": _link(positive=True),
            "children": [
                _child("weak-selected", positive=True, value=0.0),
                _child("weak-unknown", positive=False, value=None),
            ],
            "selected_child_id": _target_id("weak-selected"),
            "eligible_child_count": 2,
            "observation_complete": False,
            "intent": "other",
        },
        {
            **_common("admission-high", "2026-02-04T00:00:00Z"),
            "kind": "admission",
            "batch_id": "batch-1",
            "cost_units": 1.5,
            "label_observations": _labels("strong"),
            "history": "new",
            "link": _link(positive=True),
        },
        {
            **_common("admission-low", "2026-02-04T00:00:01Z"),
            "kind": "admission",
            "batch_id": "batch-1",
            "cost_units": 0.5,
            "label_observations": _labels("irrelevant"),
            "history": "existing_unfetched",
            "link": _link(positive=False),
        },
        _urgency(
            "urgency-new-1",
            "2026-02-05T00:00:00Z",
            round_id="round-1",
            candidate_id="never",
            sweep_started_at=200,
            last_processing=None,
            restart=False,
        ),
        _urgency(
            "urgency-aged-1",
            "2026-02-05T00:00:01Z",
            round_id="round-1",
            candidate_id="aged",
            sweep_started_at=200,
            last_processing=100,
            restart=False,
        ),
        _urgency(
            "urgency-failure-a",
            "2026-02-05T00:00:02Z",
            round_id="round-1",
            candidate_id="failure-pair",
            sweep_started_at=200,
            last_processing=None,
            restart=False,
            network_failures=0,
            process_failures=0,
        ),
        _urgency(
            "urgency-failure-b",
            "2026-02-05T00:00:03Z",
            round_id="round-1-paired",
            candidate_id="failure-pair",
            sweep_started_at=200,
            last_processing=None,
            restart=False,
            network_failures=7,
            process_failures=11,
        ),
        _urgency(
            "urgency-new-2",
            "2026-02-06T00:00:00Z",
            round_id="round-2",
            candidate_id="never",
            sweep_started_at=1_000,
            last_processing=None,
            restart=True,
        ),
        _urgency(
            "urgency-aged-2",
            "2026-02-06T00:00:01Z",
            round_id="round-2",
            candidate_id="aged",
            sweep_started_at=1_000,
            last_processing=100,
            restart=True,
            scheduler_observation={
                "hard_eligible": True,
                "reference_revisit_interval_seconds": 900,
                "rollover": {
                    "cursor_before": 10,
                    "fixed_tail_before": 10,
                    "max_url_id_at_rollover": 12,
                    "cursor_after": SWEEP_START_CURSOR,
                    "fixed_tail_after": 12,
                    "threshold_after": 1_000_000,
                    "policy_version_after": (
                        _config().policy.urgency_policy_state
                    ),
                },
            },
        ),
        {
            **_common("throughput", "2026-02-07T00:00:00Z"),
            "kind": "feature_throughput",
            "document": _document(positive=True),
            "candidate_links": [_link(positive=True), _link(positive=False)],
        },
    ]
    return tuple(train), tuple(validation)


def _common(
    record_id: str,
    observed_at: str,
    *,
    train: bool = False,
) -> dict[str, object]:
    return {
        "record_id": record_id,
        "observed_at": observed_at,
        "group": {
            "apex": "train.example" if train else "validation.example",
            "template": "train-article" if train else "validation-article",
            "language": "en",
            "page_length": "medium",
        },
    }


def _document(*, positive: bool) -> str:
    body = (
        "alpha research evidence explains a relevant scientific discovery "
        if positive
        else "spam noise boilerplate navigation unrelated generic material "
    )
    return f"<html><body><main><article><p>{body * 12}</p></article></main></body></html>"


def _link(*, positive: bool) -> dict[str, object]:
    return {
        "anchor_text": "alpha research evidence" if positive else "spam noise",
        "surrounding_text": "relevant scientific discovery" if positive else "generic directory",
        "left_context": "read",
        "right_context": "more",
        "container_text": "alpha evidence article" if positive else "spam noise links",
        "dom": {
            "region": "article" if positive else "nav",
            "tag_path": ["body", "main", "article"] if positive else ["body", "nav"],
            "container_tag": "article" if positive else "nav",
            "link_position": "first",
            "link_count_bucket": "2-3",
            "container_text_length_bucket": "40-159",
        },
        "source_direct_score": 80 if positive else 10,
    }


def _child(
    child_id: str,
    *,
    positive: bool,
    value: float | None,
) -> dict[str, object]:
    if value not in {None, 0.0, 0.4, 1.0}:
        raise ValueError("test child value must map to a frozen page label")
    label = {
        0.0: "irrelevant",
        0.4: "weak",
        1.0: "strong",
    }.get(value)
    return {
        "child_id": _target_id(child_id),
        "link": _link(positive=positive),
        "label_observations": [] if label is None else _labels(label),
    }


def _target_id(value: str) -> str:
    return f"https://target.example/{value}"


def _labels(
    label: str,
    *,
    record_id: int = 1,
    created_at: str = "2026-01-01T00:00:00Z",
    source_kind: str = "human",
    sample_weight: float = 1.0,
    provider: str | None = None,
    model: str | None = None,
    prompt_version: str | None = None,
) -> list[dict[str, object]]:
    return [
        {
            "id": record_id,
            "created_at": created_at,
            "label": label,
            "source_kind": source_kind,
            "sample_weight": sample_weight,
            "provider": provider,
            "model": model,
            "prompt_version": prompt_version,
        }
    ]


def _urgency(
    record_id: str,
    observed_at: str,
    *,
    round_id: str,
    candidate_id: str,
    sweep_started_at: int,
    last_processing: int | None,
    restart: bool,
    network_failures: int = 3,
    process_failures: int = 2,
    scheduler_observation: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        **_common(record_id, observed_at),
        "kind": "urgency",
        "round_id": round_id,
        "candidate_id": candidate_id,
        "restart": restart,
        "score": 20 if last_processing is not None else 80,
        "uncertainty": 30,
        "processing_completed_count": 2 if last_processing is not None else 0,
        "last_processing_attempted_at": last_processing,
        "last_fetch_attempted_at": last_processing,
        "sweep_started_at": sweep_started_at,
        "network_failure_count": network_failures,
        "process_failure_count": process_failures,
        "scheduler_observation": scheduler_observation,
    }


def _jsonl(raw: bytes) -> list[dict[str, object]]:
    assert raw.endswith(b"\n")
    return [json.loads(line) for line in raw.splitlines()]


def _encode_jsonl(rows: list[dict[str, object]]) -> bytes:
    return b"".join(
        json.dumps(
            row,
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
        + b"\n"
        for row in rows
    )


def _contains_key(value: object, keys: set[str]) -> bool:
    if isinstance(value, dict):
        return bool(set(value) & keys) or any(
            _contains_key(item, keys) for item in value.values()
        )
    if isinstance(value, list):
        return any(_contains_key(item, keys) for item in value)
    return False
