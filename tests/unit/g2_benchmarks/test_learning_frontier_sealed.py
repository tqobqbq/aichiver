from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from benchmarks.g2.learning_frontier import sealed as sealed_module
from benchmarks.g2.learning_frontier.dataset import (
    LearningFrontierInputError,
)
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
_RUN_PROFILE = b'{"profile":"frozen-runtime-census"}\n'
_PAYLOAD = b"a"
_RUNTIME_TRACE = b"b"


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
    manifest = ExecutionManifest(
        **{
            field: getattr(challenge, field)
            for field in ExecutionManifest.__dataclass_fields__
        }
    )

    def run(execution_input: bytes) -> SealedRunResult:
        assert execution_input == _INPUT
        if failure is not None:
            raise failure
        return SealedRunResult(payload=_PAYLOAD, runtime_trace=_RUNTIME_TRACE)

    return sealed_module._issue_composition_harness(
        manifest=manifest,
        run_profile=_RUN_PROFILE,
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
    "registry_sha256": registry.sha256,
    "output_sha256": output.output_sha256,
    "claim_sha256": output.claim_sha256,
    "final_receipt_sha256": output.final_receipt_sha256,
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
        "registry_sha256": fixture.registry.sha256,
        "output_sha256": fixture.output.output_sha256,
        "claim_sha256": fixture.output.claim_sha256,
        "final_receipt_sha256": fixture.output.final_receipt_sha256,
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
    original_read = sealed_module._read_content_addressed
    labels: list[str] = []

    def observe_read(
        path: Path,
        expected: str,
        *,
        label: str,
        maximum: int,
    ) -> bytes:
        labels.append(label)
        return original_read(path, expected, label=label, maximum=maximum)

    monkeypatch.setattr(sealed_module, "_read_content_addressed", observe_read)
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
    original_read = sealed_module._read_content_addressed
    labels: list[str] = []

    def observe_read(
        path: Path,
        expected: str,
        *,
        label: str,
        maximum: int,
    ) -> bytes:
        labels.append(label)
        return original_read(path, expected, label=label, maximum=maximum)

    monkeypatch.setattr(sealed_module, "_read_content_addressed", observe_read)

    evaluation = open_sealed_evaluation(
        registry=fixture.registry,
        run_output=fixture.output,
        input_path=fixture.input_path,
    )

    assert evaluation.sealed_input == _INPUT
    assert evaluation.gold == _GOLD
    assert labels == ["sealed execution input", "sealed gold"]


def test_evaluation_rejects_replaced_input_before_opening_gold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    assert fixture.output is not None
    original_read = sealed_module._read_content_addressed
    labels: list[str] = []

    def observe_read(
        path: Path,
        expected: str,
        *,
        label: str,
        maximum: int,
    ) -> bytes:
        labels.append(label)
        return original_read(path, expected, label=label, maximum=maximum)

    monkeypatch.setattr(sealed_module, "_read_content_addressed", observe_read)
    fixture.input_path.write_bytes(b"replaced after execution\n")

    with pytest.raises(LearningFrontierInputError) as captured:
        open_sealed_evaluation(
            registry=fixture.registry,
            run_output=fixture.output,
            input_path=fixture.input_path,
        )

    assert captured.value.code == "sealed_artifact_digest_mismatch"
    assert labels == ["sealed execution input"]


def test_evaluation_rejects_input_symlink_before_opening_gold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    assert fixture.output is not None
    original_read = sealed_module._read_content_addressed
    labels: list[str] = []

    def observe_read(
        path: Path,
        expected: str,
        *,
        label: str,
        maximum: int,
    ) -> bytes:
        labels.append(label)
        return original_read(path, expected, label=label, maximum=maximum)

    monkeypatch.setattr(sealed_module, "_read_content_addressed", observe_read)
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
    assert labels == []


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
            harness=lambda _: SealedRunResult(_PAYLOAD, _RUNTIME_TRACE),  # type: ignore[arg-type]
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
            return SealedRunResult(execution_input, _RUNTIME_TRACE)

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
        ("output.json", "sealed_output_invalid"),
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
    document["execution_manifest"]["profile"] = (
        "aichiver-learning-frontier-execution-manifest-v1"
    )
    fixture.output_path.write_bytes(sealed_module._canonical_json(document))

    with pytest.raises(LearningFrontierInputError) as captured:
        load_sealed_run_output(
            registry=fixture.registry,
            output_path=fixture.output_path,
        )

    assert captured.value.code == "sealed_output_invalid"


def test_output_rejects_noncanonical_base64_even_when_it_decodes_identically(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    document = json.loads(fixture.output_path.read_bytes())
    assert document["payload_base64"] == "YQ=="
    document["payload_base64"] = "YR=="
    fixture.output_path.write_bytes(
        json.dumps(
            document,
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
        + b"\n"
    )

    with pytest.raises(LearningFrontierInputError) as captured:
        load_sealed_run_output(
            registry=fixture.registry,
            output_path=fixture.output_path,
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
    assert loading.value.code == "sealed_output_invalid"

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
    challenge_id = _digest("challenge")
    manifest = ExecutionManifest(
        dataset_manifest_sha256=_digest("dataset-manifest"),
        freeze_receipt_sha256=_digest("freeze-receipt"),
        frozen_test_sha256=_digest("frozen-test"),
        f0_report_sha256=_digest("f0-report"),
        experiment_artifact_sha256=_digest("experiment-artifact"),
        experiment_bindings_sha256=_digest("experiment-bindings"),
        throughput_artifact_sha256=_digest("throughput-artifact"),
        throughput_environment_sha256=_digest("throughput-environment"),
        experiment_code_sha256=_digest("experiment-code"),
        train_input_sha256=_digest("train-input"),
        validation_input_sha256=_digest("validation-input"),
        rollout_policy_sha256=_digest("policy"),
        experiment_config_sha256=_digest("experiment-config"),
        code_sha256=_digest("code"),
        feature_schema_sha256=_digest("feature-schema"),
        model_sha256=_digest("model"),
        environment_sha256=_digest("environment"),
        run_profile_sha256=_sha256(_RUN_PROFILE),
    )
    prepare_claim = sealed_module._encode_prepare_claim(
        challenge_id=challenge_id,
        manifest=manifest,
    )
    challenge = ChallengeDescriptor(
        challenge_id=challenge_id,
        prepare_claim_sha256=_sha256(prepare_claim),
        input_sha256=_sha256(_INPUT),
        gold_sha256=_sha256(_GOLD),
        **{
            field: getattr(manifest, field)
            for field in ExecutionManifest.__dataclass_fields__
        },
    )
    root = base / "authority"
    root.mkdir()
    (root / "prepare-claim.json").write_bytes(prepare_claim)
    registry = initialize_sealed_registry(
        root,
        registry_id=registry_id,
        challenge=challenge,
        gold_path=gold_path,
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


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _digest(value: str) -> str:
    return _sha256(value.encode("ascii"))
