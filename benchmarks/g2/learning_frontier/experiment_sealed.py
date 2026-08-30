"""Gold-free sealed execution and strict input/gold/output reveal join."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib

from aichiver.application.learning.label_authority import PageLabel, PageLabelSource
from aichiver.feedback_limits import MAX_FROZEN_CHILD_VALUES

from .experiment_artifacts import (
    SEALED_GOLD_ROW_PROFILE,
    SEALED_OUTPUT_ROW_PROFILE,
    THROUGHPUT_WORKLOAD_PROFILE,
    ExperimentBindings,
    ExperimentConfig,
    _Unavailable,
    _canonical_jsonl,
    _canonical_text,
    _code_digest,
    _decode_canonical_jsonl,
    _exact_fields,
    _feature_schema_digest,
    _json_digest,
    _nonnegative_int,
    _optional_bool,
    _optional_intent,
    _optional_nonnegative_number,
    _positive_int,
    _strict_bool,
    _unit,
    canonical_experiment_config_sha256,
)
from .experiment_records import (
    _VALIDATION_KINDS,
    _Common,
    _ThroughputRecord,
    _common_output,
    _latest_source_label,
    _parse_common,
    _parse_rows,
    _parse_scheduler_observation,
    _parse_sealed_inputs,
    _required_target,
    _scheduler_observation_payload,
    _sealed_input_row,
    _snapshot_rows,
    _optional_target,
    _canonical_target_id,
    _require_split_contract,
)
from .experiment_replay import (
    PreparedThroughputWorkload,
    _create_models,
    _join_sealed_one_hop,
    _model_digest,
    _replay_sealed_inputs,
    _require_training_coverage,
    _train,
    _update_counts,
)


def run_sealed_learning_frontier_replay(
    *,
    train_records: tuple[Mapping[str, object], ...],
    sealed_input: bytes,
    config: ExperimentConfig,
    expected_bindings: ExperimentBindings,
) -> bytes:
    """Deterministically rebuild frozen models and replay gold-free sealed input."""

    if type(config) is not ExperimentConfig:
        raise TypeError("config must be an ExperimentConfig")
    if type(expected_bindings) is not ExperimentBindings:
        raise TypeError("expected_bindings must be ExperimentBindings")
    train_payloads, train_digest = _snapshot_rows(train_records, label="train")
    train = _parse_rows(train_payloads, split="train")
    input_payloads = _decode_canonical_jsonl(sealed_input, label="sealed input")
    sealed = _parse_sealed_inputs(input_payloads)
    _require_split_contract(train, sealed)

    config_digest = canonical_experiment_config_sha256(config)
    code_digest = _code_digest()
    feature_digest = _feature_schema_digest()
    expected = expected_bindings
    actual_static = {
        "config_sha256": config_digest,
        "code_sha256": code_digest,
        "feature_schema_sha256": feature_digest,
        "train_input_sha256": train_digest,
    }
    for field, actual in actual_static.items():
        if actual != getattr(expected, field):
            raise _Unavailable(
                "sealed_binding_mismatch",
                f"sealed replay {field} does not match the frozen experiment",
            )
    models = _create_models(
        config,
        config_digest=config_digest,
        train_input_digest=train_digest,
    )
    training = _train(models, train, config=config)
    _require_training_coverage(training)
    if _model_digest(models) != expected.model_sha256:
        raise _Unavailable(
            "sealed_model_digest_mismatch",
            "retrained sealed model does not match the frozen model digest",
        )
    if _update_counts(models) != expected.model_update_counts:
        raise _Unavailable(
            "sealed_model_update_mismatch",
            "retrained sealed model update counters do not match",
        )
    if tuple((name, family.lineage) for name, family in models.named()) != (
        expected.model_lineages
    ):
        raise _Unavailable(
            "sealed_model_lineage_mismatch",
            "retrained sealed model lineages do not match",
        )
    frozen_digest = _model_digest(models)
    output = _replay_sealed_inputs(models, sealed, config=config)
    if _model_digest(models) != frozen_digest:
        raise RuntimeError("sealed replay mutated a frozen training model")
    return _canonical_jsonl(output)


def prepare_throughput_workload(
    *,
    train_records: tuple[Mapping[str, object], ...],
    sealed_input: bytes,
    config: ExperimentConfig,
    expected_bindings: ExperimentBindings,
) -> PreparedThroughputWorkload:
    """Rebuild and verify the frozen gold-free workload without timing it."""

    if type(config) is not ExperimentConfig:
        raise TypeError("config must be an ExperimentConfig")
    if type(expected_bindings) is not ExperimentBindings:
        raise TypeError("expected_bindings must be ExperimentBindings")
    train_payloads, train_digest = _snapshot_rows(train_records, label="train")
    train = _parse_rows(train_payloads, split="train")
    sealed_rows = _decode_canonical_jsonl(sealed_input, label="sealed input")
    sealed = _parse_sealed_inputs(sealed_rows)
    _require_split_contract(train, sealed)
    actual = {
        "config_sha256": canonical_experiment_config_sha256(config),
        "code_sha256": _code_digest(),
        "feature_schema_sha256": _feature_schema_digest(),
        "train_input_sha256": train_digest,
    }
    for field, value in actual.items():
        if value != getattr(expected_bindings, field):
            raise _Unavailable(
                "throughput_binding_mismatch",
                f"throughput {field} does not match the frozen experiment",
            )
    models = _create_models(
        config,
        config_digest=actual["config_sha256"],
        train_input_digest=train_digest,
    )
    training = _train(models, train, config=config)
    _require_training_coverage(training)
    frozen_model = _model_digest(models)
    if frozen_model != expected_bindings.model_sha256:
        raise _Unavailable(
            "throughput_model_digest_mismatch",
            "throughput model does not match the frozen experiment",
        )
    if _update_counts(models) != expected_bindings.model_update_counts:
        raise _Unavailable(
            "throughput_model_update_mismatch",
            "throughput model updates do not match the frozen experiment",
        )
    if tuple((name, family.lineage) for name, family in models.named()) != (
        expected_bindings.model_lineages
    ):
        raise _Unavailable(
            "throughput_model_lineage_mismatch",
            "throughput model lineages do not match the frozen experiment",
        )
    records = tuple(item for item in sealed if isinstance(item, _ThroughputRecord))
    if not records:
        raise _Unavailable(
            "throughput_workload_missing",
            "sealed input contains no feature throughput workload",
        )
    workload_payload = {
        "profile": THROUGHPUT_WORKLOAD_PROFILE,
        "records": [_sealed_input_row(item) for item in records],
    }
    return PreparedThroughputWorkload(
        sealed_input_sha256=hashlib.sha256(sealed_input).hexdigest(),
        workload_sha256=_json_digest(workload_payload),
        candidate_count=sum(len(item.candidate_links) for item in records),
        _models=models,
        _records=records,
        _config=config,
        _frozen_model_sha256=frozen_model,
    )


def join_sealed_learning_frontier_records(
    *,
    sealed_input: bytes,
    sealed_gold: bytes,
    durable_output: bytes,
    config: ExperimentConfig,
) -> tuple[dict[str, object], ...]:
    """Join output with authority-bound input facts and independently held gold."""

    if type(config) is not ExperimentConfig:
        raise TypeError("config must be an ExperimentConfig")
    input_rows = _decode_canonical_jsonl(sealed_input, label="sealed input")
    gold_rows = _decode_canonical_jsonl(sealed_gold, label="sealed gold")
    output_rows = _decode_canonical_jsonl(durable_output, label="sealed output")
    inputs = {
        record.common.record_id: _sealed_input_row(record)
        for record in _parse_sealed_inputs(input_rows)
    }
    gold = _decode_sealed_gold(gold_rows)
    if set(inputs) != set(gold):
        raise ValueError("sealed input and gold are not a strict one-to-one join")
    for record_id, source in gold.items():
        input_row = inputs[record_id]
        common = source["common"]
        kind = source["kind"]
        assert isinstance(common, _Common) and isinstance(kind, str)
        expected_common = {**_common_output(common), "kind": kind}
        if any(input_row[field] != value for field, value in expected_common.items()):
            raise ValueError("sealed input and gold identity facts differ")
    output = _decode_sealed_output(output_rows, expected=gold, config=config)
    metrics: list[dict[str, object]] = []
    for record_id in sorted(gold):
        source = gold[record_id]
        prediction = output[record_id]
        common = source["common"]
        kind = source["kind"]
        values = source["gold"]
        assert isinstance(common, _Common)
        assert isinstance(kind, str) and isinstance(values, dict)
        if kind == "page":
            noisy = _strict_bool(inputs[record_id]["noisy"], label="noisy")
            metrics.append(
                {
                    **_common_output(common),
                    "kind": "page",
                    "noisy": noisy,
                    "gold_label": values["gold_label"],
                    "strong_gold": values["strong_gold"],
                    "human_label": values["human_label"],
                    "llm_label": values["llm_label"],
                    "prediction": prediction["prediction"],
                }
            )
        elif kind == "html_link_direct":
            input_row = inputs[record_id]
            metrics.append(
                {
                    **_common_output(common),
                    "kind": "html_link_direct",
                    "ranking_id": input_row["ranking_id"],
                    "rank_k": input_row["rank_k"],
                    "gold_direct_value": values["gold_direct_value"],
                    "high_value": (
                        float(values["gold_direct_value"])
                        >= config.direct_high_value_cutoff
                    ),
                    "fetched": values["fetched"],
                    "prediction": prediction["prediction"],
                    "baseline_prediction": prediction["baseline_prediction"],
                }
            )
        elif kind == "one_hop":
            _join_sealed_one_hop(
                metrics,
                common,
                values,
                prediction,
                config=config,
            )
        elif kind == "admission":
            metrics.append(
                {
                    **_common_output(common),
                    "kind": "admission",
                    "high_value": values["high_value"],
                    "cost_units": values["cost_units"],
                    "disabled_baseline_admitted": True,
                    "normal_admitted": prediction["normal_admitted"],
                    "fast_override": prediction["fast_override"],
                    "final_admitted": prediction["final_admitted"],
                }
            )
        elif kind == "urgency":
            observation = values["scheduler_observation"]
            baseline_selected = (
                None if observation is None else observation["hard_eligible"]
            )
            reference_interval = (
                None
                if observation is None
                else observation["reference_revisit_interval_seconds"]
            )
            rollover = None if observation is None else observation["rollover"]
            rollover_consistent = None
            if rollover is not None and prediction["threshold_after"] is not None:
                rollover_consistent = (
                    rollover["cursor_before"] == rollover["fixed_tail_before"]
                    and rollover["cursor_after"] == 0
                    and rollover["fixed_tail_after"]
                    == rollover["max_url_id_at_rollover"]
                    and rollover["threshold_after"] == prediction["threshold_after"]
                    and rollover["policy_version_after"]
                    == config.policy.urgency_policy_version
                )
            metrics.append(
                {
                    **_common_output(common),
                    "kind": "urgency",
                    "sample_type": "candidate",
                    "round_id": prediction["round_id"],
                    "candidate_id": prediction["candidate_id"],
                    "restart": prediction["restart"],
                    "urgency": prediction["urgency"],
                    "selected": prediction["selected"],
                    "threshold_round": prediction["threshold_round"],
                    "age_seconds": prediction["age_seconds"],
                    "never_attempted": prediction["never_attempted"],
                    "network_failure_count": prediction["network_failure_count"],
                    "process_failure_count": prediction["process_failure_count"],
                    "baseline_selected": baseline_selected,
                    "reference_revisit_interval_seconds": reference_interval,
                    "rollover_observation": rollover,
                    "rollover_consistent": rollover_consistent,
                }
            )
            if prediction["never_attempted"]:
                candidate = _common_output(common)
                candidate["record_id"] = f"{record_id}::never-attempted"
                metrics.append(
                    {
                        **candidate,
                        "kind": "urgency",
                        "sample_type": "never_attempted_candidate",
                        "starved": prediction["starved"],
                    }
                )
            if prediction["threshold_round_observation"]:
                threshold = _common_output(common)
                threshold["record_id"] = f"{record_id}::threshold-round"
                metrics.append(
                    {
                        **threshold,
                        "kind": "urgency",
                        "sample_type": "threshold_round",
                        "threshold_reachable": prediction["threshold_reachable"],
                        "restart": prediction["restart"],
                        "threshold_before": prediction["threshold_round"],
                        "threshold_after": prediction["threshold_after"],
                        "considered_count": prediction["considered_count"],
                        "selected_count": prediction["selected_count"],
                        "target_count": prediction["target_count"],
                        "direction_correct": prediction["direction_correct"],
                    }
                )
        elif kind == "feature_throughput":
            # Deterministic replay binds only the workload operation count.
            # Wall-clock throughput belongs to a separate run/environment
            # evidence artifact and is never promoted to a model metric here.
            pass
        else:  # pragma: no cover - decoder owns the closed kind set.
            raise AssertionError(kind)
    metrics.sort(key=lambda row: (str(row["observed_at"]), str(row["record_id"])))
    return tuple(metrics)


def _decode_sealed_gold(
    rows: tuple[dict[str, object], ...],
) -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    identities = [row.get("record_id") for row in rows]
    if not all(isinstance(identity, str) for identity in identities):
        raise ValueError("sealed gold record_id must be text")
    if identities != sorted(identities) or len(set(identities)) != len(identities):
        raise ValueError("sealed gold record_id values must be unique and sorted")
    for row in rows:
        _exact_fields(
            row,
            {"profile", "record_id", "kind", "observed_at", "group", "gold"},
            label="sealed gold row",
        )
        if row["profile"] != SEALED_GOLD_ROW_PROFILE:
            raise ValueError("sealed gold row profile is unsupported")
        kind = row["kind"]
        if kind not in _VALIDATION_KINDS:
            raise ValueError("sealed gold kind is unsupported")
        common = _parse_common(row, label="sealed gold row")
        values = row["gold"]
        if type(values) is not dict:
            raise ValueError("sealed gold value must be an object")
        normalized = _validate_sealed_gold_values(str(kind), values)
        result[common.record_id] = {
            "kind": kind,
            "common": common,
            "gold": normalized,
        }
    return result


def _validate_sealed_gold_values(
    kind: str,
    values: dict[str, object],
) -> dict[str, object]:
    if kind == "page":
        _exact_fields(values, {"label_observations"}, label="page gold")
        target = _required_target(
            values["label_observations"],
            label="label_observations",
        )
        return {
            "gold_label": target.label.value,
            "strong_gold": target.label is PageLabel.STRONG,
            "human_label": _latest_source_label(
                target,
                PageLabelSource.HUMAN,
            ),
            "llm_label": _latest_source_label(
                target,
                PageLabelSource.LLM,
            ),
            "provenance_sha256": target.provenance_sha256,
        }
    elif kind == "html_link_direct":
        _exact_fields(
            values,
            {"fetched", "label_observations"},
            label="direct gold",
        )
        target = _required_target(
            values["label_observations"],
            label="label_observations",
        )
        return {
            "fetched": _optional_bool(values["fetched"], label="fetched"),
            "gold_direct_value": target.value,
            "provenance_sha256": target.provenance_sha256,
        }
    elif kind == "one_hop":
        _exact_fields(
            values,
            {
                "children",
                "selected_child_id",
                "eligible_child_count",
                "observation_complete",
                "intent",
            },
            label="one-hop gold",
        )
        children = values["children"]
        if not isinstance(children, list) or len(children) > MAX_FROZEN_CHILD_VALUES:
            raise ValueError("one-hop gold children are invalid")
        previous = ""
        normalized_children: list[dict[str, object]] = []
        for child in children:
            if type(child) is not dict:
                raise ValueError("one-hop child gold must be an object")
            _exact_fields(
                child,
                {"child_id", "label_observations"},
                label="one-hop child gold",
            )
            child_id = _canonical_target_id(child["child_id"])
            if child_id <= previous:
                raise ValueError(
                    "one-hop child gold identities must be sorted and unique"
                )
            previous = child_id
            target = _optional_target(
                child["label_observations"],
                label="label_observations",
            )
            normalized_children.append(
                {
                    "child_id": child_id,
                    "direct_value": None if target is None else target.value,
                    "direct_trust": None if target is None else target.trust,
                    "provenance_sha256": (
                        None if target is None else target.provenance_sha256
                    ),
                }
            )
        selected = values["selected_child_id"]
        if selected is not None:
            selected = _canonical_target_id(selected)
            selected_child = next(
                (
                    child
                    for child in normalized_children
                    if child["child_id"] == selected
                ),
                None,
            )
            if selected_child is None:
                raise ValueError("selected_child_id is absent from one-hop gold")
            if selected_child["direct_value"] is None:
                raise ValueError("selected_child_id lacks an authoritative label")
        eligible = _nonnegative_int(
            values["eligible_child_count"],
            label="eligible_child_count",
        )
        complete = _strict_bool(
            values["observation_complete"],
            label="observation_complete",
        )
        if eligible < len(children) or (complete and eligible != len(children)):
            raise ValueError("one-hop eligible-child census is inconsistent")
        return {
            "children": normalized_children,
            "selected_child_id": selected,
            "eligible_child_count": eligible,
            "observation_complete": complete,
            "intent": _optional_intent(values["intent"]),
        }
    elif kind == "admission":
        _exact_fields(
            values,
            {
                "cost_units",
                "label_observations",
            },
            label="admission gold",
        )
        target = _required_target(
            values["label_observations"],
            label="label_observations",
        )
        return {
            "high_value": target.label is PageLabel.STRONG,
            "cost_units": _optional_nonnegative_number(
                values["cost_units"],
                label="cost_units",
            ),
            "provenance_sha256": target.provenance_sha256,
        }
    elif kind == "urgency":
        _exact_fields(values, {"scheduler_observation"}, label="urgency gold")
        return {
            "scheduler_observation": _scheduler_observation_payload(
                _parse_scheduler_observation(values["scheduler_observation"])
            )
        }
    elif kind == "feature_throughput":
        _exact_fields(values, set(), label="feature_throughput gold")
        return {}
    else:  # pragma: no cover - caller owns closed kind set.
        raise AssertionError(kind)


def _decode_sealed_output(
    rows: tuple[dict[str, object], ...],
    *,
    expected: Mapping[str, Mapping[str, object]],
    config: ExperimentConfig,
) -> dict[str, dict[str, object]]:
    output_ids = [row.get("output_id") for row in rows]
    if not all(isinstance(identity, str) for identity in output_ids):
        raise ValueError("sealed output_id must be text")
    if output_ids != sorted(output_ids) or len(set(output_ids)) != len(output_ids):
        raise ValueError("sealed output_id values must be unique and sorted")
    result: dict[str, dict[str, object]] = {}
    base = {"profile", "output_id", "source_record_id", "kind"}
    derived_fields = {
        "page": {"prediction"},
        "html_link_direct": {"prediction", "baseline_prediction"},
        "one_hop": {
            "prediction",
            "shadow_prediction",
            "weak_prediction",
            "shadow_decision",
            "active_decision",
            "child_direct_predictions",
            "expansion_trust",
        },
        "admission": {"normal_admitted", "fast_override", "final_admitted"},
        "urgency": {
            "round_id",
            "candidate_id",
            "restart",
            "urgency",
            "selected",
            "threshold_round",
            "age_seconds",
            "network_failure_count",
            "process_failure_count",
            "never_attempted",
            "starved",
            "threshold_round_observation",
            "threshold_reachable",
            "threshold_after",
            "considered_count",
            "selected_count",
            "target_count",
            "direction_correct",
        },
        "feature_throughput": {"candidate_count"},
    }
    for row in rows:
        if row.get("profile") != SEALED_OUTPUT_ROW_PROFILE:
            raise ValueError("sealed output row profile is unsupported")
        source = _canonical_text(row.get("source_record_id"), label="source_record_id")
        if source in result or source not in expected:
            raise ValueError("sealed output source identity is duplicate or unknown")
        kind = row.get("kind")
        if kind != expected[source]["kind"] or kind not in derived_fields:
            raise ValueError("sealed output kind does not match gold identity")
        _exact_fields(row, base | derived_fields[str(kind)], label="sealed output row")
        if row["output_id"] != f"{kind}::{source}":
            raise ValueError("sealed output_id is not canonical")
        _validate_sealed_output_values(
            str(kind),
            row,
            expected_gold=expected[source]["gold"],
            config=config,
        )
        result[source] = row
    if set(result) != set(expected):
        raise ValueError("sealed output and gold are not a strict one-to-one join")
    return result


def _validate_sealed_output_values(
    kind: str,
    row: Mapping[str, object],
    *,
    expected_gold: object,
    config: ExperimentConfig,
) -> None:
    if kind == "page":
        _unit(row["prediction"], label="prediction")
    elif kind == "html_link_direct":
        _unit(row["prediction"], label="prediction")
        _unit(row["baseline_prediction"], label="baseline_prediction")
    elif kind == "one_hop":
        for field in ("prediction", "shadow_prediction", "weak_prediction"):
            _unit(row[field], label=field)
        shadow_decision = _strict_bool(
            row["shadow_decision"],
            label="shadow_decision",
        )
        active_decision = _strict_bool(
            row["active_decision"],
            label="active_decision",
        )
        if shadow_decision != (
            float(row["shadow_prediction"]) >= config.expansion_decision_threshold
        ):
            raise ValueError("shadow decision is inconsistent with frozen threshold")
        if active_decision != (
            float(row["weak_prediction"]) >= config.expansion_decision_threshold
        ):
            raise ValueError("active decision is inconsistent with frozen threshold")
        _unit(row["expansion_trust"], label="expansion_trust")
        predictions = row["child_direct_predictions"]
        if not isinstance(predictions, list):
            raise ValueError("child_direct_predictions must be an array")
        child_ids: list[str] = []
        for item in predictions:
            if type(item) is not dict:
                raise ValueError("child direct prediction must be an object")
            _exact_fields(
                item,
                {"child_id", "prediction"},
                label="child direct prediction",
            )
            child_ids.append(_canonical_target_id(item["child_id"]))
            _unit(item["prediction"], label="child prediction")
        if child_ids != sorted(set(child_ids)):
            raise ValueError(
                "child direct prediction identities must be sorted and unique"
            )
        if not isinstance(expected_gold, Mapping):
            raise ValueError("one-hop gold is unavailable")
        expected_children = expected_gold.get("children")
        if not isinstance(expected_children, list) or child_ids != [
            child["child_id"] for child in expected_children
        ]:
            raise ValueError("child predictions do not match sealed gold identities")
    elif kind == "admission":
        for field in ("normal_admitted", "fast_override", "final_admitted"):
            _strict_bool(row[field], label=field)
        if row["fast_override"] and row["normal_admitted"]:
            raise ValueError("fast override cannot duplicate normal admission")
        if row["final_admitted"] != (row["normal_admitted"] or row["fast_override"]):
            raise ValueError("final admission is inconsistent")
    elif kind == "urgency":
        _canonical_text(row["round_id"], label="round_id")
        _canonical_text(row["candidate_id"], label="candidate_id")
        restart = _strict_bool(row["restart"], label="restart")
        urgency = _nonnegative_int(row["urgency"], label="urgency")
        selected = _strict_bool(row["selected"], label="selected")
        threshold_round = _nonnegative_int(
            row["threshold_round"],
            label="threshold_round",
        )
        if urgency > config.policy.sweep.urgency_max:
            raise ValueError("urgency exceeds the frozen urgency maximum")
        if threshold_round > config.policy.sweep.urgency_max:
            raise ValueError("threshold_round exceeds the urgency maximum")
        if selected != (urgency >= threshold_round):
            raise ValueError("selected is inconsistent with urgency threshold")
        _nonnegative_int(row["age_seconds"], label="age_seconds")
        _nonnegative_int(
            row["network_failure_count"],
            label="network_failure_count",
        )
        _nonnegative_int(
            row["process_failure_count"],
            label="process_failure_count",
        )
        never = _strict_bool(row["never_attempted"], label="never_attempted")
        threshold = _strict_bool(
            row["threshold_round_observation"],
            label="threshold_round_observation",
        )
        if never:
            _strict_bool(row["starved"], label="starved")
        elif row["starved"] is not None:
            raise ValueError("attempted urgency output must have null starved")
        if threshold:
            _strict_bool(row["threshold_reachable"], label="threshold_reachable")
            threshold_after = _nonnegative_int(
                row["threshold_after"],
                label="threshold_after",
            )
            considered = _positive_int(
                row["considered_count"],
                label="considered_count",
            )
            selected_count = _nonnegative_int(
                row["selected_count"],
                label="selected_count",
            )
            _nonnegative_int(row["target_count"], label="target_count")
            _strict_bool(row["direction_correct"], label="direction_correct")
            if selected_count > considered:
                raise ValueError("round selected_count exceeds considered_count")
            if restart and threshold_after != threshold_round:
                raise ValueError("recovered round changed its threshold")
        elif row["threshold_reachable"] is not None:
            raise ValueError(
                "non-representative round output must have null reachability"
            )
        elif any(
            row[field] is not None
            for field in (
                "threshold_after",
                "considered_count",
                "selected_count",
                "target_count",
                "direction_correct",
            )
        ):
            raise ValueError("non-representative round output carries round facts")
    elif kind == "feature_throughput":
        _positive_int(row["candidate_count"], label="candidate_count")
    else:  # pragma: no cover - caller owns closed kind set.
        raise AssertionError(kind)


__all__ = [
    "join_sealed_learning_frontier_records",
    "prepare_throughput_workload",
    "run_sealed_learning_frontier_replay",
]
