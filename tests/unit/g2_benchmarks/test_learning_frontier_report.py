from __future__ import annotations

import hashlib
import inspect
import json
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from benchmarks.g2.learning_frontier import report as report_module
from benchmarks.g2.learning_frontier.dataset import (
    F0_GATE_NAMES,
    REQUIRED_GROUPING_FIELDS,
    DatasetManifest,
    DatasetSplit,
    FreezeReceipt,
    GateThresholdEvidence,
    LearningFrontierInputError,
    SplitEvidence,
    SplitMetadata,
)
from benchmarks.g2.learning_frontier.experiment import (
    ExperimentBindings,
    ExperimentConfig,
    ExperimentResult,
    canonical_experiment_config_sha256,
    experiment_config_to_json,
    prepare_throughput_workload,
    run_learning_frontier_experiment,
)
from benchmarks.g2.learning_frontier.experiment_records import (
    _partition_sealed_records as partition_sealed_records,
)
from benchmarks.g2.learning_frontier.experiment_artifacts import (
    _code_digest,
    _feature_schema_digest,
)
from benchmarks.g2.learning_frontier.metrics import (
    evaluate_metrics_and_gates,
)
from benchmarks.g2.learning_frontier.report import (
    F0_AUTHORITY_BINDINGS_PROFILE,
    FrozenF0Authority,
    build_f0_report,
    decode_and_verify_f0_report,
)
from benchmarks.g2.learning_frontier.rollout_conformance import (
    rollout_code_sha256,
)
from benchmarks.g2.learning_frontier.rollout_catalog import (
    FrozenRolloutPolicy,
    encode_rollout_policy_json,
)
from benchmarks.g2.learning_frontier.throughput import (
    THROUGHPUT_ENVIRONMENT_PROFILE,
    THROUGHPUT_EVIDENCE_PROFILE,
    ThroughputEvidence,
    ThroughputRunSpec,
)
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.discovery.policy import load_topic_learning_policy
from tests.unit.g2_benchmarks.test_learning_frontier_rollout import _policy
from tests.unit.g2_benchmarks.test_learning_frontier_experiment import (
    _common,
    _complete_inputs,
    _config,
    _document,
    _labels,
)


def test_f0_reruns_and_times_bound_validation_without_touching_frozen_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness()
    calls = harness.install(monkeypatch)
    frozen_path = Path(harness.manifest.split("frozen_test").path)
    original_stat = Path.stat
    original_open = Path.open
    original_read_bytes = Path.read_bytes

    def guarded_stat(path: Path, *args: object, **kwargs: object) -> object:
        if path == frozen_path:
            raise AssertionError("F0 statted frozen-test")
        return original_stat(path, *args, **kwargs)

    def guarded_read_bytes(path: Path) -> bytes:
        if path == frozen_path:
            raise AssertionError("F0 read frozen-test")
        return original_read_bytes(path)

    def guarded_open(
        path: Path,
        *args: object,
        **kwargs: object,
    ) -> object:
        if path == frozen_path:
            raise AssertionError("F0 opened frozen-test")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", guarded_stat)
    monkeypatch.setattr(Path, "open", guarded_open)
    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)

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
    ["bindings", "run_spec", "workload", "environment", "artifact"],
)
def test_f0_rejects_tampered_throughput_binding(
    monkeypatch: pytest.MonkeyPatch,
    tamper: str,
) -> None:
    harness = _Harness()
    evidence = harness.throughput
    if tamper == "bindings":
        evidence = _throughput(
            _bindings(code_sha256="f" * 64),
            harness.sealed_input,
        )
    elif tamper == "run_spec":
        evidence = _throughput(
            harness.bindings,
            harness.sealed_input,
            spec=ThroughputRunSpec(
                sample_count=1,
                repetitions=1,
                warmup_repetitions=0,
            ),
        )
    elif tamper == "workload":
        evidence = _reissue_throughput(evidence, workload_sha256="f" * 64)
    elif tamper == "environment":
        evidence = _reissue_throughput(
            evidence,
            environment={
                "profile": THROUGHPUT_ENVIRONMENT_PROFILE,
                "system": "forged",
            },
        )
    else:
        object.__setattr__(evidence, "artifact_sha256", "f" * 64)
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
        "experiment_config_sha256",
        "rollout_policy_sha256",
        "experiment_code_sha256",
        "feature_schema_sha256",
        "rollout_code_sha256",
    ),
)
def test_f0_rejects_every_precommit_drift_before_reading_splits(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    harness = _Harness()
    calls = harness.install(monkeypatch)
    changed = replace(harness.receipt, **{field: "f" * 64})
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
    assert result["reasons"][0]["code"] == "freeze_receipt_digest_mismatch"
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

    assert authority.report_sha256 == hashlib.sha256(frozen_authority.raw).hexdigest()
    assert authority.manifest is frozen_authority.manifest
    assert authority.rollout_policy.sha256 == frozen_authority.policy.sha256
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
        rollout_policy_sha256="f" * 64,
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

    assert captured.value.code == "freeze_receipt_digest_mismatch"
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
    assert authority.report_sha256 == hashlib.sha256(frozen_authority.raw).hexdigest()
    assert authority.experiment_artifact_sha256 == (
        frozen_authority.experiment.artifact_sha256
    )
    assert authority.bindings == frozen_authority.experiment.bindings
    assert authority.experiment_bindings_sha256 == _digest(
        {
            "profile": F0_AUTHORITY_BINDINGS_PROFILE,
            "bindings": authority.bindings.as_dict(),
        }
    )
    assert authority.throughput_artifact_sha256 == (
        frozen_authority.throughput.artifact_sha256
    )
    assert authority.throughput_environment_sha256 == (
        frozen_authority.throughput.environment_sha256
    )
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
        payload["inputs"]["experiment"]["artifact_sha256"] = "f" * 64
    elif tamper == "throughput":
        payload["inputs"]["throughput"]["artifact_sha256"] = "f" * 64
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
    throughput["workload_sha256"] = "f" * 64
    content = dict(throughput)
    content.pop("artifact_sha256")
    throughput["artifact_sha256"] = _digest(content)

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
            freeze_receipt_sha256="0" * 64,
        )

    assert captured.value.code == "f0_report_invalid"
    assert "train split differs" in str(captured.value)


@pytest.mark.parametrize(
    "field",
    (
        "experiment_config_sha256",
        "experiment_code_sha256",
        "feature_schema_sha256",
        "rollout_code_sha256",
    ),
)
def test_strict_f0_decoder_rejects_receipt_precommit_drift(
    frozen_authority: _FrozenAuthorityFixture,
    field: str,
) -> None:
    changed = replace(frozen_authority.receipt, **{field: "f" * 64})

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
            freeze_receipt_sha256="0" * 64,
        )

    assert captured.value.code in {
        "f0_report_invalid",
        "freeze_receipt_digest_mismatch",
    }


class _Harness:
    def __init__(self) -> None:
        self.config = ExperimentConfig(
            policy=load_topic_learning_policy(),
            matcher=KeywordMatcherSnapshot.from_terms(
                version="f0-report-test-v1",
                canonical_name="alpha",
            ),
            seed="f0-report-test-seed",
        )
        self.manifest = _manifest()
        self.gates = _gates(self.manifest.sha256)
        self.policy = _policy()
        self.receipt = FreezeReceipt(
            dataset_manifest_sha256=self.manifest.sha256,
            gate_thresholds_sha256=self.gates.sha256,
            frozen_test_sha256=self.manifest.frozen_test_sha256,
            experiment_config_sha256=canonical_experiment_config_sha256(self.config),
            rollout_policy_sha256=self.policy.sha256,
            experiment_code_sha256=_code_digest(),
            feature_schema_sha256=_feature_schema_digest(),
            rollout_code_sha256=rollout_code_sha256(),
        )
        self.train = _split(self.manifest.split("train"))
        self.validation = _split(self.manifest.split("validation"))
        self.bindings = _bindings()
        self.experiment = ExperimentResult(
            status="complete",
            reasons=(),
            bindings=self.bindings,
            metric_records=(),
            diagnostics={"strict_train_then_validation": True},
            artifact_sha256="e" * 64,
        )
        self.sealed_input = b'{"profile":"gold-free-validation"}\n'
        self.throughput = _throughput(self.bindings, self.sealed_input)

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
        monkeypatch.setattr(
            report_module,
            "load_dataset_manifest",
            lambda path: self.manifest,
        )
        monkeypatch.setattr(
            report_module,
            "load_gate_thresholds",
            lambda path: self.gates,
        )
        monkeypatch.setattr(
            report_module,
            "load_freeze_receipt",
            lambda path: self.receipt,
        )
        monkeypatch.setattr(
            report_module,
            "verify_freeze_receipt",
            lambda receipt, manifest, gates: None,
        )

        def load_split(manifest: DatasetManifest, name: str) -> DatasetSplit:
            assert manifest is self.manifest
            loaded = calls["loaded_splits"]
            assert isinstance(loaded, list)
            loaded.append(name)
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
            calls["experiment_runs"] = int(calls["experiment_runs"]) + 1
            return self.experiment

        def partition(records: object) -> tuple[bytes, bytes]:
            assert records == self.validation.records
            calls["partitions"] = int(calls["partitions"]) + 1
            return self.sealed_input, b"gold-never-used-by-throughput\n"

        def run_throughput(**kwargs: object) -> ThroughputEvidence:
            assert kwargs == {
                "train_records": self.train.records,
                "sealed_input": self.sealed_input,
                "config": self.config,
                "expected_bindings": self.bindings,
                "run_spec": ThroughputRunSpec(),
            }
            calls["throughput_runs"] = int(calls["throughput_runs"]) + 1
            if throughput_error is not None:
                raise throughput_error
            return throughput or self.throughput

        def prepare_workload(**kwargs: object) -> _TestWorkload:
            assert kwargs == {
                "train_records": self.train.records,
                "sealed_input": self.sealed_input,
                "config": self.config,
                "expected_bindings": self.bindings,
            }
            return _TestWorkload(
                sealed_input_sha256=self.throughput.sealed_input_sha256,
                workload_sha256=self.throughput.workload_sha256,
                candidate_count=self.throughput.candidate_count,
            )

        def evaluate(
            *args: object,
            **kwargs: object,
        ) -> tuple[dict[str, object], dict[str, object]]:
            assert args == (self.experiment.metric_records, self.gates)
            assert kwargs == {
                "throughput_evidence": throughput or self.throughput,
            }
            calls["metric_evaluations"] = int(calls["metric_evaluations"]) + 1
            metrics = {
                name: {"measured": True}
                for name in (
                    "page",
                    "link_direct",
                    "one_hop",
                    "admission",
                    "urgency",
                    "throughput",
                )
            }
            return metrics, {
                name: {
                    "status": "passed",
                    "failed_slices": [],
                    "slices": {"overall": {"status": "passed"}},
                }
                for name in F0_GATE_NAMES
            }

        monkeypatch.setattr(report_module, "load_dataset_split", load_split)
        monkeypatch.setattr(
            report_module,
            "run_learning_frontier_experiment",
            run_experiment,
        )
        monkeypatch.setattr(
            report_module,
            "verify_experiment_result",
            lambda *args, **kwargs: True,
        )
        monkeypatch.setattr(report_module, "_partition_sealed_records", partition)
        monkeypatch.setattr(
            report_module,
            "run_learning_frontier_throughput",
            run_throughput,
        )
        monkeypatch.setattr(
            report_module,
            "prepare_throughput_workload",
            prepare_workload,
        )
        monkeypatch.setattr(report_module, "evaluate_metrics_and_gates", evaluate)
        return calls


def _manifest() -> DatasetManifest:
    splits = tuple(
        SplitMetadata(
            name=name,
            path=(
                "/f0-must-not-touch/frozen-test.jsonl"
                if name == "frozen_test"
                else f"/f0-fixture/{name}.jsonl"
            ),
            sha256=digest * 64,
            record_count=1,
            window_start=f"2026-0{index}-01T00:00:00Z",
            window_end=f"2026-0{index + 1}-01T00:00:00Z",
        )
        for index, (name, digest) in enumerate(
            (("train", "a"), ("validation", "b"), ("frozen_test", "c")),
            start=1,
        )
    )
    return DatasetManifest(
        path="/f0-fixture/manifest.json",
        sha256="d" * 64,
        dataset_id="f0-report-fixture",
        grouping_fields=REQUIRED_GROUPING_FIELDS,
        splits=splits,
    )


def _split(metadata: SplitMetadata) -> DatasetSplit:
    evidence = SplitEvidence(
        metadata=metadata,
        record_kind_counts=(("page", 1),),
        identity_counts=(("apex", 1), ("template", 1)),
    )
    record = {"record_id": f"{metadata.name}-row", "kind": "page"}
    return DatasetSplit(
        evidence=evidence,
        records=(record,),
        record_ids=frozenset({str(record["record_id"])}),
        apex_identities=frozenset({f"{metadata.name}.example"}),
        template_identities=frozenset({f"{metadata.name}-template"}),
    )


def _gates(manifest_sha256: str) -> GateThresholdEvidence:
    return GateThresholdEvidence(
        path="/f0-fixture/gates.json",
        sha256="1" * 64,
        dataset_manifest_sha256=manifest_sha256,
        confidence_interval=(
            ("method", "stratified-bootstrap-v1"),
            ("confidence_level", 0.95),
            ("resamples", 1_000),
            ("seed", 7),
        ),
        minimum_slice_sizes=tuple((name, 1) for name in F0_GATE_NAMES),
        thresholds=tuple((name, 0.0) for name in F0_GATE_NAMES),
    )


def _bindings(*, code_sha256: str = "3" * 64) -> ExperimentBindings:
    return ExperimentBindings(
        config_sha256="2" * 64,
        code_sha256=code_sha256,
        feature_schema_sha256="4" * 64,
        train_input_sha256="5" * 64,
        validation_input_sha256="6" * 64,
        model_sha256="7" * 64,
        model_lineages=(("page_direct", "lineage"),),
        model_update_counts=(("page_direct", 1),),
    )


def _throughput(
    bindings: ExperimentBindings,
    sealed_input: bytes,
    *,
    spec: ThroughputRunSpec | None = None,
) -> ThroughputEvidence:
    spec = spec or ThroughputRunSpec()
    environment = {
        "profile": THROUGHPUT_ENVIRONMENT_PROFILE,
        "system": "test",
        "release": "test",
        "machine": "test",
        "python_implementation": "CPython",
        "python_version": "3.12",
        "logical_cpu_count": 1,
    }
    samples = (1_000,) * spec.sample_count
    content: dict[str, object] = {
        "profile": THROUGHPUT_EVIDENCE_PROFILE,
        "bindings": bindings.as_dict(),
        "sealed_input_sha256": hashlib.sha256(sealed_input).hexdigest(),
        "workload_sha256": "8" * 64,
        "run_spec": spec.as_dict(),
        "run_spec_sha256": _digest(spec.as_dict()),
        "environment": environment,
        "environment_sha256": _digest(environment),
        "candidate_count": 2,
        "operation_count_per_sample": 2 * spec.repetitions,
        "elapsed_ns_samples": list(samples),
    }
    return ThroughputEvidence._from_measurement(
        bindings=bindings,
        sealed_input_sha256=str(content["sealed_input_sha256"]),
        workload_sha256=str(content["workload_sha256"]),
        run_spec=spec,
        run_spec_sha256=str(content["run_spec_sha256"]),
        environment=environment,
        environment_sha256=str(content["environment_sha256"]),
        candidate_count=2,
        operation_count_per_sample=2 * spec.repetitions,
        elapsed_ns_samples=samples,
        artifact_sha256=_digest(content),
    )


@dataclass(frozen=True, slots=True)
class _TestWorkload:
    sealed_input_sha256: str
    workload_sha256: str
    candidate_count: int

    def assert_frozen(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class _FrozenAuthorityFixture:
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
    train_records, original_validation = _complete_inputs()
    validation_records = list(deepcopy(original_validation))
    positive = next(row for row in validation_records if row["kind"] == "page")
    positive["noisy"] = True
    positive_group = positive["group"]
    assert isinstance(positive_group, dict)
    positive_group["page_length"] = "short"
    negative = {
        **_common("validation-page-negative", "2026-02-01T00:00:01Z"),
        "kind": "page",
        "document": _document(positive=False),
        "noisy": True,
        "label_observations": _labels("irrelevant", record_id=2),
    }
    negative_group = negative["group"]
    assert isinstance(negative_group, dict)
    negative_group["page_length"] = "short"
    validation_records.append(negative)
    validation_tuple = tuple(validation_records)
    config = _config()
    policy = _policy()
    experiment = run_learning_frontier_experiment(
        train_records=train_records,
        validation_records=validation_tuple,
        config=config,
    )
    assert experiment.status == "complete", experiment.reasons
    assert experiment.bindings is not None
    assert experiment.artifact_sha256 is not None

    train_metadata = SplitMetadata(
        name="train",
        path="/f0-authority/train.jsonl",
        sha256="a" * 64,
        record_count=len(train_records),
        window_start="2026-01-01T00:00:00Z",
        window_end="2026-02-01T00:00:00Z",
    )
    validation_metadata = SplitMetadata(
        name="validation",
        path="/f0-authority/validation.jsonl",
        sha256="b" * 64,
        record_count=len(validation_tuple),
        window_start="2026-02-01T00:00:00Z",
        window_end="2026-03-01T00:00:00Z",
    )
    frozen_metadata = SplitMetadata(
        name="frozen_test",
        path="/f0-authority/frozen-test.jsonl",
        sha256="c" * 64,
        record_count=1,
        window_start="2026-03-01T00:00:00Z",
        window_end="2026-04-01T00:00:00Z",
    )
    manifest = DatasetManifest(
        path="/f0-authority/dataset-manifest.json",
        sha256="d" * 64,
        dataset_id="strict-f0-authority",
        grouping_fields=REQUIRED_GROUPING_FIELDS,
        splits=(train_metadata, validation_metadata, frozen_metadata),
    )
    train = _authority_split(train_metadata, train_records)
    validation = _authority_split(validation_metadata, validation_tuple)
    thresholds: dict[str, int | float] = {
        "page_strong_auprc_min": 0.0,
        "link_direct_ndcg_at_k_lift_min": -1.0,
        "one_hop_exact_sample_count_min": 1,
        "weak_expansion_error_delta_max": 1.0,
        "admission_high_value_recall_min": 0.0,
        "urgency_never_attempted_starvation_rate_max": 1.0,
        "urgency_unreachable_threshold_round_rate_max": 1.0,
        "feature_candidates_per_second_min": 0.000001,
    }
    gates = GateThresholdEvidence(
        path="/f0-authority/f0-gates.json",
        sha256="e" * 64,
        dataset_manifest_sha256=manifest.sha256,
        confidence_interval=(
            ("method", "stratified-bootstrap-v1"),
            ("confidence_level", 0.95),
            ("resamples", 1_000),
            ("seed", 17),
        ),
        minimum_slice_sizes=tuple(
            (name, 2 if name == "page_strong_auprc_min" else 1)
            for name in F0_GATE_NAMES
        ),
        thresholds=tuple((name, thresholds[name]) for name in F0_GATE_NAMES),
    )
    receipt = FreezeReceipt(
        dataset_manifest_sha256=manifest.sha256,
        gate_thresholds_sha256=gates.sha256,
        frozen_test_sha256=manifest.frozen_test_sha256,
        experiment_config_sha256=experiment.bindings.config_sha256,
        rollout_policy_sha256=policy.sha256,
        experiment_code_sha256=experiment.bindings.code_sha256,
        feature_schema_sha256=experiment.bindings.feature_schema_sha256,
        rollout_code_sha256=rollout_code_sha256(),
    )
    sealed_input, _sealed_gold = partition_sealed_records(validation.records)
    workload = prepare_throughput_workload(
        train_records=train.records,
        sealed_input=sealed_input,
        config=config,
        expected_bindings=experiment.bindings,
    )
    run_spec = ThroughputRunSpec()
    environment: dict[str, str | int] = {
        "profile": THROUGHPUT_ENVIRONMENT_PROFILE,
        "system": "unit-test",
        "release": "authority",
        "machine": "test-machine",
        "python_implementation": "CPython",
        "python_version": "3.12",
        "logical_cpu_count": 1,
    }
    samples = (1_000,) * run_spec.sample_count
    throughput_content: dict[str, object] = {
        "profile": THROUGHPUT_EVIDENCE_PROFILE,
        "bindings": experiment.bindings.as_dict(),
        "sealed_input_sha256": workload.sealed_input_sha256,
        "workload_sha256": workload.workload_sha256,
        "run_spec": run_spec.as_dict(),
        "run_spec_sha256": _digest(run_spec.as_dict()),
        "environment": environment,
        "environment_sha256": _digest(environment),
        "candidate_count": workload.candidate_count,
        "operation_count_per_sample": workload.candidate_count * run_spec.repetitions,
        "elapsed_ns_samples": list(samples),
    }
    throughput = ThroughputEvidence._from_measurement(
        bindings=experiment.bindings,
        sealed_input_sha256=workload.sealed_input_sha256,
        workload_sha256=workload.workload_sha256,
        run_spec=run_spec,
        run_spec_sha256=str(throughput_content["run_spec_sha256"]),
        environment=environment,
        environment_sha256=str(throughput_content["environment_sha256"]),
        candidate_count=workload.candidate_count,
        operation_count_per_sample=workload.candidate_count * run_spec.repetitions,
        elapsed_ns_samples=samples,
        artifact_sha256=_digest(throughput_content),
    )
    metrics, gate_results = evaluate_metrics_and_gates(
        experiment.metric_records,
        gates,
        throughput_evidence=throughput,
    )
    inputs = report_module._inputs(
        manifest=manifest,
        gates=gates,
        receipt=receipt,
        train=train,
        validation=validation,
        experiment=experiment,
        throughput=throughput,
    )
    report = report_module._evaluated_report(
        inputs=inputs,
        metrics=metrics,
        gate_results=gate_results,
    )
    assert report["status"] == "passed", report["reasons"]
    return _FrozenAuthorityFixture(
        raw=report_module._encode_f0_report(report),
        manifest=manifest,
        gates=gates,
        receipt=receipt,
        train=train,
        validation=validation,
        config=config,
        policy=policy,
        experiment=experiment,
        throughput=throughput,
    )


def _authority_split(
    metadata: SplitMetadata,
    records: tuple[dict[str, object], ...],
) -> DatasetSplit:
    kind_counts = {
        kind: sum(row["kind"] == kind for row in records)
        for kind in sorted({str(row["kind"]) for row in records})
    }
    apex = frozenset(row["group"]["apex"] for row in records)
    templates = frozenset(row["group"]["template"] for row in records)
    return DatasetSplit(
        evidence=SplitEvidence(
            metadata=metadata,
            record_kind_counts=tuple(kind_counts.items()),
            identity_counts=(("apex", len(apex)), ("template", len(templates))),
        ),
        records=records,
        record_ids=frozenset(str(row["record_id"]) for row in records),
        apex_identities=apex,
        template_identities=templates,
    )


def _decode(fixture: _FrozenAuthorityFixture, raw: bytes) -> FrozenF0Authority:
    reconstructed = report_module._decode_and_verify_f0_report_content(
        raw,
        manifest=fixture.manifest,
        gates=fixture.gates,
        receipt=fixture.receipt,
        train=fixture.train,
        validation=fixture.validation,
        config=fixture.config,
        rollout_policy=fixture.policy,
        freeze_receipt_sha256="0" * 64,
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
    monkeypatch.setattr(
        report_module,
        "load_dataset_manifest",
        lambda _path: fixture.manifest,
    )
    monkeypatch.setattr(
        report_module,
        "load_gate_thresholds",
        lambda _path: fixture.gates,
    )
    monkeypatch.setattr(
        report_module,
        "_load_freeze_receipt_with_raw",
        lambda _path: (documents["freeze receipt"], fixed_receipt),
    )
    monkeypatch.setattr(
        report_module,
        "_read_authority_document",
        lambda _path, *, label, maximum: documents[label],
    )

    def load_split(_manifest: DatasetManifest, name: str) -> DatasetSplit:
        splits = calls["splits"]
        assert isinstance(splits, list)
        splits.append(name)
        if name == "train":
            return fixture.train
        if name == "validation":
            return fixture.validation
        raise AssertionError("path-only F0 opened frozen-test")

    def run_throughput(**_kwargs: object) -> ThroughputEvidence:
        calls["fresh_timing"] = int(calls["fresh_timing"]) + 1
        return verification_throughput or fixture.throughput

    monkeypatch.setattr(report_module, "load_dataset_split", load_split)
    monkeypatch.setattr(
        report_module,
        "run_learning_frontier_throughput",
        run_throughput,
    )
    return calls


def _reissue_throughput(
    evidence: ThroughputEvidence,
    *,
    workload_sha256: str | None = None,
    environment: dict[str, str | int] | None = None,
    samples: tuple[int, ...] | None = None,
) -> ThroughputEvidence:
    fixed_environment = environment or dict(evidence.environment)
    fixed_samples = samples or evidence.elapsed_ns_samples
    content: dict[str, object] = {
        "profile": THROUGHPUT_EVIDENCE_PROFILE,
        "bindings": evidence.bindings.as_dict(),
        "sealed_input_sha256": evidence.sealed_input_sha256,
        "workload_sha256": workload_sha256 or evidence.workload_sha256,
        "run_spec": evidence.run_spec.as_dict(),
        "run_spec_sha256": evidence.run_spec_sha256,
        "environment": fixed_environment,
        "environment_sha256": _digest(fixed_environment),
        "candidate_count": evidence.candidate_count,
        "operation_count_per_sample": evidence.operation_count_per_sample,
        "elapsed_ns_samples": list(fixed_samples),
    }
    return ThroughputEvidence._from_measurement(
        bindings=evidence.bindings,
        sealed_input_sha256=evidence.sealed_input_sha256,
        workload_sha256=str(content["workload_sha256"]),
        run_spec=evidence.run_spec,
        run_spec_sha256=evidence.run_spec_sha256,
        environment=fixed_environment,
        environment_sha256=str(content["environment_sha256"]),
        candidate_count=evidence.candidate_count,
        operation_count_per_sample=evidence.operation_count_per_sample,
        elapsed_ns_samples=fixed_samples,
        artifact_sha256=_digest(content),
    )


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
