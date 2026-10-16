from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from benchmarks.g2.learning_frontier import sealed as sealed_module
from benchmarks.g2.learning_frontier.dataset import (
    LearningFrontierInputError,
)
from benchmarks.g2.learning_frontier.rollout_conformance import rollout_source_snapshot
from benchmarks.g2.learning_frontier.runtime_trace import (
    RuntimeCasePlan,
    RuntimeCaseScenario,
    RuntimeEventKind,
    RuntimeGroupingFacts,
    RuntimeLearningMode,
    RuntimeTraceBindings,
    RuntimeTraceCollector,
    RuntimeTraceRunProfile,
    RuntimeWorkload,
    TraceBudget,
    decode_runtime_trace_run_profile,
)
from benchmarks.g2.learning_frontier.runtime_trace_wrappers import RpcCallProbe
from benchmarks.g2.learning_frontier.sealed import (
    ChallengeDescriptor,
    ExecutionManifest,
    SealedRegistry,
    SealedRunOutput,
    SealedRunPaths,
    SealedRunResult,
    execute_sealed_run_once,
    initialize_sealed_registry,
    load_sealed_registry,
    load_sealed_run_output,
    open_sealed_evaluation,
    verify_sealed_run_output,
)


_INPUT = b'{"cases":["gold-blind"]}\n'
_GOLD = b'{"answers":["authority-only"]}\n'
_PAYLOAD = b"a"
_INVALID_TRACE = b"invalid trace"


@dataclass(frozen=True, slots=True)
class _Fixture:
    root: Path
    input_path: Path
    gold_path: Path
    output_path: Path
    registry: SealedRegistry
    output: SealedRunOutput | None
    harness: object


def _harness(
    challenge: ChallengeDescriptor,
    *,
    failure: BaseException | None = None,
) -> object:
    manifest = challenge.manifest
    profile = decode_runtime_trace_run_profile(
        sealed_module._canonical_json(manifest.run_profile, newline_terminated=False)
    )

    def run(execution_input: bytes) -> SealedRunResult:
        assert execution_input == _INPUT
        if failure is not None:
            raise failure
        collector = RuntimeTraceCollector(
            bindings=RuntimeTraceBindings(challenge.challenge_id, profile),
            run_profile=profile,
        )
        for case in profile.expected_cases:
            probe = RpcCallProbe(case=case, mode=case.mode, subject_id=case.subject_id)
            probe.run_extraction(lambda: ("candidate",))
            probe.run_rpc(lambda: None)
            collector.append(probe.event())
        return SealedRunResult(payload=_PAYLOAD, runtime_trace=collector.finalize().payload)

    return sealed_module._issue_composition_harness(
        manifest=manifest,
        run_profile=profile.payload,
        run_once=run,
    )


def test_registry_output_and_evaluation_round_trip_in_a_fresh_process(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    assert fixture.output is not None
    source_root = Path(__file__).resolve().parents[3] / "src"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        item
        for item in (str(source_root), environment.get("PYTHONPATH", ""))
        if item
    )
    script = """
import json
import sys
from benchmarks.g2.learning_frontier.sealed import (
    load_sealed_registry,
    load_sealed_run_output,
    open_sealed_evaluation,
)

registry = load_sealed_registry(sys.argv[1])
output = load_sealed_run_output(registry=registry, output_path=sys.argv[2])
evaluation = open_sealed_evaluation(
    registry=registry,
    run_output=output,
    input_path=sys.argv[3],
)
print(json.dumps({
    "registry_id": registry.registry_id,
    "challenge_id": output.challenge.challenge_id,
    "output_path": output.output_path,
    "event_count": len(json.loads(output.runtime_trace)["events"]),
    "payload": output.payload.decode("ascii"),
    "input": evaluation.sealed_input.decode("ascii"),
    "gold": evaluation.gold.decode("ascii"),
}, sort_keys=True))
"""

    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(fixture.root),
            str(fixture.output_path),
            str(fixture.input_path),
        ],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )
    observed = json.loads(completed.stdout)

    assert observed == {
        "registry_id": fixture.registry.registry_id,
        "challenge_id": fixture.output.challenge.challenge_id,
        "output_path": str(fixture.output_path),
        "event_count": 2,
        "payload": _PAYLOAD.decode("ascii"),
        "input": _INPUT.decode("ascii"),
        "gold": _GOLD.decode("ascii"),
    }


def test_gold_is_read_only_after_claim_output_and_receipt_verify(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    assert fixture.output is not None
    original_read = sealed_module._compare_snapshot
    labels: list[str] = []

    def observe_read(
        path: Path,
        expected: Path,
        *,
        label: str,
        maximum: int,
    ) -> bytes:
        labels.append(label)
        return original_read(path, expected, label=label, maximum=maximum)

    monkeypatch.setattr(sealed_module, "_compare_snapshot", observe_read)
    receipt_path = fixture.root / "final-receipt.json"
    receipt_path.write_bytes(receipt_path.read_bytes() + b" ")

    with pytest.raises(LearningFrontierInputError) as captured:
        open_sealed_evaluation(
            registry=fixture.registry,
            run_output=fixture.output,
            input_path=fixture.input_path,
        )

    assert captured.value.code == "sealed_final_receipt_replaced"
    assert "sealed gold" not in labels


def test_successful_evaluation_reads_gold_after_durable_verification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    assert fixture.output is not None
    original_read = sealed_module._compare_snapshot
    labels: list[str] = []

    def observe_read(
        path: Path,
        expected: Path,
        *,
        label: str,
        maximum: int,
    ) -> bytes:
        labels.append(label)
        return original_read(path, expected, label=label, maximum=maximum)

    monkeypatch.setattr(sealed_module, "_compare_snapshot", observe_read)

    evaluation = open_sealed_evaluation(
        registry=fixture.registry,
        run_output=fixture.output,
        input_path=fixture.input_path,
    )

    assert evaluation.sealed_input == _INPUT
    assert evaluation.gold == _GOLD
    assert labels == ["sealed output", "sealed input", "sealed gold"]


def test_evaluation_rejects_replaced_input_before_opening_gold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    assert fixture.output is not None
    original_read = sealed_module._compare_snapshot
    labels: list[str] = []

    def observe_read(
        path: Path,
        expected: Path,
        *,
        label: str,
        maximum: int,
    ) -> bytes:
        labels.append(label)
        return original_read(path, expected, label=label, maximum=maximum)

    monkeypatch.setattr(sealed_module, "_compare_snapshot", observe_read)
    fixture.input_path.write_bytes(b"replaced after execution\n")

    with pytest.raises(LearningFrontierInputError) as captured:
        open_sealed_evaluation(
            registry=fixture.registry,
            run_output=fixture.output,
            input_path=fixture.input_path,
        )

    assert captured.value.code == "sealed_artifact_snapshot_mismatch"
    assert labels == ["sealed output", "sealed input"]


def test_evaluation_rejects_input_symlink_before_opening_gold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    assert fixture.output is not None
    original_read = sealed_module._compare_snapshot
    labels: list[str] = []

    def observe_read(
        path: Path,
        expected: Path,
        *,
        label: str,
        maximum: int,
    ) -> bytes:
        labels.append(label)
        return original_read(path, expected, label=label, maximum=maximum)

    monkeypatch.setattr(sealed_module, "_compare_snapshot", observe_read)
    real_input = tmp_path / "moved-input.json"
    fixture.input_path.rename(real_input)
    fixture.input_path.symlink_to(real_input)

    with pytest.raises(LearningFrontierInputError) as captured:
        open_sealed_evaluation(
            registry=fixture.registry,
            run_output=fixture.output,
            input_path=fixture.input_path,
        )

    assert captured.value.code == "sealed_file_missing"
    assert labels == ["sealed output"]


def test_evaluation_rejects_gold_replacement_against_private_snapshot(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    assert fixture.output is not None
    fixture.gold_path.write_bytes(b'{"answers":["changed"]}\n')

    with pytest.raises(LearningFrontierInputError) as captured:
        open_sealed_evaluation(
            registry=fixture.registry,
            run_output=fixture.output,
            input_path=fixture.input_path,
        )

    assert captured.value.code == "sealed_artifact_snapshot_mismatch"


def test_execution_fsyncs_output_and_private_copy_before_final_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path, execute=False)
    expected = (
        fixture.output_path,
        fixture.root / "output.json",
        fixture.root / "final-receipt.json",
    )
    original = sealed_module.os.fsync
    synced: list[Path] = []

    def record(descriptor: int) -> None:
        info = os.fstat(descriptor)
        if stat.S_ISREG(info.st_mode):
            for path in expected:
                if path.exists() and path.stat().st_ino == info.st_ino:
                    synced.append(path)
        original(descriptor)

    monkeypatch.setattr(sealed_module.os, "fsync", record)
    output = execute_sealed_run_once(
        registry=fixture.registry,
        paths=SealedRunPaths(fixture.input_path, fixture.output_path),
        harness=fixture.harness,
    )

    assert synced == list(expected)
    verify_sealed_run_output(output, registry=fixture.registry)


@pytest.mark.parametrize("field", ("payload", "runtime_trace"))
def test_empty_execution_output_is_rejected_after_burning_claim(
    tmp_path: Path, field: str,
) -> None:
    fixture = _fixture(tmp_path, execute=False)

    def invalid(execution_input: bytes) -> SealedRunResult:
        return replace(fixture.harness.run(execution_input), **{field: b""})

    harness = sealed_module._issue_composition_harness(
        manifest=fixture.harness.manifest,
        run_profile=fixture.harness.run_profile,
        run_once=invalid,
    )
    with pytest.raises(LearningFrontierInputError) as captured:
        execute_sealed_run_once(
            registry=fixture.registry,
            paths=SealedRunPaths(fixture.input_path, fixture.output_path),
            harness=harness,
        )

    assert captured.value.code == "sealed_run_artifacts_invalid"
    assert (fixture.root / "claim.json").is_file()
    assert not fixture.output_path.exists()
    assert not (fixture.root / "final-receipt.json").exists()


def test_runner_failure_permanently_burns_the_challenge_claim(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, execute=False)
    failure = RuntimeError("composition crashed after claim")
    failing_harness = _harness(fixture.registry.challenge, failure=failure)

    with pytest.raises(RuntimeError, match="composition crashed"):
        execute_sealed_run_once(
            registry=fixture.registry,
            paths=SealedRunPaths(fixture.input_path, fixture.output_path),
            harness=failing_harness,
        )

    assert (fixture.root / "claim.json").is_file()
    assert not fixture.output_path.exists()
    with pytest.raises(LearningFrontierInputError) as captured:
        execute_sealed_run_once(
            registry=fixture.registry,
            paths=SealedRunPaths(
                fixture.input_path,
                tmp_path / "retry-output.json",
            ),
            harness=fixture.harness,
        )
    assert captured.value.code == "sealed_challenge_already_consumed"


def test_generic_callable_is_rejected_before_the_challenge_is_claimed(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path, execute=False)

    with pytest.raises(LearningFrontierInputError) as captured:
        execute_sealed_run_once(
            registry=fixture.registry,
            paths=SealedRunPaths(fixture.input_path, fixture.output_path),
            harness=lambda _: SealedRunResult(_PAYLOAD, _INVALID_TRACE),  # type: ignore[arg-type]
        )

    assert captured.value.code == "sealed_runner_invalid"
    assert not (fixture.root / "claim.json").exists()


def test_execution_harness_is_a_private_final_exact_capability(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path, execute=False)
    assert "_SealedExecutionHarness" not in sealed_module.__all__
    assert "_issue_composition_harness" not in sealed_module.__all__

    with pytest.raises(TypeError, match="final"):

        class _ForgedSubclass(sealed_module._SealedExecutionHarness):
            pass

    class _DuckHarness:
        manifest = fixture.harness.manifest
        run_profile = fixture.harness.run_profile

        @staticmethod
        def run(execution_input: bytes) -> SealedRunResult:
            return SealedRunResult(execution_input, _INVALID_TRACE)

    with pytest.raises(LearningFrontierInputError) as captured:
        execute_sealed_run_once(
            registry=fixture.registry,
            paths=SealedRunPaths(fixture.input_path, fixture.output_path),
            harness=_DuckHarness(),  # type: ignore[arg-type]
        )

    assert captured.value.code == "sealed_runner_invalid"
    assert not (fixture.root / "claim.json").exists()

    output = execute_sealed_run_once(
        registry=fixture.registry,
        paths=SealedRunPaths(fixture.input_path, fixture.output_path),
        harness=fixture.harness,  # type: ignore[arg-type]
    )

    assert type(fixture.harness) is sealed_module._SealedExecutionHarness
    assert output.payload == _PAYLOAD


@pytest.mark.parametrize(
    ("relative_path", "expected_code"),
    (
        ("authority/prepare-claim.json", "sealed_prepare_claim_replaced"),
        ("authority/registry.json", "sealed_registry_invalid"),
        ("authority/claim.json", "sealed_claim_replaced"),
        ("authority/final-receipt.json", "sealed_final_receipt_replaced"),
        ("output.json", "sealed_artifact_snapshot_mismatch"),
    ),
)
def test_durable_artifact_tampering_is_rejected(
    tmp_path: Path,
    relative_path: str,
    expected_code: str,
) -> None:
    fixture = _fixture(tmp_path)
    target = tmp_path / relative_path
    target.write_bytes(target.read_bytes() + b" ")

    with pytest.raises(LearningFrontierInputError) as captured:
        if relative_path == "authority/registry.json":
            load_sealed_registry(fixture.root)
        else:
            load_sealed_run_output(
                registry=fixture.registry,
                output_path=fixture.output_path,
            )

    assert captured.value.code == expected_code


@pytest.mark.parametrize("mutation", ["whitespace", "duplicate-key"])
def test_registry_requires_unique_canonical_json(
    tmp_path: Path,
    mutation: str,
) -> None:
    fixture = _fixture(tmp_path, execute=False)
    descriptor = fixture.root / "registry.json"
    raw = descriptor.read_bytes()
    if mutation == "whitespace":
        document = json.loads(raw)
        raw = json.dumps(document, indent=2, sort_keys=True).encode("ascii")
    else:
        raw = raw.replace(b"{", b'{"profile":"attacker",', 1)
    descriptor.write_bytes(raw)

    with pytest.raises(LearningFrontierInputError) as captured:
        load_sealed_registry(fixture.root)

    assert captured.value.code == "sealed_registry_invalid"


def test_registry_rejects_a_v1_challenge_profile(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, execute=False)
    descriptor = fixture.root / "registry.json"
    document = json.loads(descriptor.read_bytes())
    document["challenge"]["profile"] = "aichiver-learning-frontier-challenge-v1"
    descriptor.write_bytes(sealed_module._canonical_json(document))

    with pytest.raises(LearningFrontierInputError) as captured:
        load_sealed_registry(fixture.root)

    assert captured.value.code == "sealed_registry_invalid"


def test_output_rejects_a_v1_execution_manifest_profile(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    document = json.loads(fixture.output_path.read_bytes())
    document["challenge"]["manifest"]["profile"] = (
        "aichiver-learning-frontier-execution-manifest-v1"
    )
    with pytest.raises(LearningFrontierInputError) as captured:
        sealed_module._decode_output_envelope(
            sealed_module._canonical_json(document), fixture.registry, fixture.output_path,
        )

    assert captured.value.code == "sealed_output_invalid"


def test_output_rejects_noncanonical_base64_even_when_it_decodes_identically(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    document = json.loads(fixture.output_path.read_bytes())
    assert document["payload_base64"] == "YQ=="
    document["payload_base64"] = "YR=="
    with pytest.raises(LearningFrontierInputError) as captured:
        sealed_module._decode_output_envelope(
            sealed_module._canonical_json(document), fixture.registry, fixture.output_path,
        )

    assert captured.value.code == "sealed_output_invalid"


def test_registry_substitution_cannot_open_or_verify_another_registrys_output(
    tmp_path: Path,
) -> None:
    first = _fixture(tmp_path / "first", registry_id="first")
    second = _fixture(tmp_path / "second", registry_id="second")
    assert first.output is not None

    with pytest.raises(LearningFrontierInputError) as loading:
        load_sealed_run_output(
            registry=second.registry,
            output_path=first.output_path,
        )
    assert loading.value.code == "sealed_artifact_snapshot_mismatch"

    with pytest.raises(LearningFrontierInputError) as verifying:
        verify_sealed_run_output(first.output, registry=second.registry)
    assert verifying.value.code == "sealed_registry_mismatch"


def test_strict_json_integer_limit_failure_is_translated_to_domain_error(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path, execute=False)
    descriptor = fixture.root / "registry.json"
    descriptor.write_bytes(b'{"value":' + b"1" * 5_000 + b"}\n")

    with pytest.raises(LearningFrontierInputError) as captured:
        load_sealed_registry(fixture.root)

    assert captured.value.code == "sealed_registry_invalid"


def _fixture(
    base: Path,
    *,
    registry_id: str = "authority",
    execute: bool = True,
) -> _Fixture:
    base.mkdir(parents=True, exist_ok=True)
    input_path = base / "input.json"
    gold_path = base / "gold.json"
    output_path = base / "output.json"
    input_path.write_bytes(_INPUT)
    gold_path.write_bytes(_GOLD)
    challenge_id = "challenge"
    profile = RuntimeTraceRunProfile(
        challenge_id=challenge_id,
        budget=TraceBudget(max_events=2, max_bytes=64 * 1024),
        minimum_cases_per_stratum=2,
        cases=tuple(
            RuntimeCasePlan(
                kind=RuntimeEventKind.RPC_CALL,
                ordinal=ordinal,
                grouping=RuntimeGroupingFacts(RuntimeWorkload.EXTRACTION_RPC, "apex", "template"),
                scenario=RuntimeCaseScenario.MEASUREMENT,
                mode=RuntimeLearningMode.SHADOW,
                subject_id=f"operation-{ordinal}",
                oracle_facts={},
            )
            for ordinal in range(2)
        ),
    )
    manifest = ExecutionManifest(
        dataset_id="sealed-unit-dataset",
        freeze_receipt_path=str(base / "freeze-receipt.json"),
        experiment_bindings={"training_ids": ["train"]},
        rollout_policy={"mode": "disabled"},
        environment={"runner": "unit-test"},
        run_profile=profile.as_dict(),
    )
    prepare_claim = sealed_module._encode_prepare_claim(
        challenge_id=challenge_id,
        manifest=manifest,
    )
    challenge = ChallengeDescriptor(
        challenge_id=challenge_id,
        manifest=manifest,
    )
    root = base / "authority"
    root.mkdir()
    (root / "prepare-claim.json").write_bytes(prepare_claim)
    registry = initialize_sealed_registry(
        root,
        registry_id=registry_id,
        challenge=challenge,
        input_snapshot=input_path.read_bytes(),
        gold_snapshot=gold_path.read_bytes(),
        gold_path=gold_path,
        source_snapshot=rollout_source_snapshot(),
    )
    harness = _harness(challenge)
    output = (
        execute_sealed_run_once(
            registry=registry,
            paths=SealedRunPaths(input_path, output_path),
            harness=harness,
        )
        if execute
        else None
    )
    return _Fixture(
        root=root,
        input_path=input_path,
        gold_path=gold_path,
        output_path=output_path,
        registry=registry,
        output=output,
        harness=harness,
    )
