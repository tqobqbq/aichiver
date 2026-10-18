from __future__ import annotations

import json
import os
import stat
from copy import deepcopy
from pathlib import Path

import pytest

from benchmarks.g2.learning_frontier import sealed as sealed_module
from benchmarks.g2.learning_frontier import sealed_workflow
from benchmarks.g2.learning_frontier import (
    build_f0_report,
    freeze_learning_frontier_inputs,
)
from benchmarks.g2.learning_frontier.dataset import (
    DATASET_MANIFEST_PROFILE,
    F0_GATE_NAMES,
    GATE_THRESHOLDS_PROFILE,
    REQUIRED_GROUPING_FIELDS,
    DatasetManifest,
    load_dataset_split,
)
from benchmarks.g2.learning_frontier.experiment import (
    ExperimentConfig,
    experiment_config_to_json,
)
from benchmarks.g2.learning_frontier.experiment_records import (
    _partition_sealed_records,
)
from benchmarks.g2.learning_frontier.report import (
    FrozenF0Authority,
    decode_and_verify_f0_report,
)
from benchmarks.g2.learning_frontier.rollout_catalog import (
    FrozenRolloutPolicy,
    encode_rollout_policy_json,
)
from benchmarks.g2.learning_frontier.runtime_trace import (
    RuntimeCasePlan,
    RuntimeCaseScenario,
    RuntimeEventKind,
    RuntimeGroupingFacts,
    RuntimeLearningMode,
    RuntimeTraceRunProfile,
    RuntimeTraceBindings,
    RuntimeTraceCollector,
    ShadowCaseEvent,
    RuntimeWorkload,
    TraceBudget,
    runtime_case_oracle_facts,
)
from benchmarks.g2.learning_frontier.sealed import (
    ExecutionManifest,
    SealedRunResult,
    load_sealed_registry,
)
from scripts import benchmark_g2_learning_frontier as cli
from tests.unit.g2_benchmarks.test_learning_frontier_experiment import (
    _common,
    _complete_inputs,
    _config,
    _document,
    _labels,
)
from tests.unit.g2_benchmarks.test_learning_frontier_freeze import (
    _page_row,
    _write_inputs,
)
from tests.unit.g2_benchmarks.test_learning_frontier_report import _Harness
from tests.unit.g2_benchmarks.test_learning_frontier_rollout import _policy


def test_cli_default_artifacts_are_under_the_repository() -> None:
    repository = Path(__file__).resolve().parents[3]
    args = cli.build_parser().parse_args(["freeze"])

    assert Path(args.dataset_manifest) == (
        repository / ".artifacts/g2-learning-frontier/dataset-manifest.json"
    )
    assert sealed_workflow.SEALED_PATHS.root == repository / ".artifacts/g2-learning-frontier"


def test_cli_freeze_then_run_f0_writes_one_durable_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    authority = _write_inputs(tmp_path)
    manifest = authority["dataset_manifest_path"]
    gates = authority["gate_thresholds_path"]
    receipt = tmp_path / "freeze-receipt.json"

    assert cli.main(_freeze_args(authority, receipt)) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "frozen"

    output = tmp_path / "reports" / "f0-report.json"
    _harness, calls, config, f0_args = _install_f0(
        tmp_path,
        monkeypatch,
        manifest=manifest,
        gates=gates,
        receipt=receipt,
        output=output,
    )
    synced: list[str] = []
    real_fsync = os.fsync

    def fsync(descriptor: int) -> None:
        mode = os.fstat(descriptor).st_mode
        synced.append("directory" if stat.S_ISDIR(mode) else "file")
        real_fsync(descriptor)

    monkeypatch.setattr(cli.os, "fsync", fsync)
    assert config.is_file()
    assert cli.main(f0_args) == 0

    console = json.loads(capsys.readouterr().out)
    dossier = json.loads(output.read_text(encoding="utf-8"))
    assert console["status"] == "passed"
    assert dossier["status"] == "passed"
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert synced == ["file", "directory"]
    assert calls == {
        "loaded_splits": ["train", "validation"],
        "experiment_runs": 1,
        "partitions": 1,
        "throughput_runs": 1,
        "metric_evaluations": 1,
    }


def test_run_f0_rejects_reusing_an_output_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "f0-report.json"
    _harness, _calls, _config, args = _install_f0(
        tmp_path,
        monkeypatch,
        output=output,
    )

    assert cli.main(args) == 0
    capsys.readouterr()
    original = output.read_bytes()
    assert cli.main(args) == 2

    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "f0_report_conflict"
    assert output.read_bytes() == original


def test_run_f0_never_stats_opens_or_reads_frozen_test(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "f0-report.json"
    harness, calls, _config, args = _install_f0(
        tmp_path,
        monkeypatch,
        output=output,
    )
    frozen_path = Path(harness.manifest.split("frozen_test").path)
    original_stat = Path.stat
    original_open = Path.open
    original_read_bytes = Path.read_bytes

    def guarded_stat(path: Path, *args: object, **kwargs: object) -> object:
        if path == frozen_path:
            raise AssertionError("run-f0 statted frozen-test")
        return original_stat(path, *args, **kwargs)

    def guarded_open(path: Path, *args: object, **kwargs: object) -> object:
        if path == frozen_path:
            raise AssertionError("run-f0 opened frozen-test")
        return original_open(path, *args, **kwargs)

    def guarded_read_bytes(path: Path) -> bytes:
        if path == frozen_path:
            raise AssertionError("run-f0 read frozen-test")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "stat", guarded_stat)
    monkeypatch.setattr(Path, "open", guarded_open)
    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)

    assert cli.main(args) == 0
    assert calls["loaded_splits"] == ["train", "validation"]


def test_run_f0_durability_failure_burns_the_output_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "f0-report.json"
    _harness, _calls, _config, args = _install_f0(
        tmp_path,
        monkeypatch,
        output=output,
    )
    real_fsync = os.fsync
    failed = False

    def fail_once(descriptor: int) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("simulated durability failure")
        real_fsync(descriptor)

    monkeypatch.setattr(cli.os, "fsync", fail_once)
    assert cli.main(args) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "f0_report_unwritable"
    assert output.is_file()

    monkeypatch.setattr(cli.os, "fsync", real_fsync)
    assert cli.main(args) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "f0_report_conflict"


def test_prepare_sealed_builds_one_fixed_private_snapshot_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths, _manifest, profile = _install_sealed_authority(tmp_path, monkeypatch)

    assert cli.main(["prepare-sealed"]) == 0
    console = json.loads(capsys.readouterr().out)
    registry = load_sealed_registry(paths.authority_root)

    assert console["status"] == "prepared"
    assert registry.registry_id == profile.challenge_id
    assert paths.prepare_claim.read_bytes() == sealed_module._encode_prepare_claim(
        challenge_id=profile.challenge_id, manifest=registry.challenge.manifest
    )
    assert (
        paths.authority_root / "input.jsonl"
    ).read_bytes() == paths.input.read_bytes()
    assert (paths.authority_root / "gold.jsonl").read_bytes() == paths.gold.read_bytes()
    assert "gold" not in registry.challenge.manifest.as_dict()
    assert stat.S_IMODE((paths.authority_root / "gold.jsonl").stat().st_mode) == 0o600
    assert stat.S_IMODE(paths.prepare_claim.stat().st_mode) == 0o600

    assert cli.main(["prepare-sealed"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == (
        "sealed_prepare_already_claimed"
    )


def test_prepare_claim_fsyncs_file_before_parent_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _paths, _manifest, _profile = _install_sealed_authority(tmp_path, monkeypatch)
    real_fsync = os.fsync
    synced: list[str] = []

    def fsync(descriptor: int) -> None:
        mode = os.fstat(descriptor).st_mode
        synced.append("directory" if stat.S_ISDIR(mode) else "file")
        real_fsync(descriptor)

    monkeypatch.setattr(sealed_module.os, "fsync", fsync)

    assert cli.main(["prepare-sealed"]) == 0
    capsys.readouterr()
    assert synced[:2] == ["file", "directory"]


@pytest.mark.parametrize(
    "field",
    ("environment", "experiment_bindings"),
)
def test_prepare_sealed_rejects_manifest_drift_before_creating_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    field: str,
) -> None:
    paths, _manifest, _profile = _install_sealed_authority(tmp_path, monkeypatch)
    payload = json.loads(paths.execution_manifest.read_bytes())
    payload[field] = {"changed": True}
    paths.execution_manifest.write_bytes(sealed_workflow._canonical_json(payload))

    assert cli.main(["prepare-sealed"]) == 2

    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "sealed_authority_binding_mismatch"
    assert not paths.authority_root.exists()


@pytest.mark.parametrize("artifact", ("input", "gold"))
def test_prepare_sealed_rejects_any_fixed_partition_byte_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    artifact: str,
) -> None:
    paths, _manifest, _profile = _install_sealed_authority(tmp_path, monkeypatch)
    getattr(paths, artifact).write_bytes(b'{"substituted":true}\n')

    assert cli.main(["prepare-sealed"]) == 2

    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "sealed_authority_partition_mismatch"
    assert paths.prepare_claim.is_file()
    assert not (paths.authority_root / "registry.json").exists()


@pytest.mark.parametrize("artifact", ("input", "gold"))
def test_prepare_keeps_verified_bytes_if_partition_changes_during_initialization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    artifact: str,
) -> None:
    paths, manifest, profile = _install_sealed_authority(tmp_path, monkeypatch)
    originals = {name: getattr(paths, name).read_bytes() for name in ("input", "gold")}
    initialize = sealed_workflow.initialize_sealed_registry

    def replace_partition(path: str | Path, **kwargs: object) -> object:
        assert kwargs["input_snapshot"] == originals["input"]
        assert kwargs["gold_snapshot"] == originals["gold"]
        getattr(paths, artifact).write_bytes(b'{"replaced_after_validation":true}\n')
        return initialize(path, **kwargs)

    monkeypatch.setattr(
        sealed_workflow, "initialize_sealed_registry", replace_partition
    )
    assert cli.main(["prepare-sealed"]) == 0
    capsys.readouterr()
    for name in ("input", "gold"):
        assert (paths.authority_root / f"{name}.jsonl").read_bytes() == originals[name]

    harness = sealed_module._issue_composition_harness(
        manifest=manifest,
        run_profile=profile.payload,
        run_once=lambda _input: SealedRunResult(
            payload=b'{"gold_free":"invalid-test-payload"}\n',
            runtime_trace=_runtime_trace(profile),
        ),
    )
    monkeypatch.setattr(
        sealed_workflow, "_composition_harness", lambda _registry: harness
    )
    if artifact == "input":
        assert cli.main(["run-sealed"]) == 2
        assert (
            json.loads(capsys.readouterr().err)["code"]
            == "sealed_artifact_snapshot_mismatch"
        )
        assert not paths.output.exists()
        assert (paths.authority_root / "claim.json").is_file()
    else:
        assert cli.main(["run-sealed"]) == 0
        capsys.readouterr()
        assert cli.main(["evaluate-rollout"]) == 1
        capsys.readouterr()
        dossier = json.loads(paths.dossier.read_bytes())
        assert {
            reason["code"]
            for gate in dossier["gates"].values()
            for reason in gate["reasons"]
        } == {"sealed_artifact_snapshot_mismatch"}


def test_partition_failure_burns_the_prepare_claim_and_cannot_be_retried(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths, _manifest, _profile = _install_sealed_authority(tmp_path, monkeypatch)
    original_input = paths.input.read_bytes()
    paths.input.write_bytes(b'{"substituted":true}\n')

    assert cli.main(["prepare-sealed"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == (
        "sealed_authority_partition_mismatch"
    )
    assert paths.prepare_claim.is_file()
    assert not (paths.authority_root / "registry.json").exists()

    paths.input.write_bytes(original_input)
    assert cli.main(["prepare-sealed"]) == 2
    retry_error = json.loads(capsys.readouterr().err)
    assert retry_error["code"] == "sealed_prepare_already_claimed", retry_error
    assert not (paths.authority_root / "registry.json").exists()


def test_prepare_sealed_rejects_replaced_frozen_test_before_registry_claim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths, _manifest, _profile = _install_sealed_authority(tmp_path, monkeypatch)
    frozen_test = paths.root / "frozen_test.jsonl"
    frozen_test.write_bytes(frozen_test.read_bytes() + b" ")

    assert cli.main(["prepare-sealed"]) == 2

    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "dataset_split_snapshot_mismatch"
    assert paths.prepare_claim.is_file()
    assert not (paths.authority_root / "registry.json").exists()


def test_prepare_sealed_rejects_mismatched_f0_bindings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths, _manifest, _profile = _install_sealed_authority(tmp_path, monkeypatch)
    report = json.loads(paths.f0_report.read_bytes())
    report["inputs"]["experiment"]["bindings"]["model_snapshot"] = {"changed": True}
    paths.f0_report.write_bytes(_pretty_json(report))

    assert cli.main(["prepare-sealed"]) == 2

    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "f0_report_invalid"
    assert not paths.authority_root.exists()


def test_prepare_sealed_rejects_a_v1_freeze_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths, _manifest, _profile = _install_sealed_authority(tmp_path, monkeypatch)
    receipt = json.loads(paths.freeze_receipt.read_bytes())
    receipt["profile"] = "aichiver-learning-frontier-freeze-receipt-v1"
    paths.freeze_receipt.write_bytes(_pretty_json(receipt))

    assert cli.main(["prepare-sealed"]) == 2

    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "freeze_receipt_invalid"
    assert not paths.authority_root.exists()


@pytest.mark.parametrize(
    ("failure", "expected_code"),
    (
        ("policy", "f0_authority_input_invalid"),
        ("f0", "f0_report_invalid"),
        ("manifest", "sealed_authority_binding_mismatch"),
    ),
)
def test_prepare_failure_never_touches_frozen_test(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
    expected_code: str,
) -> None:
    paths, _manifest, _profile = _install_sealed_authority(tmp_path, monkeypatch)
    if failure == "policy":
        paths.rollout_policy.write_bytes(paths.rollout_policy.read_bytes() + b" ")
    elif failure == "f0":
        report = json.loads(paths.f0_report.read_bytes())
        report["profile"] = "aichiver-learning-frontier-f0-report-v1"
        paths.f0_report.write_bytes(_pretty_json(report))
    else:
        manifest = json.loads(paths.execution_manifest.read_bytes())
        manifest["environment"] = {"changed": True}
        paths.execution_manifest.write_bytes(sealed_workflow._canonical_json(manifest))

    frozen_test = paths.root / "frozen_test.jsonl"
    original_stat = Path.stat
    original_open = Path.open
    original_read_bytes = Path.read_bytes

    def guarded_stat(path: Path, *args: object, **kwargs: object) -> object:
        if path == frozen_test:
            raise AssertionError("prepare statted frozen-test before authority passed")
        return original_stat(path, *args, **kwargs)

    def guarded_open(path: Path, *args: object, **kwargs: object) -> object:
        if path == frozen_test:
            raise AssertionError("prepare opened frozen-test before authority passed")
        return original_open(path, *args, **kwargs)

    def guarded_read_bytes(path: Path) -> bytes:
        if path == frozen_test:
            raise AssertionError("prepare read frozen-test before authority passed")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "stat", guarded_stat)
    monkeypatch.setattr(Path, "open", guarded_open)
    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)

    assert cli.main(["prepare-sealed"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == expected_code
    assert not paths.authority_root.exists()


def test_prepare_sealed_rejects_symlinked_fixed_input_before_registry_claim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths, _manifest, _profile = _install_sealed_authority(tmp_path, monkeypatch)
    paths.input.unlink()
    paths.input.symlink_to(paths.gold)

    assert cli.main(["prepare-sealed"]) == 2

    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "sealed_authority_input_invalid"
    assert paths.prepare_claim.is_file()
    assert not (paths.authority_root / "registry.json").exists()


def test_run_sealed_without_production_harness_fails_before_claim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths, _manifest, _profile = _install_sealed_authority(tmp_path, monkeypatch)
    assert cli.main(["prepare-sealed"]) == 0
    capsys.readouterr()

    assert cli.main(["run-sealed"]) == 2

    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "sealed_runner_unavailable"
    assert not (paths.authority_root / "claim.json").exists()
    assert not paths.output.exists()


def test_fixed_sealed_cli_runs_once_and_writes_a_fail_closed_dossier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths, manifest, profile = _install_sealed_authority(tmp_path, monkeypatch)
    assert cli.main(["prepare-sealed"]) == 0
    capsys.readouterr()

    harness = sealed_module._issue_composition_harness(
        manifest=manifest,
        run_profile=profile.payload,
        run_once=lambda execution_input: SealedRunResult(
            payload=b'{"gold_free":"invalid-test-payload"}\n',
            runtime_trace=_runtime_trace(profile),
        ),
    )
    monkeypatch.setattr(
        sealed_workflow,
        "_composition_harness",
        lambda registry: harness,
    )

    assert cli.main(["run-sealed"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "sealed"
    assert paths.output.is_file()
    assert (paths.authority_root / "claim.json").is_file()
    assert (paths.authority_root / "final-receipt.json").is_file()

    compare_snapshot = sealed_module._compare_snapshot
    reads = []

    def observe_read(path, expected, *, label, maximum):
        reads.append(label)
        return compare_snapshot(path, expected, label=label, maximum=maximum)

    monkeypatch.setattr(sealed_module, "_compare_snapshot", observe_read)
    assert cli.main(["evaluate-rollout"]) == 1
    # Loading reads then verifies the output; opening the evaluation verifies it
    # once more at the later evidence-consumption boundary, before revealing gold.
    assert reads == ["sealed output"] * 3 + ["sealed input", "sealed gold"]
    console = json.loads(capsys.readouterr().out)
    dossier = json.loads(paths.dossier.read_text(encoding="ascii"))
    assert console["status"] == "failed"
    assert not console["sealed_rollout_passed"]
    assert dossier["status"] == "failed"
    assert not dossier["sealed_rollout_passed"]
    assert dossier["bindings"]["challenge_id"] == profile.challenge_id
    assert console["dossier_path"] == str(paths.dossier.resolve())


def test_rollout_evaluator_rechecks_the_fixed_input_before_opening_gold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths, manifest, profile = _install_sealed_authority(tmp_path, monkeypatch)
    assert cli.main(["prepare-sealed"]) == 0
    capsys.readouterr()

    harness = sealed_module._issue_composition_harness(
        manifest=manifest,
        run_profile=profile.payload,
        run_once=lambda _execution_input: SealedRunResult(
            payload=b'{"gold_free":"invalid-test-payload"}\n',
            runtime_trace=_runtime_trace(profile),
        ),
    )
    monkeypatch.setattr(
        sealed_workflow,
        "_composition_harness",
        lambda _registry: harness,
    )
    assert cli.main(["run-sealed"]) == 0
    capsys.readouterr()
    paths.input.write_bytes(b"replaced after sealed execution\n")

    assert cli.main(["evaluate-rollout"]) == 1

    console = json.loads(capsys.readouterr().out)
    dossier = json.loads(paths.dossier.read_text(encoding="ascii"))
    reason_codes = {
        reason["code"]
        for gate in dossier["gates"].values()
        for reason in gate["reasons"]
    }
    assert console["status"] == "failed"
    assert reason_codes == {"sealed_artifact_snapshot_mismatch"}


@pytest.mark.parametrize(
    "command",
    ["prepare-sealed", "run-sealed", "evaluate-rollout"],
)
@pytest.mark.parametrize(
    "option",
    ["--registry", "--runner", "--plugin", "--input", "--output", "--gold"],
)
def test_sealed_commands_reject_authority_overrides(
    command: str,
    option: str,
) -> None:
    with pytest.raises(SystemExit) as captured:
        cli.build_parser().parse_args([command, option, "/tmp/attacker"])

    assert captured.value.code == 2


def _install_f0(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    manifest: Path | None = None,
    gates: Path | None = None,
    receipt: Path | None = None,
    output: Path,
) -> tuple[_Harness, dict[str, object], Path, list[str]]:
    harness = _Harness()
    calls = harness.install(monkeypatch)
    monkeypatch.setattr(
        cli,
        "experiment_config_from_json",
        lambda raw: harness.config,
    )
    config = root / "experiment-config.json"
    config.write_text(
        experiment_config_to_json(harness.config),
        encoding="ascii",
    )
    rollout_policy = root / "rollout-policy.json"
    rollout_policy.write_bytes(encode_rollout_policy_json(harness.policy))
    return (
        harness,
        calls,
        config,
        [
            "run-f0",
            "--dataset-manifest",
            str(manifest or root / "dataset-manifest.json"),
            "--gate-thresholds",
            str(gates or root / "f0-gates.json"),
            "--freeze-receipt",
            str(receipt or root / "freeze-receipt.json"),
            "--experiment-config",
            str(config),
            "--rollout-policy",
            str(rollout_policy),
            "--output",
            str(output),
        ],
    )


def _install_sealed_authority(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[
    sealed_workflow.SealedArtifactPaths,
    ExecutionManifest,
    RuntimeTraceRunProfile,
    RuntimeTraceBindings,
    RuntimeTraceCollector,
    ShadowCaseEvent,
]:
    paths = sealed_workflow.SealedArtifactPaths(root / "fixed-artifacts")
    paths.root.mkdir(parents=True)
    monkeypatch.setattr(sealed_workflow, "SEALED_PATHS", paths)

    config = _config()
    policy = _policy()
    paths.rollout_policy.write_bytes(encode_rollout_policy_json(policy))
    paths.experiment_config.write_text(
        experiment_config_to_json(config),
        encoding="ascii",
    )
    paths.environment.write_bytes(
        sealed_workflow._canonical_json({"environment": "unit-test"})
    )
    manifest, f0 = _write_sealed_f0_authority(
        paths,
        config=config,
        policy=policy,
    )
    frozen_test = load_dataset_split(manifest, "frozen_test")
    sealed_input, sealed_gold = _partition_sealed_records(frozen_test.records)
    paths.input.write_bytes(sealed_input)
    paths.gold.write_bytes(sealed_gold)

    grouping = RuntimeGroupingFacts(
        workload=RuntimeWorkload.OPERATION,
        apex_group="example.test",
        template_group="/article/{slug}",
    )

    def shadow_plan(ordinal: int) -> RuntimeCasePlan:
        subject_id = f"shadow-{ordinal + 1}"
        return RuntimeCasePlan(
            kind=RuntimeEventKind.SHADOW_CASE,
            ordinal=ordinal,
            grouping=grouping,
            scenario=RuntimeCaseScenario.MEASUREMENT,
            mode=RuntimeLearningMode.SHADOW,
            subject_id=subject_id,
            oracle_facts=runtime_case_oracle_facts(
                kind=RuntimeEventKind.SHADOW_CASE,
                mode=RuntimeLearningMode.SHADOW,
                subject_id=subject_id,
                expected_facts={
                    "baseline_insertion": ["candidate-1"],
                    "baseline_inserted_count": 1,
                    "baseline_dispatch": ["candidate-2"],
                    "baseline_dispatched_count": 1,
                },
            ),
        )

    profile = RuntimeTraceRunProfile(
        challenge_id="sealed-cli-challenge",
        budget=TraceBudget(max_events=2, max_bytes=64 * 1024),
        minimum_cases_per_stratum=2,
        cases=tuple(shadow_plan(ordinal) for ordinal in range(2)),
    )
    paths.run_profile.write_bytes(profile.payload)
    manifest = ExecutionManifest(
        dataset_id=manifest.dataset_id,
        freeze_receipt_path=f0.receipt.path,
        experiment_bindings=f0.bindings.as_dict(),
        rollout_policy=policy.as_dict(),
        environment=json.loads(paths.environment.read_bytes()),
        run_profile=profile.as_dict(),
    )
    paths.execution_manifest.write_bytes(
        sealed_workflow._canonical_json(manifest.as_dict())
    )
    return paths, manifest, profile


def _runtime_trace(profile: RuntimeTraceRunProfile) -> bytes:
    collector = RuntimeTraceCollector(
        bindings=RuntimeTraceBindings(profile.challenge_id, profile),
        run_profile=profile,
    )
    for case in profile.expected_cases:
        collector.append(
            ShadowCaseEvent(
                case_id=case.case_id,
                stratum=case.stratum,
                mode=case.mode,
                subject_id=case.subject_id,
                baseline_insertion=["candidate-1"],
                learned_insertion=["candidate-1"],
                baseline_inserted_count=1,
                learned_inserted_count=1,
                baseline_dispatch=["candidate-2"],
                learned_dispatch=["candidate-2"],
                baseline_dispatched_count=1,
                learned_dispatched_count=1,
            )
        )
    return collector.finalize().payload


def _write_sealed_f0_authority(
    paths: sealed_workflow.SealedArtifactPaths,
    *,
    config: ExperimentConfig,
    policy: FrozenRolloutPolicy,
) -> tuple[DatasetManifest, FrozenF0Authority]:
    train, original_validation = _complete_inputs()
    validation = list(deepcopy(original_validation))
    positive = next(row for row in validation if row["kind"] == "page")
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
    validation.append(negative)
    records = {
        "train": train,
        "validation": tuple(validation),
        "frozen_test": (_page_row("frozen_test"),),
    }
    windows = {
        "train": ("2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"),
        "validation": ("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z"),
        "frozen_test": ("2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z"),
    }
    split_documents: dict[str, dict[str, object]] = {}
    for name, rows in records.items():
        split_path = paths.root / f"{name}.jsonl"
        split_path.write_bytes(b"".join(_compact_json(row) + b"\n" for row in rows))
        window_start, window_end = windows[name]
        split_documents[name] = {
            "path": split_path.name,
            "record_count": len(rows),
            "window_start": window_start,
            "window_end": window_end,
        }

    paths.dataset_manifest.write_bytes(
        _compact_json(
            {
                "profile": DATASET_MANIFEST_PROFILE,
                "dataset_id": "sealed-cli-authority-v2",
                "grouping_fields": list(REQUIRED_GROUPING_FIELDS),
                "splits": split_documents,
            }
        )
    )
    paths.gate_thresholds.write_bytes(
        _compact_json(
            {
                "profile": GATE_THRESHOLDS_PROFILE,
                "dataset_manifest_snapshot": json.loads(
                    paths.dataset_manifest.read_bytes()
                ),
                "confidence_interval": {
                    "method": "stratified-bootstrap-v1",
                    "confidence_level": 0.95,
                    "resamples": 1_000,
                    "seed": 17,
                },
                "minimum_slice_sizes": {name: 1 for name in F0_GATE_NAMES},
                "thresholds": {
                    "page_strong_auprc_min": 0.0,
                    "link_direct_ndcg_at_k_lift_min": -1.0,
                    "one_hop_exact_sample_count_min": 1,
                    "weak_expansion_error_delta_max": 1.0,
                    "admission_high_value_recall_min": 0.0,
                    "urgency_never_attempted_starvation_rate_max": 1.0,
                    "urgency_unreachable_threshold_round_rate_max": 1.0,
                    "feature_candidates_per_second_min": 0.000001,
                },
            }
        )
    )
    freeze_learning_frontier_inputs(
        dataset_manifest_path=paths.dataset_manifest,
        gate_thresholds_path=paths.gate_thresholds,
        experiment_config_path=paths.experiment_config,
        rollout_policy_path=paths.rollout_policy,
        receipt_path=paths.freeze_receipt,
    )
    report = build_f0_report(
        dataset_manifest=paths.dataset_manifest,
        gate_thresholds=paths.gate_thresholds,
        freeze_receipt=paths.freeze_receipt,
        config=config,
        rollout_policy=policy,
    )
    assert report["status"] == "passed", report["reasons"]
    paths.f0_report.write_bytes(
        (
            json.dumps(
                report, ensure_ascii=True, allow_nan=False, indent=2, sort_keys=True
            )
            + "\n"
        ).encode("ascii")
    )

    authority = decode_and_verify_f0_report(
        f0_report_path=paths.f0_report,
        dataset_manifest_path=paths.dataset_manifest,
        gate_thresholds_path=paths.gate_thresholds,
        freeze_receipt_path=paths.freeze_receipt,
        experiment_config_path=paths.experiment_config,
        rollout_policy_path=paths.rollout_policy,
    )
    return authority.manifest, authority


def _compact_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _pretty_json(value: object) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=True,
            allow_nan=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("ascii")


def _freeze_args(authority: dict[str, Path], receipt: Path) -> list[str]:
    return [
        "freeze",
        "--dataset-manifest",
        str(authority["dataset_manifest_path"]),
        "--gate-thresholds",
        str(authority["gate_thresholds_path"]),
        "--experiment-config",
        str(authority["experiment_config_path"]),
        "--rollout-policy",
        str(authority["rollout_policy_path"]),
        "--output",
        str(receipt),
    ]
