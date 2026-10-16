from __future__ import annotations

import inspect
import json
import os
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from benchmarks.g2.learning_frontier import report as report_module
from benchmarks.g2.learning_frontier.dataset import (
    F0_GATE_NAMES,
    DatasetManifest,
    DatasetSplit,
    FreezeReceipt,
    GateThresholdEvidence,
    LearningFrontierInputError,
    _canonical_json,
    load_dataset_manifest,
    load_dataset_split,
    load_freeze_receipt,
    load_gate_thresholds,
)
from benchmarks.g2.learning_frontier.experiment import (
    ExperimentBindings,
    ExperimentConfig,
    ExperimentResult,
    experiment_config_to_json,
    run_learning_frontier_experiment,
)
from benchmarks.g2.learning_frontier.experiment_records import (
    _partition_sealed_records as partition_sealed_records,
)
from benchmarks.g2.learning_frontier.freeze import freeze_learning_frontier_inputs
from benchmarks.g2.learning_frontier.metrics import (
    evaluate_metrics_and_gates,
)
from benchmarks.g2.learning_frontier.report import (
    FrozenF0Authority,
    build_f0_report,
    decode_and_verify_f0_report,
)
from benchmarks.g2.learning_frontier.rollout_catalog import (
    FrozenRolloutPolicy,
    encode_rollout_policy_json,
)
from benchmarks.g2.learning_frontier.throughput import (
    ThroughputEvidence,
    ThroughputRunSpec,
    run_learning_frontier_throughput,
)
from tests.unit.g2_benchmarks.test_learning_frontier_rollout import _policy
from tests.unit.g2_benchmarks.test_learning_frontier_freeze import _write_inputs
from tests.unit.g2_benchmarks.test_learning_frontier_experiment import (
    _common,
    _complete_inputs,
    _config,
    _document,
    _labels,
    _encode_jsonl,
)


def test_f0_reruns_and_times_bound_validation_without_touching_frozen_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness()
    calls = harness.install(monkeypatch)
    frozen_paths = {
        Path(harness.manifest.path).parent / harness.manifest.split("frozen_test").path,
        harness.receipt.snapshot_root / "frozen_test.jsonl",
    }
    original_stat = Path.stat
    original_open = Path.open
    original_read_bytes = Path.read_bytes
    original_os_open = os.open

    def guarded_stat(path: Path, *args: object, **kwargs: object) -> object:
        if path in frozen_paths:
            raise AssertionError("F0 statted frozen-test")
        return original_stat(path, *args, **kwargs)

    def guarded_read_bytes(path: Path) -> bytes:
        if path in frozen_paths:
            raise AssertionError("F0 read frozen-test")
        return original_read_bytes(path)

    def guarded_open(
        path: Path,
        *args: object,
        **kwargs: object,
    ) -> object:
        if path in frozen_paths:
            raise AssertionError("F0 opened frozen-test")
        return original_open(path, *args, **kwargs)

    def guarded_os_open(path, *args, **kwargs):
        if Path(path) in frozen_paths:
            raise AssertionError("F0 opened frozen-test bytes with os.open")
        return original_os_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", guarded_stat)
    monkeypatch.setattr(Path, "open", guarded_open)
    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    monkeypatch.setattr(os, "open", guarded_os_open)

    result = build_f0_report(
        dataset_manifest="manifest.json",
        gate_thresholds="gates.json",
        freeze_receipt="receipt.json",
        config=harness.config,
        rollout_policy=harness.policy,
    )

    assert result["status"] == "passed"
    assert result["f0_passed"] is True
    assert calls == {
        "loaded_splits": ["train", "validation"],
        "experiment_runs": 1,
        "partitions": 1,
        "throughput_runs": 1,
        "metric_evaluations": 1,
    }
    inputs = result["inputs"]
    assert inputs["loaded_splits"]["frozen_test"] == "not_read_by_f0"
    assert inputs["throughput"] == harness.throughput.as_dict()
    assert set(inspect.signature(build_f0_report).parameters) == {
        "dataset_manifest",
        "gate_thresholds",
        "freeze_receipt",
        "config",
        "rollout_policy",
    }


@pytest.mark.parametrize(
    "tamper",
    [
        "bindings", "bindings-bool", "run_spec", "workload",
        "workload-number-type", "sealed-input-number-type", "environment", "samples",
    ],
)
def test_f0_rejects_tampered_throughput_binding(
    monkeypatch: pytest.MonkeyPatch,
    tamper: str,
) -> None:
    harness = _Harness()
    evidence = harness.throughput
    if tamper == "bindings":
        model = deepcopy(harness.bindings.model_snapshot)
        model["page_direct"]["sample_count"] += 1
        evidence = _reissue_throughput(
            evidence, bindings=replace(harness.bindings, model_snapshot=model)
        )
    elif tamper == "bindings-bool":
        config = deepcopy(harness.bindings.config_snapshot)
        config["model"]["beta"] = True
        evidence = _reissue_throughput(
            evidence, bindings=replace(harness.bindings, config_snapshot=config)
        )
    elif tamper == "run_spec":
        evidence = _reissue_throughput(
            evidence, run_spec=ThroughputRunSpec(
                sample_count=1,
                repetitions=1,
                warmup_repetitions=0,
            ),
        )
    elif tamper == "workload":
        workload = deepcopy(evidence.workload_snapshot)
        workload["records"][0]["document"] += "changed workload"
        evidence = _reissue_throughput(evidence, workload_snapshot=workload)
    elif tamper == "workload-number-type":
        workload = deepcopy(evidence.workload_snapshot)
        link = workload["records"][0]["candidate_links"][0]
        link["source_direct_score"] = float(link["source_direct_score"])
        evidence = _reissue_throughput(evidence, workload_snapshot=workload)
    elif tamper == "sealed-input-number-type":
        rows = deepcopy(evidence.sealed_input_snapshot)
        workload = next(row for row in rows if row["kind"] == "feature_throughput")
        link = workload["candidate_links"][0]
        link["source_direct_score"] = float(link["source_direct_score"])
        evidence = _reissue_throughput(evidence, sealed_input_snapshot=rows)
    elif tamper == "environment":
        evidence = _reissue_throughput(
            evidence,
            environment={
                "profile": dict(evidence.environment)["profile"],
                "system": "forged",
            },
        )
    else:
        evidence = _reissue_throughput(
            evidence, samples=(0,) * evidence.run_spec.sample_count
        )
    harness.install(monkeypatch, throughput=evidence)

    result = build_f0_report(
        dataset_manifest="manifest.json",
        gate_thresholds="gates.json",
        freeze_receipt="receipt.json",
        config=harness.config,
        rollout_policy=harness.policy,
    )

    assert result["status"] == "unavailable"
    assert result["f0_passed"] is False
    assert result["reasons"] == [
        {
            "code": "throughput_evidence_binding_mismatch",
            "message": (
                "in-process throughput evidence does not match the fixed run, "
                "workload, environment, experiment, or model bindings"
            ),
        }
    ]
    assert result["metrics"] == {}
    assert result["gates"] == {}


def test_missing_throughput_workload_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness()
    harness.install(monkeypatch, throughput_error=ValueError("no workload"))

    result = build_f0_report(
        dataset_manifest="manifest.json",
        gate_thresholds="gates.json",
        freeze_receipt="receipt.json",
        config=harness.config,
        rollout_policy=harness.policy,
    )

    assert result["status"] == "unavailable"
    assert result["reasons"] == [
        {
            "code": "throughput_measurement_unavailable",
            "message": "no workload",
        }
    ]


@pytest.mark.parametrize("missing", ("metric", "gate"))
def test_f0_rejects_incomplete_evaluation_census(
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
) -> None:
    harness = _Harness()
    harness.install(monkeypatch)

    def incomplete(
        *_args: object, **_kwargs: object
    ) -> tuple[dict[str, object], dict[str, object]]:
        metrics = {name: {} for name in report_module._METRIC_SECTIONS}
        gates = {
            name: {
                "status": "passed",
                "failed_slices": [],
                "slices": {"overall": {"status": "passed"}},
            }
            for name in F0_GATE_NAMES
        }
        if missing == "metric":
            metrics.pop("page")
        else:
            gates.pop(F0_GATE_NAMES[0])
        return metrics, gates

    monkeypatch.setattr(report_module, "evaluate_metrics_and_gates", incomplete)
    result = build_f0_report(
        dataset_manifest="manifest.json",
        gate_thresholds="gates.json",
        freeze_receipt="receipt.json",
        config=harness.config,
        rollout_policy=harness.policy,
    )

    assert result["status"] == "unavailable"
    assert result["f0_passed"] is False
    assert result["reasons"][0]["code"] == "experiment_metric_records_invalid"


@pytest.mark.parametrize(
    "field",
    (
        "experiment_config_snapshot",
        "rollout_policy_snapshot",
        "feature_schema_snapshot",
        "dataset_manifest_snapshot",
        "gate_thresholds_snapshot",
    ),
)
def test_f0_rejects_every_precommit_drift_before_reading_splits(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    harness = _Harness()
    calls = harness.install(monkeypatch)
    changed = replace(harness.receipt, **{field: {"changed": True}})
    monkeypatch.setattr(report_module, "load_freeze_receipt", lambda _path: changed)

    result = build_f0_report(
        dataset_manifest="manifest.json",
        gate_thresholds="gates.json",
        freeze_receipt="receipt.json",
        config=harness.config,
        rollout_policy=harness.policy,
    )

    assert result["status"] == "unavailable"
    assert result["f0_passed"] is False
    assert result["reasons"][0]["code"] == "freeze_receipt_mismatch"
    assert calls["loaded_splits"] == []


def test_f0_rejects_changed_source_copy_before_reading_splits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness()
    calls = harness.install(monkeypatch)
    source_path = harness.receipt.snapshot_root / "source.json"
    source = json.loads(source_path.read_bytes())
    source["files"][0]["content"] += "\n# altered frozen source\n"
    source_path.write_bytes(_canonical_json(source))

    result = build_f0_report(
        dataset_manifest="manifest.json", gate_thresholds="gates.json",
        freeze_receipt="receipt.json", config=harness.config, rollout_policy=harness.policy,
    )

    assert result["status"] == "unavailable"
    assert result["reasons"][0]["code"] == "rollout_source_mismatch"
    assert calls["loaded_splits"] == []


def test_f0_rejects_boolean_substitution_in_receipt_config_before_split_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness()
    calls = harness.install(monkeypatch)
    config = deepcopy(harness.receipt.experiment_config_snapshot)
    config["model"]["beta"] = True
    receipt = replace(harness.receipt, experiment_config_snapshot=config)
    monkeypatch.setattr(report_module, "load_freeze_receipt", lambda _path: receipt)

    result = build_f0_report(
        dataset_manifest="manifest.json", gate_thresholds="gates.json",
        freeze_receipt="receipt.json", config=harness.config, rollout_policy=harness.policy,
    )

    assert result["status"] == "unavailable"
    assert result["reasons"][0]["code"] == "freeze_receipt_mismatch"
    assert calls["loaded_splits"] == []


@pytest.fixture(scope="module")
def frozen_authority() -> _FrozenAuthorityFixture:
    return _frozen_authority_fixture()


def test_path_only_f0_authority_loads_no_frozen_test_and_retimes(
    frozen_authority: _FrozenAuthorityFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _install_path_authority(monkeypatch, frozen_authority)

    authority = decode_and_verify_f0_report(
        f0_report_path="f0-report.json",
        dataset_manifest_path="manifest.json",
        gate_thresholds_path="gates.json",
        freeze_receipt_path="receipt.json",
        experiment_config_path="config.json",
        rollout_policy_path="policy.json",
    )

    assert authority.report_snapshot == json.loads(frozen_authority.raw)
    assert authority.manifest is frozen_authority.manifest
    assert authority.rollout_policy.as_dict() == frozen_authority.policy.as_dict()
    assert calls == {"splits": ["train", "validation"], "fresh_timing": 1}
    assert set(inspect.signature(decode_and_verify_f0_report).parameters) == {
        "f0_report_path",
        "dataset_manifest_path",
        "gate_thresholds_path",
        "freeze_receipt_path",
        "experiment_config_path",
        "rollout_policy_path",
    }


def test_path_only_f0_authority_rejects_policy_drift_before_split_read(
    frozen_authority: _FrozenAuthorityFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    receipt = replace(
        frozen_authority.receipt,
        rollout_policy_snapshot={"changed": True},
    )
    calls = _install_path_authority(
        monkeypatch,
        frozen_authority,
        receipt=receipt,
    )

    with pytest.raises(LearningFrontierInputError) as captured:
        decode_and_verify_f0_report(
            f0_report_path="f0-report.json",
            dataset_manifest_path="manifest.json",
            gate_thresholds_path="gates.json",
            freeze_receipt_path="receipt.json",
            experiment_config_path="config.json",
            rollout_policy_path="policy.json",
        )

    assert captured.value.code == "freeze_receipt_mismatch"
    assert calls == {"splits": [], "fresh_timing": 0}


def test_path_only_f0_authority_retimes_forged_reported_samples(
    frozen_authority: _FrozenAuthorityFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forged = _reissue_throughput(
        frozen_authority.throughput,
        samples=(1,) * frozen_authority.throughput.run_spec.sample_count,
    )
    metrics, gates = evaluate_metrics_and_gates(
        frozen_authority.experiment.metric_records,
        frozen_authority.gates,
        throughput_evidence=forged,
    )
    report = report_module._evaluated_report(
        inputs=report_module._inputs(
            manifest=frozen_authority.manifest,
            gates=frozen_authority.gates,
            receipt=frozen_authority.receipt,
            train=frozen_authority.train,
            validation=frozen_authority.validation,
            experiment=frozen_authority.experiment,
            throughput=forged,
        ),
        metrics=metrics,
        gate_results=gates,
    )
    assert report["status"] == "passed"
    slow = _reissue_throughput(
        frozen_authority.throughput,
        samples=(10**30,) * frozen_authority.throughput.run_spec.sample_count,
    )
    calls = _install_path_authority(
        monkeypatch,
        frozen_authority,
        report_raw=report_module._encode_f0_report(report),
        verification_throughput=slow,
    )

    with pytest.raises(LearningFrontierInputError) as captured:
        decode_and_verify_f0_report(
            f0_report_path="f0-report.json",
            dataset_manifest_path="manifest.json",
            gate_thresholds_path="gates.json",
            freeze_receipt_path="receipt.json",
            experiment_config_path="config.json",
            rollout_policy_path="policy.json",
        )

    assert captured.value.code == "f0_report_invalid"
    assert "fresh fixed-workload throughput" in str(captured.value)
    assert calls == {"splits": ["train", "validation"], "fresh_timing": 1}


def test_strict_f0_decoder_reconstructs_typed_authority(
    frozen_authority: _FrozenAuthorityFixture,
) -> None:
    authority = _decode(frozen_authority, frozen_authority.raw)

    assert type(authority) is FrozenF0Authority
    assert authority.report_snapshot == json.loads(frozen_authority.raw)
    assert authority.bindings == frozen_authority.experiment.bindings
    assert authority.throughput.as_dict() == frozen_authority.throughput.as_dict()
    assert authority.rollout_policy == frozen_authority.policy


@pytest.mark.parametrize(
    "malformed",
    (
        b'{"profile":"first","profile":"second"}\n',
        b'{"number":NaN}\n',
        b'{"number":1e999}\n',
        b"[" * 65 + b"0" + b"]" * 65,
    ),
)
def test_strict_f0_decoder_rejects_duplicate_nonfinite_and_deep_json(
    frozen_authority: _FrozenAuthorityFixture,
    malformed: bytes,
) -> None:
    with pytest.raises(LearningFrontierInputError) as captured:
        _decode(frozen_authority, malformed)

    assert captured.value.code == "f0_report_invalid"


def test_strict_f0_decoder_rejects_noncanonical_and_oversized_bytes(
    frozen_authority: _FrozenAuthorityFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(LearningFrontierInputError) as noncanonical:
        _decode(frozen_authority, frozen_authority.raw + b" ")
    assert noncanonical.value.code == "f0_report_invalid"

    monkeypatch.setattr(
        report_module,
        "MAX_F0_REPORT_BYTES",
        len(frozen_authority.raw) - 1,
    )
    with pytest.raises(LearningFrontierInputError) as oversized:
        _decode(frozen_authority, frozen_authority.raw)
    assert oversized.value.code == "f0_report_invalid"


@pytest.mark.parametrize(
    "tamper",
    ("root-extra", "status", "experiment", "throughput", "gate"),
)
def test_strict_f0_decoder_rejects_report_fact_tampering(
    frozen_authority: _FrozenAuthorityFixture,
    tamper: str,
) -> None:
    payload = json.loads(frozen_authority.raw)
    if tamper == "root-extra":
        payload["attacker"] = True
    elif tamper == "status":
        payload["f0_passed"] = False
    elif tamper == "experiment":
        payload["inputs"]["experiment"]["diagnostics"]["strict_train_then_validation"] = False
    elif tamper == "throughput":
        payload["inputs"]["throughput"]["elapsed_ns_samples"][0] = 0
    else:
        name = next(iter(payload["gates"]))
        payload["gates"][name]["status"] = "failed"

    with pytest.raises(LearningFrontierInputError) as captured:
        _decode(frozen_authority, report_module._encode_f0_report(payload))

    assert captured.value.code == "f0_report_invalid"


def test_strict_f0_decoder_recomputes_throughput_workload_binding(
    frozen_authority: _FrozenAuthorityFixture,
) -> None:
    payload = json.loads(frozen_authority.raw)
    throughput = payload["inputs"]["throughput"]
    throughput["workload_snapshot"]["records"][0]["document"] += "changed workload"

    with pytest.raises(LearningFrontierInputError) as captured:
        _decode(frozen_authority, report_module._encode_f0_report(payload))

    assert captured.value.code == "f0_report_invalid"
    assert "not internally bound" in str(captured.value)


def test_strict_f0_decoder_recomputes_typed_split_census(
    frozen_authority: _FrozenAuthorityFixture,
) -> None:
    forged_train = replace(
        frozen_authority.train,
        record_ids=frozenset({"forged-record"}),
    )

    with pytest.raises(LearningFrontierInputError) as captured:
        report_module._decode_and_verify_f0_report_content(
            frozen_authority.raw,
            manifest=frozen_authority.manifest,
            gates=frozen_authority.gates,
            receipt=frozen_authority.receipt,
            train=forged_train,
            validation=frozen_authority.validation,
            config=frozen_authority.config,
            rollout_policy=frozen_authority.policy,
        )

    assert captured.value.code == "f0_report_invalid"
    assert "train split differs" in str(captured.value)


@pytest.mark.parametrize(
    "field",
    (
        "experiment_config_snapshot",
        "rollout_policy_snapshot",
        "feature_schema_snapshot",
        "dataset_manifest_snapshot",
        "gate_thresholds_snapshot",
    ),
)
def test_strict_f0_decoder_rejects_receipt_precommit_drift(
    frozen_authority: _FrozenAuthorityFixture,
    field: str,
) -> None:
    changed = replace(frozen_authority.receipt, **{field: {"changed": True}})

    with pytest.raises(LearningFrontierInputError) as captured:
        report_module._decode_and_verify_f0_report_content(
            frozen_authority.raw,
            manifest=frozen_authority.manifest,
            gates=frozen_authority.gates,
            receipt=changed,
            train=frozen_authority.train,
            validation=frozen_authority.validation,
            config=frozen_authority.config,
            rollout_policy=frozen_authority.policy,
        )

    assert captured.value.code in {
        "f0_report_invalid",
        "freeze_receipt_mismatch",
    }



class _Harness:
    """Real frozen values with counters around the F0 orchestration calls."""

    def __init__(self) -> None:
        self._authority = _frozen_authority_fixture()
        self.config = self._authority.config
        self.manifest = self._authority.manifest
        self.gates = self._authority.gates
        self.policy = self._authority.policy
        self.receipt = self._authority.receipt
        self.train = self._authority.train
        self.validation = self._authority.validation
        self.experiment = self._authority.experiment
        assert self.experiment.bindings is not None
        self.bindings = self.experiment.bindings
        self.sealed_input, _gold = partition_sealed_records(self.validation.records)
        self.throughput = self._authority.throughput

    def install(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        throughput: ThroughputEvidence | None = None,
        throughput_error: Exception | None = None,
    ) -> dict[str, object]:
        calls: dict[str, object] = {
            "loaded_splits": [],
            "experiment_runs": 0,
            "partitions": 0,
            "throughput_runs": 0,
            "metric_evaluations": 0,
        }
        monkeypatch.setattr(report_module, "load_dataset_manifest", lambda _path: self.manifest)
        monkeypatch.setattr(report_module, "load_gate_thresholds", lambda _path: self.gates)
        monkeypatch.setattr(report_module, "load_freeze_receipt", lambda _path: self.receipt)

        def load_split(
            manifest: DatasetManifest, name: str, *, receipt: FreezeReceipt
        ) -> DatasetSplit:
            assert manifest is self.manifest
            assert receipt is self.receipt
            calls["loaded_splits"].append(name)
            if name == "train":
                return self.train
            if name == "validation":
                return self.validation
            raise AssertionError("F0 requested frozen-test")

        def run_experiment(**kwargs: object) -> ExperimentResult:
            assert kwargs == {
                "train_records": self.train.records,
                "validation_records": self.validation.records,
                "config": self.config,
            }
            calls["experiment_runs"] += 1
            return self.experiment

        def partition(records: object) -> tuple[bytes, bytes]:
            assert records == self.validation.records
            calls["partitions"] += 1
            return self.sealed_input, b"gold-never-used-by-throughput\n"

        def run_throughput(**kwargs: object) -> ThroughputEvidence:
            assert kwargs == {
                "train_records": self.train.records,
                "sealed_input": self.sealed_input,
                "config": self.config,
                "expected_bindings": self.bindings,
                "run_spec": ThroughputRunSpec(),
            }
            calls["throughput_runs"] += 1
            if throughput_error is not None:
                raise throughput_error
            return throughput or self.throughput

        def evaluate(*args: object, **kwargs: object):
            assert args == (self.experiment.metric_records, self.gates)
            assert kwargs == {"throughput_evidence": throughput or self.throughput}
            calls["metric_evaluations"] += 1
            return evaluate_metrics_and_gates(*args, **kwargs)

        monkeypatch.setattr(report_module, "load_dataset_split", load_split)
        monkeypatch.setattr(report_module, "run_learning_frontier_experiment", run_experiment)
        monkeypatch.setattr(report_module, "_partition_sealed_records", partition)
        monkeypatch.setattr(report_module, "run_learning_frontier_throughput", run_throughput)
        monkeypatch.setattr(report_module, "evaluate_metrics_and_gates", evaluate)
        return calls


@dataclass(frozen=True, slots=True)
class _FrozenAuthorityFixture:
    workspace: TemporaryDirectory
    raw: bytes
    manifest: DatasetManifest
    gates: GateThresholdEvidence
    receipt: FreezeReceipt
    train: DatasetSplit
    validation: DatasetSplit
    config: ExperimentConfig
    policy: FrozenRolloutPolicy
    experiment: ExperimentResult
    throughput: ThroughputEvidence


def _frozen_authority_fixture() -> _FrozenAuthorityFixture:
    workspace = TemporaryDirectory(prefix="aichiver-f0-authority-test-")
    root = Path(workspace.name)
    paths = _write_inputs(root)
    train_records, original_validation = _complete_inputs()
    validation_records = list(deepcopy(original_validation))
    positive = next(row for row in validation_records if row["kind"] == "page")
    positive["noisy"] = True
    positive["group"]["page_length"] = "short"
    negative = {
        **_common("validation-page-negative", "2026-02-01T00:00:01Z"),
        "kind": "page",
        "document": _document(positive=False),
        "noisy": True,
        "label_observations": _labels("irrelevant", record_id=2),
    }
    negative["group"]["page_length"] = "short"
    validation_records.append(negative)
    config = _config()
    policy = _policy()
    paths["experiment_config_path"].write_text(experiment_config_to_json(config), encoding="ascii")
    paths["rollout_policy_path"].write_bytes(encode_rollout_policy_json(policy))
    manifest_payload = json.loads(paths["dataset_manifest_path"].read_bytes())
    for name, records in (("train", train_records), ("validation", tuple(validation_records))):
        (root / (name + ".jsonl")).write_bytes(_encode_jsonl(list(records)))
        manifest_payload["splits"][name]["record_count"] = len(records)
    paths["dataset_manifest_path"].write_text(json.dumps(manifest_payload, sort_keys=True), encoding="utf-8")
    gates_payload = json.loads(paths["gate_thresholds_path"].read_bytes())
    gates_payload["dataset_manifest_snapshot"] = manifest_payload
    gates_payload["minimum_slice_sizes"] = {
        name: 2 if name == "page_strong_auprc_min" else 1 for name in F0_GATE_NAMES
    }
    gates_payload["thresholds"] = {
        "page_strong_auprc_min": 0.0,
        "link_direct_ndcg_at_k_lift_min": -1.0,
        "one_hop_exact_sample_count_min": 1,
        "weak_expansion_error_delta_max": 1.0,
        "admission_high_value_recall_min": 0.0,
        "urgency_never_attempted_starvation_rate_max": 1.0,
        "urgency_unreachable_threshold_round_rate_max": 1.0,
        "feature_candidates_per_second_min": 0.000001,
    }
    paths["gate_thresholds_path"].write_text(json.dumps(gates_payload, sort_keys=True), encoding="utf-8")
    receipt_path = root / "receipt.json"
    freeze_learning_frontier_inputs(**paths, receipt_path=receipt_path)
    manifest = load_dataset_manifest(paths["dataset_manifest_path"])
    gates = load_gate_thresholds(paths["gate_thresholds_path"])
    receipt = load_freeze_receipt(receipt_path)
    train = load_dataset_split(manifest, "train", receipt=receipt)
    validation = load_dataset_split(manifest, "validation", receipt=receipt)
    experiment = run_learning_frontier_experiment(
        train_records=train.records, validation_records=validation.records, config=config
    )
    assert experiment.status == "complete", experiment.reasons
    assert experiment.bindings is not None
    sealed_input, _gold = partition_sealed_records(validation.records)
    throughput = run_learning_frontier_throughput(
        train_records=train.records, sealed_input=sealed_input, config=config,
        expected_bindings=experiment.bindings, run_spec=ThroughputRunSpec(),
    )
    metrics, gate_results = evaluate_metrics_and_gates(
        experiment.metric_records, gates, throughput_evidence=throughput,
    )
    report = report_module._evaluated_report(
        inputs=report_module._inputs(
            manifest=manifest, gates=gates, receipt=receipt,
            train=train, validation=validation, experiment=experiment, throughput=throughput,
        ),
        metrics=metrics, gate_results=gate_results,
    )
    assert report["status"] == "passed", report["reasons"]
    return _FrozenAuthorityFixture(
        workspace=workspace,
        raw=report_module._encode_f0_report(report),
        manifest=manifest, gates=gates, receipt=receipt, train=train, validation=validation,
        config=config, policy=policy, experiment=experiment, throughput=throughput,
    )


def _decode(fixture: _FrozenAuthorityFixture, raw: bytes) -> FrozenF0Authority:
    reconstructed = report_module._decode_and_verify_f0_report_content(
        raw, manifest=fixture.manifest, gates=fixture.gates, receipt=fixture.receipt,
        train=fixture.train, validation=fixture.validation, config=fixture.config,
        rollout_policy=fixture.policy,
    )
    return reconstructed.authority


def _install_path_authority(
    monkeypatch: pytest.MonkeyPatch,
    fixture: _FrozenAuthorityFixture,
    *,
    receipt: FreezeReceipt | None = None,
    report_raw: bytes | None = None,
    verification_throughput: ThroughputEvidence | None = None,
) -> dict[str, object]:
    fixed_receipt = receipt or fixture.receipt
    documents = {
        "freeze receipt": report_module._canonical_receipt_bytes(fixed_receipt),
        "experiment config": experiment_config_to_json(fixture.config).encode("ascii"),
        "rollout policy": encode_rollout_policy_json(fixture.policy),
        "F0 report": report_raw or fixture.raw,
    }
    calls: dict[str, object] = {"splits": [], "fresh_timing": 0}
    monkeypatch.setattr(report_module, "load_dataset_manifest", lambda _path: fixture.manifest)
    monkeypatch.setattr(report_module, "load_gate_thresholds", lambda _path: fixture.gates)
    monkeypatch.setattr(
        report_module, "_load_freeze_receipt_with_raw",
        lambda _path: (documents["freeze receipt"], fixed_receipt),
    )
    monkeypatch.setattr(
        report_module, "_read_authority_document",
        lambda _path, *, label, maximum: documents[label],
    )

    def load_split(
        manifest: DatasetManifest, name: str, *, receipt: FreezeReceipt
    ) -> DatasetSplit:
        assert manifest is fixture.manifest
        assert receipt is fixed_receipt
        calls["splits"].append(name)
        if name == "train":
            return fixture.train
        if name == "validation":
            return fixture.validation
        raise AssertionError("path-only F0 opened frozen-test")

    def run_throughput(**kwargs: object) -> ThroughputEvidence:
        assert kwargs == {
            "train_records": fixture.train.records,
            "sealed_input": partition_sealed_records(fixture.validation.records)[0],
            "config": fixture.config,
            "expected_bindings": fixture.experiment.bindings,
            "run_spec": ThroughputRunSpec(),
        }
        calls["fresh_timing"] += 1
        return verification_throughput or fixture.throughput

    monkeypatch.setattr(report_module, "load_dataset_split", load_split)
    monkeypatch.setattr(report_module, "run_learning_frontier_throughput", run_throughput)
    return calls


def _reissue_throughput(
    evidence: ThroughputEvidence,
    *,
    bindings: ExperimentBindings | None = None,
    sealed_input_snapshot: tuple[dict[str, object], ...] | None = None,
    workload_snapshot: dict[str, object] | None = None,
    run_spec: ThroughputRunSpec | None = None,
    environment: dict[str, str | int] | None = None,
    samples: tuple[int, ...] | None = None,
) -> ThroughputEvidence:
    spec = run_spec or evidence.run_spec
    return ThroughputEvidence._from_measurement(
        bindings=evidence.bindings if bindings is None else bindings,
        sealed_input_snapshot=(evidence.sealed_input_snapshot if sealed_input_snapshot is None else sealed_input_snapshot),
        workload_snapshot=evidence.workload_snapshot if workload_snapshot is None else workload_snapshot,
        run_spec=spec,
        environment=dict(evidence.environment) if environment is None else environment,
        candidate_count=evidence.candidate_count,
        operation_count_per_sample=evidence.candidate_count * spec.repetitions,
        elapsed_ns_samples=evidence.elapsed_ns_samples if samples is None else samples,
    )
