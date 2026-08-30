"""Fail-closed F0 evaluation of one executable WP-01 experiment."""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from .dataset import (
    F0_GATE_NAMES,
    DatasetManifest,
    DatasetSplit,
    FreezeReceipt,
    GateThresholdEvidence,
    LearningFrontierInputError,
    _canonical_json as _canonical_dataset_json,
    _load_freeze_receipt_with_raw,
    load_dataset_manifest,
    load_dataset_split,
    load_freeze_receipt,
    load_gate_thresholds,
    verify_freeze_receipt,
)
from .experiment import (
    ExperimentBindings,
    ExperimentConfig,
    ExperimentResult,
    canonical_experiment_config_sha256,
    experiment_config_from_json,
    experiment_config_to_json,
    prepare_throughput_workload,
    run_learning_frontier_experiment,
    verify_experiment_result,
)
from .experiment_records import _partition_sealed_records
from .experiment_artifacts import _code_digest, _feature_schema_digest
from .metrics import evaluate_metrics_and_gates
from .rollout_catalog import (
    FrozenRolloutPolicy,
    decode_rollout_policy_json,
    encode_rollout_policy_json,
)
from .rollout_conformance import rollout_code_sha256
from .throughput import (
    THROUGHPUT_ENVIRONMENT_PROFILE,
    THROUGHPUT_EVIDENCE_PROFILE,
    THROUGHPUT_RUN_SPEC_PROFILE,
    ThroughputEvidence,
    ThroughputRunSpec,
    run_learning_frontier_throughput,
)

REPORT_PROFILE = "aichiver-learning-frontier-f0-report-v2"
F0_AUTHORITY_BINDINGS_PROFILE = (
    "aichiver-learning-frontier-f0-experiment-bindings-authority-v1"
)
MAX_F0_REPORT_BYTES = 16 * 1024 * 1024
MAX_F0_AUTHORITY_DOCUMENT_BYTES = 1 * 1024 * 1024
_MAX_JSON_DEPTH = 64
_F0_THROUGHPUT_RUN_SPEC = ThroughputRunSpec()
_METRIC_SECTIONS = frozenset(
    {"page", "link_direct", "one_hop", "admission", "urgency", "throughput"}
)
_REPORT_FIELDS = frozenset(
    {
        "profile",
        "status",
        "f0_passed",
        "reasons",
        "inputs",
        "metrics",
        "gates",
        "scope_limits",
    }
)
_INPUT_FIELDS = frozenset(
    {
        "dataset_manifest",
        "loaded_splits",
        "gates",
        "freeze_receipt",
        "experiment",
        "throughput",
    }
)
_LOADED_SPLIT_FIELDS = frozenset({"train", "validation", "frozen_test"})
_EXPERIMENT_SUMMARY_FIELDS = frozenset(
    {"status", "artifact_sha256", "bindings", "diagnostics"}
)
_THROUGHPUT_FIELDS = frozenset(
    {
        "profile",
        "bindings",
        "sealed_input_sha256",
        "workload_sha256",
        "run_spec",
        "run_spec_sha256",
        "environment",
        "environment_sha256",
        "candidate_count",
        "operation_count_per_sample",
        "elapsed_ns_samples",
        "artifact_sha256",
    }
)
_THROUGHPUT_RUN_SPEC_FIELDS = frozenset(
    {"profile", "sample_count", "repetitions", "warmup_repetitions"}
)
_THROUGHPUT_ENVIRONMENT_FIELDS = frozenset(
    {
        "profile",
        "system",
        "release",
        "machine",
        "python_implementation",
        "python_version",
        "logical_cpu_count",
    }
)


@dataclass(frozen=True, slots=True)
class FrozenF0Authority:
    """Path-loaded F0 authority safe for the next sealed preparation step."""

    report_sha256: str
    freeze_receipt_sha256: str
    experiment_artifact_sha256: str
    experiment_bindings_sha256: str
    bindings: ExperimentBindings
    throughput_artifact_sha256: str
    throughput_environment_sha256: str
    manifest: DatasetManifest
    gates: GateThresholdEvidence
    receipt: FreezeReceipt
    train: DatasetSplit
    validation: DatasetSplit
    config: ExperimentConfig
    rollout_policy: FrozenRolloutPolicy


@dataclass(frozen=True, slots=True)
class _ReconstructedF0:
    authority: FrozenF0Authority
    experiment: ExperimentResult
    sealed_input: bytes
    reported_throughput: ThroughputEvidence


def build_f0_report(
    *,
    dataset_manifest: str | Path,
    gate_thresholds: str | Path,
    freeze_receipt: str | Path,
    config: ExperimentConfig,
    rollout_policy: FrozenRolloutPolicy,
) -> dict[str, object]:
    """Verify frozen inputs and evaluate only producer-derived validation rows.

    The manifest loader deliberately does not touch split files. This function
    then opens train and validation explicitly; the frozen-test path is never
    statted or read by F0.
    """

    if type(config) is not ExperimentConfig:
        raise TypeError("config must be an ExperimentConfig")
    if type(rollout_policy) is not FrozenRolloutPolicy:
        raise TypeError("rollout_policy must be a FrozenRolloutPolicy")

    manifest: DatasetManifest | None = None
    gates: GateThresholdEvidence | None = None
    receipt: FreezeReceipt | None = None
    errors: list[dict[str, str]] = []
    for loader, path, slot in (
        (load_dataset_manifest, dataset_manifest, "manifest"),
        (load_gate_thresholds, gate_thresholds, "gates"),
        (load_freeze_receipt, freeze_receipt, "receipt"),
    ):
        try:
            loaded = loader(path)
        except LearningFrontierInputError as exc:
            errors.append({"code": exc.code, "message": str(exc)})
            continue
        if slot == "manifest":
            manifest = loaded  # type: ignore[assignment]
        elif slot == "gates":
            gates = loaded  # type: ignore[assignment]
        else:
            receipt = loaded  # type: ignore[assignment]

    if manifest is not None and gates is not None and receipt is not None:
        try:
            verify_freeze_receipt(receipt, manifest, gates)
            _verify_receipt_producer_precommit(receipt, config=config)
            if receipt.rollout_policy_sha256 != rollout_policy.sha256:
                raise LearningFrontierInputError(
                    "freeze_receipt_digest_mismatch",
                    "rollout policy differs from the precommitted freeze receipt",
                )
        except (LearningFrontierInputError, OSError, RuntimeError, ValueError) as exc:
            code = getattr(exc, "code", "freeze_receipt_digest_mismatch")
            if not isinstance(code, str) or not code:
                code = "freeze_receipt_digest_mismatch"
            errors.append({"code": code, "message": str(exc)})

    inputs = _inputs(
        manifest=manifest,
        gates=gates,
        receipt=receipt,
        train=None,
        validation=None,
        experiment=None,
        throughput=None,
    )
    if errors:
        return _unavailable(inputs=inputs, reasons=errors)

    assert manifest is not None and gates is not None and receipt is not None
    try:
        train = load_dataset_split(manifest, "train")
        validation = load_dataset_split(manifest, "validation")
    except LearningFrontierInputError as exc:
        return _unavailable(
            inputs=inputs,
            reasons=[{"code": exc.code, "message": str(exc)}],
        )

    inputs = _inputs(
        manifest=manifest,
        gates=gates,
        receipt=receipt,
        train=train,
        validation=validation,
        experiment=None,
        throughput=None,
    )
    try:
        experiment = run_learning_frontier_experiment(
            train_records=train.records,
            validation_records=validation.records,
            config=config,
        )
    except (OSError, RuntimeError, TypeError, ValueError, OverflowError) as exc:
        return _unavailable(
            inputs=inputs,
            reasons=[
                {
                    "code": "experiment_producer_unavailable",
                    "message": str(exc),
                }
            ],
        )
    inputs = _inputs(
        manifest=manifest,
        gates=gates,
        receipt=receipt,
        train=train,
        validation=validation,
        experiment=experiment,
        throughput=None,
    )
    if experiment.status != "complete":
        reasons = [
            {"code": code, "message": message} for code, message in experiment.reasons
        ]
        return _unavailable(
            inputs=inputs,
            reasons=reasons
            or [
                {
                    "code": "experiment_unavailable",
                    "message": "the WP-01 experiment did not produce complete evidence",
                }
            ],
        )
    if not verify_experiment_result(
        experiment,
        train_records=train.records,
        validation_records=validation.records,
        config=config,
    ):
        return _unavailable(
            inputs=inputs,
            reasons=[
                {
                    "code": "experiment_binding_mismatch",
                    "message": (
                        "experiment artifact does not match the frozen inputs, "
                        "configuration, feature schema, or current producer code"
                    ),
                }
            ],
        )

    bindings = experiment.bindings
    if bindings is None:
        return _unavailable(
            inputs=inputs,
            reasons=[
                {
                    "code": "experiment_binding_missing",
                    "message": "complete experiment omitted its immutable bindings",
                }
            ],
        )
    try:
        sealed_input, _sealed_gold = _partition_sealed_records(validation.records)
        throughput = run_learning_frontier_throughput(
            train_records=train.records,
            sealed_input=sealed_input,
            config=config,
            expected_bindings=bindings,
            run_spec=_F0_THROUGHPUT_RUN_SPEC,
        )
    except (OSError, RuntimeError, TypeError, ValueError, OverflowError) as exc:
        code = getattr(exc, "code", "throughput_measurement_unavailable")
        if not isinstance(code, str) or not code:
            code = "throughput_measurement_unavailable"
        return _unavailable(
            inputs=inputs,
            reasons=[{"code": code, "message": str(exc)}],
        )
    if not _throughput_evidence_is_bound(
        throughput,
        bindings=bindings,
        train_records=train.records,
        sealed_input=sealed_input,
        config=config,
    ):
        return _unavailable(
            inputs=inputs,
            reasons=[
                {
                    "code": "throughput_evidence_binding_mismatch",
                    "message": (
                        "in-process throughput evidence does not match the fixed "
                        "run, workload, environment, experiment, or model bindings"
                    ),
                }
            ],
        )
    inputs = _inputs(
        manifest=manifest,
        gates=gates,
        receipt=receipt,
        train=train,
        validation=validation,
        experiment=experiment,
        throughput=throughput,
    )

    try:
        metrics, gate_results = evaluate_metrics_and_gates(
            experiment.metric_records,
            gates,
            throughput_evidence=throughput,
        )
        return _evaluated_report(
            inputs=inputs,
            metrics=metrics,
            gate_results=gate_results,
        )
    except (
        LearningFrontierInputError,
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
    ) as exc:
        code = (
            exc.code
            if isinstance(exc, LearningFrontierInputError)
            else "experiment_metric_records_invalid"
        )
        return _unavailable(
            inputs=inputs,
            reasons=[{"code": code, "message": str(exc)}],
        )


def decode_and_verify_f0_report(
    *,
    f0_report_path: str | Path,
    dataset_manifest_path: str | Path,
    gate_thresholds_path: str | Path,
    freeze_receipt_path: str | Path,
    experiment_config_path: str | Path,
    rollout_policy_path: str | Path,
) -> FrozenF0Authority:
    """Load and reconstruct the complete non-test F0 authority from paths.

    Receipt precommit verification finishes before train or validation is
    opened. Frozen-test is never statted or opened by this use case. Reported
    timing is content-bound, then a new trusted measurement must independently
    reproduce a passing fixed-workload gate on the reported environment.
    """

    manifest = load_dataset_manifest(dataset_manifest_path)
    gates = load_gate_thresholds(gate_thresholds_path)
    receipt_raw, receipt = _load_freeze_receipt_with_raw(freeze_receipt_path)
    if receipt_raw != _canonical_receipt_bytes(receipt):
        raise LearningFrontierInputError(
            "f0_authority_input_invalid",
            "freeze receipt is not canonical",
        )
    config_raw = _read_authority_document(
        experiment_config_path,
        label="experiment config",
        maximum=MAX_F0_AUTHORITY_DOCUMENT_BYTES,
    )
    config = experiment_config_from_json(config_raw)
    if experiment_config_to_json(config).encode("ascii") != config_raw:
        raise LearningFrontierInputError(
            "f0_authority_input_invalid",
            "experiment config is not canonical",
        )
    policy_raw = _read_authority_document(
        rollout_policy_path,
        label="rollout policy",
        maximum=MAX_F0_AUTHORITY_DOCUMENT_BYTES,
    )
    rollout_policy = decode_rollout_policy_json(policy_raw)
    if encode_rollout_policy_json(rollout_policy) != policy_raw:
        raise LearningFrontierInputError(
            "f0_authority_input_invalid",
            "rollout policy is not canonical",
        )
    verify_freeze_receipt(receipt, manifest, gates)
    _verify_receipt_producer_precommit(receipt, config=config)
    if receipt.rollout_policy_sha256 != rollout_policy.sha256:
        raise LearningFrontierInputError(
            "freeze_receipt_digest_mismatch",
            "rollout policy differs from the precommitted freeze receipt",
        )

    train = load_dataset_split(manifest, "train")
    validation = load_dataset_split(manifest, "validation")
    raw = _read_authority_document(
        f0_report_path,
        label="F0 report",
        maximum=MAX_F0_REPORT_BYTES,
    )
    reconstructed = _decode_and_verify_f0_report_content(
        raw,
        manifest=manifest,
        gates=gates,
        receipt=receipt,
        train=train,
        validation=validation,
        config=config,
        rollout_policy=rollout_policy,
        freeze_receipt_sha256=hashlib.sha256(receipt_raw).hexdigest(),
    )
    _verify_fresh_throughput(reconstructed)
    return reconstructed.authority


def _decode_and_verify_f0_report_content(
    raw: bytes,
    *,
    manifest: DatasetManifest,
    gates: GateThresholdEvidence,
    receipt: FreezeReceipt,
    train: DatasetSplit,
    validation: DatasetSplit,
    config: ExperimentConfig,
    rollout_policy: FrozenRolloutPolicy,
    freeze_receipt_sha256: str,
) -> _ReconstructedF0:
    """Reconstruct content already loaded by the path-only authority."""

    _require_authority_types(
        manifest=manifest,
        gates=gates,
        receipt=receipt,
        train=train,
        validation=validation,
        config=config,
        rollout_policy=rollout_policy,
    )
    if not _is_sha256(freeze_receipt_sha256):
        _report_error("freeze receipt content digest is invalid")
    verify_freeze_receipt(receipt, manifest, gates)
    _verify_receipt_producer_precommit(receipt, config=config)
    if receipt.rollout_policy_sha256 != rollout_policy.sha256:
        _report_error("rollout policy differs from the freeze receipt")
    _require_split_binding(train, manifest=manifest, name="train")
    _require_split_binding(validation, manifest=manifest, name="validation")
    payload = _decode_canonical_f0_report(raw)
    _exact_fields(payload, _REPORT_FIELDS, label="F0 report")
    if (
        payload["profile"] != REPORT_PROFILE
        or payload["status"] != "passed"
        or payload["f0_passed"] is not True
        or payload["reasons"] != []
    ):
        _report_error("F0 report is not a successful frozen evaluation")

    inputs = _object(payload["inputs"], label="F0 report inputs")
    _exact_fields(inputs, _INPUT_FIELDS, label="F0 report inputs")
    loaded_splits = _object(
        inputs["loaded_splits"],
        label="F0 report loaded_splits",
    )
    _exact_fields(
        loaded_splits,
        _LOADED_SPLIT_FIELDS,
        label="F0 report loaded_splits",
    )
    if (
        inputs["dataset_manifest"] != manifest.as_dict()
        or inputs["gates"] != gates.as_dict()
        or inputs["freeze_receipt"] != receipt.as_dict()
        or loaded_splits["train"] != train.evidence.as_dict()
        or loaded_splits["validation"] != validation.evidence.as_dict()
        or loaded_splits["frozen_test"] != "not_read_by_f0"
    ):
        _report_error("F0 report inputs differ from the frozen authority")

    experiment = run_learning_frontier_experiment(
        train_records=train.records,
        validation_records=validation.records,
        config=config,
    )
    if experiment.status != "complete" or not verify_experiment_result(
        experiment,
        train_records=train.records,
        validation_records=validation.records,
        config=config,
    ):
        _report_error("F0 experiment cannot be reproduced from frozen inputs")
    bindings = experiment.bindings
    artifact_sha256 = experiment.artifact_sha256
    if bindings is None or artifact_sha256 is None:
        _report_error("reproduced F0 experiment omitted immutable bindings")
    _verify_receipt_experiment_bindings(
        receipt,
        bindings=bindings,
        config=config,
    )
    experiment_summary = _object(
        inputs["experiment"],
        label="F0 report experiment",
    )
    _exact_fields(
        experiment_summary,
        _EXPERIMENT_SUMMARY_FIELDS,
        label="F0 report experiment",
    )
    expected_experiment_summary = {
        "status": experiment.status,
        "artifact_sha256": artifact_sha256,
        "bindings": bindings.as_dict(),
        "diagnostics": experiment.diagnostics,
    }
    if experiment_summary != expected_experiment_summary:
        _report_error("F0 report experiment differs from deterministic replay")

    sealed_input, _sealed_gold = _partition_sealed_records(validation.records)
    throughput = _decode_throughput_evidence(
        inputs["throughput"],
        bindings=bindings,
    )
    if not _throughput_evidence_is_bound(
        throughput,
        bindings=bindings,
        train_records=train.records,
        sealed_input=sealed_input,
        config=config,
    ):
        _report_error("F0 throughput evidence is not internally bound")

    try:
        metrics, gate_results = evaluate_metrics_and_gates(
            experiment.metric_records,
            gates,
            throughput_evidence=throughput,
        )
        expected_inputs = _inputs(
            manifest=manifest,
            gates=gates,
            receipt=receipt,
            train=train,
            validation=validation,
            experiment=experiment,
            throughput=throughput,
        )
        expected_report = _evaluated_report(
            inputs=expected_inputs,
            metrics=metrics,
            gate_results=gate_results,
        )
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        _report_error(f"F0 metrics cannot be reconstructed: {exc}")
    if expected_report["status"] != "passed":
        _report_error("frozen evidence does not reproduce a passing F0 report")
    if raw != _encode_f0_report(expected_report):
        _report_error("F0 report differs from the fully reconstructed report")

    bindings_sha256 = _digest(
        {
            "profile": F0_AUTHORITY_BINDINGS_PROFILE,
            "bindings": bindings.as_dict(),
        }
    )
    return _ReconstructedF0(
        authority=FrozenF0Authority(
            report_sha256=hashlib.sha256(raw).hexdigest(),
            freeze_receipt_sha256=freeze_receipt_sha256,
            experiment_artifact_sha256=artifact_sha256,
            experiment_bindings_sha256=bindings_sha256,
            bindings=bindings,
            throughput_artifact_sha256=throughput.artifact_sha256,
            throughput_environment_sha256=throughput.environment_sha256,
            manifest=manifest,
            gates=gates,
            receipt=receipt,
            train=train,
            validation=validation,
            config=config,
            rollout_policy=rollout_policy,
        ),
        experiment=experiment,
        sealed_input=sealed_input,
        reported_throughput=throughput,
    )


def _verify_fresh_throughput(reconstructed: _ReconstructedF0) -> None:
    authority = reconstructed.authority
    bindings = authority.bindings
    try:
        throughput = run_learning_frontier_throughput(
            train_records=authority.train.records,
            sealed_input=reconstructed.sealed_input,
            config=authority.config,
            expected_bindings=bindings,
            run_spec=_F0_THROUGHPUT_RUN_SPEC,
        )
        if not _throughput_evidence_is_bound(
            throughput,
            bindings=bindings,
            train_records=authority.train.records,
            sealed_input=reconstructed.sealed_input,
            config=authority.config,
        ):
            _report_error("fresh F0 throughput evidence is not internally bound")
        if (
            throughput.environment_sha256
            != reconstructed.reported_throughput.environment_sha256
        ):
            _report_error(
                "fresh F0 throughput verification ran in a different environment"
            )
        metrics, gates = evaluate_metrics_and_gates(
            reconstructed.experiment.metric_records,
            authority.gates,
            throughput_evidence=throughput,
        )
        verification = _evaluated_report(
            inputs={},
            metrics=metrics,
            gate_results=gates,
        )
    except LearningFrontierInputError:
        raise
    except (
        OSError,
        KeyError,
        RuntimeError,
        TypeError,
        ValueError,
        OverflowError,
    ) as exc:
        _report_error(f"fresh F0 throughput verification is unavailable: {exc}")
    if verification["status"] != "passed":
        _report_error("fresh fixed-workload throughput does not pass frozen F0 gates")


def _evaluated_report(
    *,
    inputs: dict[str, object],
    metrics: dict[str, object],
    gate_results: dict[str, object],
) -> dict[str, object]:
    if set(metrics) != _METRIC_SECTIONS or any(
        type(value) is not dict for value in metrics.values()
    ):
        raise ValueError("F0 metric section census is not exact")
    if set(gate_results) != set(F0_GATE_NAMES) or any(
        type(value) is not dict for value in gate_results.values()
    ):
        raise ValueError("F0 gate census is not exact")
    statuses = {str(result["status"]) for result in gate_results.values()}
    if not statuses <= {"passed", "failed", "not_evaluated"}:
        raise ValueError("F0 gate status is unsupported")
    if statuses == {"passed"}:
        status = "passed"
    elif "not_evaluated" in statuses:
        status = "not_evaluated"
    else:
        status = "failed"
    return {
        "profile": REPORT_PROFILE,
        "status": status,
        "f0_passed": status == "passed",
        "reasons": _gate_reasons(gate_results),
        "inputs": inputs,
        "metrics": metrics,
        "gates": gate_results,
        "scope_limits": _scope_limits(),
    }


def _require_authority_types(
    *,
    manifest: DatasetManifest,
    gates: GateThresholdEvidence,
    receipt: FreezeReceipt,
    train: DatasetSplit,
    validation: DatasetSplit,
    config: ExperimentConfig,
    rollout_policy: FrozenRolloutPolicy,
) -> None:
    expected = (
        (manifest, DatasetManifest, "manifest"),
        (gates, GateThresholdEvidence, "gates"),
        (receipt, FreezeReceipt, "receipt"),
        (train, DatasetSplit, "train"),
        (validation, DatasetSplit, "validation"),
        (config, ExperimentConfig, "config"),
        (rollout_policy, FrozenRolloutPolicy, "rollout_policy"),
    )
    for value, value_type, label in expected:
        if type(value) is not value_type:
            raise TypeError(f"{label} must be a {value_type.__name__}")


def _require_split_binding(
    split: DatasetSplit,
    *,
    manifest: DatasetManifest,
    name: str,
) -> None:
    metadata = manifest.split(name)
    try:
        records = split.records
        raw_record_ids = tuple(row["record_id"] for row in records)
        if any(not isinstance(identity, str) for identity in raw_record_ids):
            _report_error(f"{name} split record_id must be text")
        record_ids = frozenset(raw_record_ids)
        apex = frozenset(row["group"]["apex"] for row in records)
        templates = frozenset(row["group"]["template"] for row in records)
        kind_counts: dict[str, int] = {}
        for row in records:
            kind = row["kind"]
            if not isinstance(kind, str):
                _report_error(f"{name} split kind must be text")
            kind_counts[kind] = kind_counts.get(kind, 0) + 1
        evidence_kind_counts = dict(split.evidence.record_kind_counts)
        evidence_identity_counts = dict(split.evidence.identity_counts)
    except (KeyError, TypeError, ValueError) as exc:
        _report_error(f"{name} split census is invalid: {exc}")
    if (
        split.evidence.metadata != metadata
        or len(records) != metadata.record_count
        or len(record_ids) != metadata.record_count
        or split.record_ids != record_ids
        or split.apex_identities != apex
        or split.template_identities != templates
        or len(evidence_kind_counts) != len(split.evidence.record_kind_counts)
        or evidence_kind_counts != kind_counts
        or len(evidence_identity_counts) != len(split.evidence.identity_counts)
        or evidence_identity_counts != {"apex": len(apex), "template": len(templates)}
    ):
        _report_error(f"{name} split differs from the frozen manifest")


def _verify_receipt_experiment_bindings(
    receipt: FreezeReceipt,
    *,
    bindings: ExperimentBindings,
    config: ExperimentConfig,
) -> None:
    config_sha256 = canonical_experiment_config_sha256(config)
    if (
        bindings.config_sha256 != config_sha256
        or receipt.experiment_code_sha256 != bindings.code_sha256
        or receipt.feature_schema_sha256 != bindings.feature_schema_sha256
    ):
        _report_error(
            "experiment config/code/schema or rollout code differs from the "
            "precommitted freeze receipt"
        )


def _verify_receipt_producer_precommit(
    receipt: FreezeReceipt,
    *,
    config: ExperimentConfig,
) -> None:
    expected = {
        "experiment_config_sha256": canonical_experiment_config_sha256(config),
        "experiment_code_sha256": _code_digest(),
        "feature_schema_sha256": _feature_schema_digest(),
        "rollout_code_sha256": rollout_code_sha256(),
    }
    changed = [
        field for field, digest in expected.items() if getattr(receipt, field) != digest
    ]
    if changed:
        raise LearningFrontierInputError(
            "freeze_receipt_digest_mismatch",
            "freeze receipt precommit differs: " + ", ".join(changed),
        )


def _decode_throughput_evidence(
    value: object,
    *,
    bindings: ExperimentBindings,
) -> ThroughputEvidence:
    payload = _object(value, label="F0 report throughput")
    _exact_fields(payload, _THROUGHPUT_FIELDS, label="F0 report throughput")
    if payload["profile"] != THROUGHPUT_EVIDENCE_PROFILE:
        _report_error("F0 throughput profile is unsupported")
    if payload["bindings"] != bindings.as_dict():
        _report_error("F0 throughput bindings differ from the experiment")

    spec_payload = _object(
        payload["run_spec"],
        label="F0 throughput run_spec",
    )
    _exact_fields(
        spec_payload,
        _THROUGHPUT_RUN_SPEC_FIELDS,
        label="F0 throughput run_spec",
    )
    if spec_payload["profile"] != THROUGHPUT_RUN_SPEC_PROFILE:
        _report_error("F0 throughput run-spec profile is unsupported")
    try:
        run_spec = ThroughputRunSpec(
            sample_count=_integer(
                spec_payload["sample_count"],
                label="throughput sample_count",
            ),
            repetitions=_integer(
                spec_payload["repetitions"],
                label="throughput repetitions",
            ),
            warmup_repetitions=_integer(
                spec_payload["warmup_repetitions"],
                label="throughput warmup_repetitions",
            ),
        )
    except ValueError as exc:
        _report_error(str(exc))
    if run_spec != _F0_THROUGHPUT_RUN_SPEC:
        _report_error("F0 throughput did not use the fixed run specification")

    environment = _object(
        payload["environment"],
        label="F0 throughput environment",
    )
    _exact_fields(
        environment,
        _THROUGHPUT_ENVIRONMENT_FIELDS,
        label="F0 throughput environment",
    )
    if environment["profile"] != THROUGHPUT_ENVIRONMENT_PROFILE:
        _report_error("F0 throughput environment profile is unsupported")
    for field in (
        "system",
        "release",
        "machine",
        "python_implementation",
        "python_version",
    ):
        if not isinstance(environment[field], str):
            _report_error(f"F0 throughput environment {field} must be text")
    _nonnegative_integer(
        environment["logical_cpu_count"],
        label="throughput logical_cpu_count",
    )

    raw_samples = payload["elapsed_ns_samples"]
    if not isinstance(raw_samples, list):
        _report_error("F0 throughput elapsed samples must be an array")
    samples = tuple(
        _positive_integer(sample, label="throughput elapsed sample")
        for sample in raw_samples
    )
    return ThroughputEvidence._from_measurement(
        bindings=bindings,
        sealed_input_sha256=_sha256_text(
            payload["sealed_input_sha256"],
            label="throughput sealed_input_sha256",
        ),
        workload_sha256=_sha256_text(
            payload["workload_sha256"],
            label="throughput workload_sha256",
        ),
        run_spec=run_spec,
        run_spec_sha256=_sha256_text(
            payload["run_spec_sha256"],
            label="throughput run_spec_sha256",
        ),
        environment=environment,  # type: ignore[arg-type]
        environment_sha256=_sha256_text(
            payload["environment_sha256"],
            label="throughput environment_sha256",
        ),
        candidate_count=_positive_integer(
            payload["candidate_count"],
            label="throughput candidate_count",
        ),
        operation_count_per_sample=_positive_integer(
            payload["operation_count_per_sample"],
            label="throughput operation_count_per_sample",
        ),
        elapsed_ns_samples=samples,
        artifact_sha256=_sha256_text(
            payload["artifact_sha256"],
            label="throughput artifact_sha256",
        ),
    )


def _read_authority_document(
    path: str | Path,
    *,
    label: str,
    maximum: int,
) -> bytes:
    target = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(target, flags)
    except OSError as exc:
        raise LearningFrontierInputError(
            "f0_authority_input_invalid",
            f"cannot open {label}: {exc}",
        ) from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > maximum:
            raise LearningFrontierInputError(
                "f0_authority_input_invalid",
                f"{label} must be a bounded regular file",
            )
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            raw = stream.read(maximum + 1)
            after = os.fstat(stream.fileno())
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    before_identity = (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )
    after_identity = (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    )
    if (
        not raw
        or len(raw) > maximum
        or len(raw) != before.st_size
        or before_identity != after_identity
    ):
        raise LearningFrontierInputError(
            "f0_authority_input_invalid",
            f"{label} changed while read or exceeds its byte bound",
        )
    return raw


def _canonical_receipt_bytes(receipt: FreezeReceipt) -> bytes:
    return _canonical_dataset_json(receipt.as_dict())


def _decode_canonical_f0_report(raw: bytes) -> dict[str, object]:
    if type(raw) is not bytes:
        raise TypeError("F0 report must be bytes")
    if not raw or len(raw) > MAX_F0_REPORT_BYTES:
        _report_error("F0 report is empty or exceeds its byte bound")
    try:
        text = raw.decode("ascii")
        payload = json.loads(
            text,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
        _check_json_depth_and_finite(payload)
    except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        _report_error(f"F0 report is not strict JSON: {exc}")
    if type(payload) is not dict:
        _report_error("F0 report must be an object")
    try:
        canonical = _encode_f0_report(payload)
    except (TypeError, ValueError, RecursionError) as exc:
        _report_error(f"F0 report cannot be canonically encoded: {exc}")
    if raw != canonical:
        _report_error("F0 report does not use its unique canonical encoding")
    return payload


def _encode_f0_report(payload: object) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=True,
            allow_nan=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("ascii")


def _unique_json_object(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON constant: {value}")


def _check_json_depth_and_finite(value: object) -> None:
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if depth > _MAX_JSON_DEPTH:
            raise ValueError("JSON nesting exceeds the F0 report depth bound")
        if isinstance(item, float) and not math.isfinite(item):
            raise ValueError("F0 report contains a non-finite number")
        if type(item) is dict:
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)


def _object(value: object, *, label: str) -> dict[str, object]:
    if type(value) is not dict:
        _report_error(f"{label} must be an object")
    return value


def _exact_fields(
    value: dict[str, object],
    expected: frozenset[str],
    *,
    label: str,
) -> None:
    if set(value) != expected:
        missing = sorted(expected - set(value))
        extra = sorted(set(value) - expected)
        _report_error(f"{label} fields differ: missing={missing}, extra={extra}")


def _integer(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        _report_error(f"{label} must be an integer")
    return value


def _nonnegative_integer(value: object, *, label: str) -> int:
    result = _integer(value, label=label)
    if result < 0:
        _report_error(f"{label} must be non-negative")
    return result


def _positive_integer(value: object, *, label: str) -> int:
    result = _integer(value, label=label)
    if result <= 0:
        _report_error(f"{label} must be positive")
    return result


def _sha256_text(value: object, *, label: str) -> str:
    if not _is_sha256(value):
        _report_error(f"{label} must be a lowercase SHA-256 digest")
    return value


def _report_error(message: str) -> None:
    raise LearningFrontierInputError("f0_report_invalid", message)


def _inputs(
    *,
    manifest: DatasetManifest | None,
    gates: GateThresholdEvidence | None,
    receipt: FreezeReceipt | None,
    train: DatasetSplit | None,
    validation: DatasetSplit | None,
    experiment: ExperimentResult | None,
    throughput: ThroughputEvidence | None,
) -> dict[str, object]:
    bindings = None if experiment is None else experiment.bindings
    return {
        "dataset_manifest": None if manifest is None else manifest.as_dict(),
        "loaded_splits": {
            "train": None if train is None else train.evidence.as_dict(),
            "validation": None if validation is None else validation.evidence.as_dict(),
            "frozen_test": "not_read_by_f0",
        },
        "gates": None if gates is None else gates.as_dict(),
        "freeze_receipt": None if receipt is None else receipt.as_dict(),
        "experiment": (
            None
            if experiment is None
            else {
                "status": experiment.status,
                "artifact_sha256": experiment.artifact_sha256,
                "bindings": None if bindings is None else bindings.as_dict(),
                "diagnostics": experiment.diagnostics,
            }
        ),
        "throughput": None if throughput is None else throughput.as_dict(),
    }


def _throughput_evidence_is_bound(
    evidence: ThroughputEvidence,
    *,
    bindings: ExperimentBindings,
    train_records: tuple[dict[str, object], ...],
    sealed_input: bytes,
    config: ExperimentConfig,
) -> bool:
    """Defend the report boundary even if an in-process runner is replaced."""

    if type(evidence) is not ThroughputEvidence:
        return False
    try:
        spec = _F0_THROUGHPUT_RUN_SPEC
        samples = evidence.elapsed_ns_samples
        if (
            evidence.bindings != bindings
            or evidence.run_spec != spec
            or evidence.sealed_input_sha256 != hashlib.sha256(sealed_input).hexdigest()
            or not _is_sha256(evidence.workload_sha256)
            or not _is_sha256(evidence.run_spec_sha256)
            or not _is_sha256(evidence.environment_sha256)
            or not _is_sha256(evidence.artifact_sha256)
            or isinstance(evidence.candidate_count, bool)
            or not isinstance(evidence.candidate_count, int)
            or evidence.candidate_count <= 0
            or evidence.operation_count_per_sample
            != evidence.candidate_count * spec.repetitions
            or len(samples) != spec.sample_count
            or any(
                isinstance(sample, bool) or not isinstance(sample, int) or sample <= 0
                for sample in samples
            )
        ):
            return False
        environment = dict(evidence.environment)
        if (
            len(environment) != len(evidence.environment)
            or set(environment) != _THROUGHPUT_ENVIRONMENT_FIELDS
            or environment.get("profile") != THROUGHPUT_ENVIRONMENT_PROFILE
            or any(
                not isinstance(environment.get(field), str)
                for field in (
                    "system",
                    "release",
                    "machine",
                    "python_implementation",
                    "python_version",
                )
            )
            or isinstance(environment.get("logical_cpu_count"), bool)
            or not isinstance(environment.get("logical_cpu_count"), int)
            or int(environment["logical_cpu_count"]) < 0
        ):
            return False
        if evidence.run_spec_sha256 != _digest(spec.as_dict()):
            return False
        if evidence.environment_sha256 != _digest(environment):
            return False
        workload = prepare_throughput_workload(
            train_records=train_records,
            sealed_input=sealed_input,
            config=config,
            expected_bindings=bindings,
        )
        if (
            workload.sealed_input_sha256 != evidence.sealed_input_sha256
            or workload.workload_sha256 != evidence.workload_sha256
            or workload.candidate_count != evidence.candidate_count
        ):
            return False
        workload.assert_frozen()
        payload = evidence.as_dict()
        artifact = payload.pop("artifact_sha256")
        return payload.get(
            "profile"
        ) == THROUGHPUT_EVIDENCE_PROFILE and artifact == _digest(payload)
    except (AttributeError, TypeError, ValueError, OverflowError, RecursionError):
        return False


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
    ).hexdigest()


def _is_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _unavailable(
    *,
    inputs: dict[str, object],
    reasons: list[dict[str, str]],
) -> dict[str, object]:
    return {
        "profile": REPORT_PROFILE,
        "status": "unavailable",
        "f0_passed": False,
        "reasons": reasons,
        "inputs": inputs,
        "metrics": {},
        "gates": {},
        "scope_limits": _scope_limits(),
    }


def _gate_reasons(gates: dict[str, object]) -> list[dict[str, str]]:
    reasons: list[dict[str, str]] = []
    for name, raw in gates.items():
        assert isinstance(raw, dict)
        status = raw["status"]
        if status == "failed":
            failed = ", ".join(str(item) for item in raw["failed_slices"])
            reasons.append(
                {
                    "code": "frozen_gate_failed",
                    "message": f"{name} failed for slices: {failed}",
                }
            )
        elif status == "not_evaluated":
            reasons.append(
                {
                    "code": "frozen_gate_not_evaluated",
                    "message": f"{name} lacks sufficient evaluable slice evidence",
                }
            )
    return reasons


def _scope_limits() -> list[str]:
    return [
        "F0 evaluates validation only; frozen-test bytes are not opened.",
        "Every prediction and replay outcome comes from the bound WP-01 producer.",
        (
            "Feature throughput is measured in-process from the bound gold-free "
            "validation workload with a fixed run specification."
        ),
        (
            "Authority reconstruction retimes that workload in the same declared "
            "environment; same-principal timing bytes are not externally signed."
        ),
        (
            "A valid freeze receipt proves content binding, not that thresholds "
            "were chosen before validation was inspected."
        ),
        "F0 is not Gate A-E rollout evidence and cannot activate learning.",
    ]


__all__ = [
    "F0_AUTHORITY_BINDINGS_PROFILE",
    "MAX_F0_REPORT_BYTES",
    "REPORT_PROFILE",
    "FrozenF0Authority",
    "build_f0_report",
    "decode_and_verify_f0_report",
]
