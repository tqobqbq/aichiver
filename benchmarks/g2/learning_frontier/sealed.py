"""Authority-frozen, gold-blind, one-shot rollout execution.

The execution process receives only a content-addressed input. Gold is opened
later by the evaluator, after the claim, output envelope, and final receipt
have all been verified against an independently loaded authority registry.

Write-once files provide fail-closed process semantics. Protecting them from
replacement by the same OS identity remains an authority-filesystem duty.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .dataset import LearningFrontierInputError


CHALLENGE_PROFILE = "aichiver-learning-frontier-challenge-v2"
EXECUTION_MANIFEST_PROFILE = "aichiver-learning-frontier-execution-manifest-v2"
SEALED_PREPARE_CLAIM_PROFILE = "aichiver-learning-frontier-prepare-claim-v1"
SEALED_GOLD_INDEX_PROFILE = "aichiver-learning-frontier-gold-index-v1"
SEALED_REGISTRY_PROFILE = "aichiver-learning-frontier-sealed-registry-v1"
SEALED_CLAIM_PROFILE = "aichiver-learning-frontier-sealed-claim-v1"
SEALED_FINAL_RECEIPT_PROFILE = "aichiver-learning-frontier-sealed-final-receipt-v1"
SEALED_OUTPUT_PROFILE = "aichiver-learning-frontier-sealed-run-output-v1"

MAX_SEALED_INPUT_BYTES = 256 * 1024 * 1024
MAX_SEALED_GOLD_BYTES = 256 * 1024 * 1024
MAX_SEALED_PAYLOAD_BYTES = 256 * 1024 * 1024
MAX_SEALED_RUNTIME_TRACE_BYTES = 64 * 1024 * 1024
MAX_SEALED_RUN_PROFILE_BYTES = 16 * 1024 * 1024
MAX_SEALED_OUTPUT_ENVELOPE_BYTES = 800 * 1024 * 1024
MAX_SEALED_AUTHORITY_DOCUMENT_BYTES = 1024 * 1024

_REGISTRY_DESCRIPTOR = "registry.json"
_PREPARE_CLAIM = "prepare-claim.json"
_GOLD_INDEX = "gold-index.json"
_CLAIM = "claim.json"
_FINAL_RECEIPT = "final-receipt.json"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_JSON_DEPTH = 64

_CHALLENGE_FIELDS = {
    "profile",
    "challenge_id",
    "prepare_claim_sha256",
    "dataset_manifest_sha256",
    "freeze_receipt_sha256",
    "frozen_test_sha256",
    "f0_report_sha256",
    "experiment_artifact_sha256",
    "experiment_bindings_sha256",
    "throughput_artifact_sha256",
    "throughput_environment_sha256",
    "experiment_code_sha256",
    "train_input_sha256",
    "validation_input_sha256",
    "input_sha256",
    "gold_sha256",
    "rollout_policy_sha256",
    "experiment_config_sha256",
    "code_sha256",
    "feature_schema_sha256",
    "model_sha256",
    "environment_sha256",
    "run_profile_sha256",
}
_MANIFEST_FIELDS = {
    "profile",
    "dataset_manifest_sha256",
    "freeze_receipt_sha256",
    "frozen_test_sha256",
    "f0_report_sha256",
    "experiment_artifact_sha256",
    "experiment_bindings_sha256",
    "throughput_artifact_sha256",
    "throughput_environment_sha256",
    "experiment_code_sha256",
    "train_input_sha256",
    "validation_input_sha256",
    "rollout_policy_sha256",
    "experiment_config_sha256",
    "code_sha256",
    "feature_schema_sha256",
    "model_sha256",
    "environment_sha256",
    "run_profile_sha256",
}
_PREPARE_CLAIM_FIELDS = {
    "profile",
    "challenge_id",
    "execution_manifest_sha256",
    *(_MANIFEST_FIELDS - {"profile"}),
}


@dataclass(frozen=True, slots=True)
class ChallengeDescriptor:
    """The authority-owned definition of the registry's only challenge."""

    challenge_id: str
    prepare_claim_sha256: str
    dataset_manifest_sha256: str
    freeze_receipt_sha256: str
    frozen_test_sha256: str
    f0_report_sha256: str
    experiment_artifact_sha256: str
    experiment_bindings_sha256: str
    throughput_artifact_sha256: str
    throughput_environment_sha256: str
    experiment_code_sha256: str
    train_input_sha256: str
    validation_input_sha256: str
    input_sha256: str
    gold_sha256: str
    rollout_policy_sha256: str
    experiment_config_sha256: str
    code_sha256: str
    feature_schema_sha256: str
    model_sha256: str
    environment_sha256: str
    run_profile_sha256: str

    def as_dict(self) -> dict[str, str]:
        return {
            "profile": CHALLENGE_PROFILE,
            "challenge_id": self.challenge_id,
            "prepare_claim_sha256": self.prepare_claim_sha256,
            "dataset_manifest_sha256": self.dataset_manifest_sha256,
            "freeze_receipt_sha256": self.freeze_receipt_sha256,
            "frozen_test_sha256": self.frozen_test_sha256,
            "f0_report_sha256": self.f0_report_sha256,
            "experiment_artifact_sha256": self.experiment_artifact_sha256,
            "experiment_bindings_sha256": self.experiment_bindings_sha256,
            "throughput_artifact_sha256": self.throughput_artifact_sha256,
            "throughput_environment_sha256": self.throughput_environment_sha256,
            "experiment_code_sha256": self.experiment_code_sha256,
            "train_input_sha256": self.train_input_sha256,
            "validation_input_sha256": self.validation_input_sha256,
            "input_sha256": self.input_sha256,
            "gold_sha256": self.gold_sha256,
            "rollout_policy_sha256": self.rollout_policy_sha256,
            "experiment_config_sha256": self.experiment_config_sha256,
            "code_sha256": self.code_sha256,
            "feature_schema_sha256": self.feature_schema_sha256,
            "model_sha256": self.model_sha256,
            "environment_sha256": self.environment_sha256,
            "run_profile_sha256": self.run_profile_sha256,
        }

    @property
    def sha256(self) -> str:
        return _digest(_canonical_json(self.as_dict()))


@dataclass(frozen=True, slots=True)
class ExecutionManifest:
    """Artifacts measured and frozen by the composition-owned harness."""

    dataset_manifest_sha256: str
    freeze_receipt_sha256: str
    frozen_test_sha256: str
    f0_report_sha256: str
    experiment_artifact_sha256: str
    experiment_bindings_sha256: str
    throughput_artifact_sha256: str
    throughput_environment_sha256: str
    experiment_code_sha256: str
    train_input_sha256: str
    validation_input_sha256: str
    rollout_policy_sha256: str
    experiment_config_sha256: str
    code_sha256: str
    feature_schema_sha256: str
    model_sha256: str
    environment_sha256: str
    run_profile_sha256: str

    def as_dict(self) -> dict[str, str]:
        return {
            "profile": EXECUTION_MANIFEST_PROFILE,
            "dataset_manifest_sha256": self.dataset_manifest_sha256,
            "freeze_receipt_sha256": self.freeze_receipt_sha256,
            "frozen_test_sha256": self.frozen_test_sha256,
            "f0_report_sha256": self.f0_report_sha256,
            "experiment_artifact_sha256": self.experiment_artifact_sha256,
            "experiment_bindings_sha256": self.experiment_bindings_sha256,
            "throughput_artifact_sha256": self.throughput_artifact_sha256,
            "throughput_environment_sha256": self.throughput_environment_sha256,
            "experiment_code_sha256": self.experiment_code_sha256,
            "train_input_sha256": self.train_input_sha256,
            "validation_input_sha256": self.validation_input_sha256,
            "rollout_policy_sha256": self.rollout_policy_sha256,
            "experiment_config_sha256": self.experiment_config_sha256,
            "code_sha256": self.code_sha256,
            "feature_schema_sha256": self.feature_schema_sha256,
            "model_sha256": self.model_sha256,
            "environment_sha256": self.environment_sha256,
            "run_profile_sha256": self.run_profile_sha256,
        }


@dataclass(frozen=True, slots=True)
class SealedRunResult:
    """Gold-free artifacts emitted by one composition-owned harness run."""

    payload: bytes
    runtime_trace: bytes


_COMPOSITION_HARNESS_TOKEN = object()


class _SealedExecutionHarness:
    """Final capability issued only by the application composition root."""

    __slots__ = ("_manifest", "_run_profile", "_run_once")

    def __init_subclass__(cls, **kwargs: object) -> None:
        raise TypeError("sealed execution harness is final")

    def __init__(
        self,
        *,
        token: object,
        manifest: ExecutionManifest,
        run_profile: bytes,
        run_once: Callable[[bytes], SealedRunResult],
    ) -> None:
        if token is not _COMPOSITION_HARNESS_TOKEN:
            raise TypeError("sealed execution harness requires composition authority")
        self._manifest = manifest
        self._run_profile = run_profile
        self._run_once = run_once

    @property
    def manifest(self) -> ExecutionManifest:
        return self._manifest

    @property
    def run_profile(self) -> bytes:
        return self._run_profile

    def run(self, execution_input: bytes) -> SealedRunResult:
        return self._run_once(execution_input)


def _issue_composition_harness(
    *,
    manifest: ExecutionManifest,
    run_profile: bytes,
    run_once: Callable[[bytes], SealedRunResult],
) -> _SealedExecutionHarness:
    """Private factory used by the fixed application composition module."""

    if type(manifest) is not ExecutionManifest or type(run_profile) is not bytes:
        raise TypeError("composition harness bindings have the wrong type")
    if not callable(run_once):
        raise TypeError("composition harness implementation must be callable")
    return _SealedExecutionHarness(
        token=_COMPOSITION_HARNESS_TOKEN,
        manifest=manifest,
        run_profile=run_profile,
        run_once=run_once,
    )


@dataclass(frozen=True, slots=True)
class _SealedRunArtifacts:
    payload: bytes
    runtime_trace: bytes
    run_profile: bytes
    manifest: ExecutionManifest


@dataclass(frozen=True, slots=True)
class SealedRegistry:
    """Independently loadable authority identity for exactly one challenge."""

    root: str
    registry_id: str
    challenge: ChallengeDescriptor
    gold_index_sha256: str
    descriptor_sha256: str

    def as_dict(self) -> dict[str, str]:
        return {
            "profile": SEALED_REGISTRY_PROFILE,
            "root": self.root,
            "registry_id": self.registry_id,
            "challenge_id": self.challenge.challenge_id,
            "challenge_sha256": self.challenge.sha256,
            "gold_index_sha256": self.gold_index_sha256,
            "descriptor_sha256": self.descriptor_sha256,
        }

    @property
    def sha256(self) -> str:
        return _digest(_canonical_json(self.as_dict()))


@dataclass(frozen=True, slots=True)
class SealedRunPaths:
    input_path: str | Path
    output_path: str | Path


@dataclass(frozen=True, slots=True)
class SealedRunOutput:
    """Durable gold-free output handle safe to return from the runner process."""

    registry: SealedRegistry
    challenge: ChallengeDescriptor
    challenge_sha256: str
    claim_sha256: str
    final_receipt_sha256: str
    output_path: str
    output_sha256: str
    payload_sha256: str
    runtime_trace_sha256: str
    run_profile_sha256: str
    payload: bytes
    runtime_trace: bytes
    run_profile: bytes

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": SEALED_OUTPUT_PROFILE,
            "registry": self.registry.as_dict(),
            "challenge": self.challenge.as_dict(),
            "challenge_sha256": self.challenge_sha256,
            "claim_sha256": self.claim_sha256,
            "final_receipt_sha256": self.final_receipt_sha256,
            "output_path": self.output_path,
            "output_sha256": self.output_sha256,
            "payload_sha256": self.payload_sha256,
            "runtime_trace_sha256": self.runtime_trace_sha256,
            "run_profile_sha256": self.run_profile_sha256,
        }


@dataclass(frozen=True, slots=True)
class SealedEvaluationInput:
    """Evaluator-only result created after all durable run facts verify."""

    run_output: SealedRunOutput
    sealed_input: bytes
    gold: bytes

    @property
    def challenge(self) -> ChallengeDescriptor:
        return self.run_output.challenge


def initialize_sealed_registry(
    path: str | Path,
    *,
    registry_id: str,
    challenge: ChallengeDescriptor,
    gold_path: str | Path,
) -> SealedRegistry:
    """Freeze gold location first, then close a fresh single-challenge root.

    Both writes use ``O_EXCL``. A failure after the gold-index write leaves a
    permanently unusable root; initialization is intentionally not idempotent.
    """

    identifier = _required_text(registry_id, label="registry_id")
    _validate_challenge(challenge)
    root = Path(path).resolve()
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        _raise("sealed_registry_unwritable", f"cannot create sealed registry: {exc}")
    _verify_prepare_claim(root, challenge)
    gold = _canonical_existing_path(gold_path, label="sealed gold")
    if gold == root or root in gold.parents:
        _raise("sealed_gold_index_invalid", "gold must stay outside the registry root")
    _read_content_addressed(
        gold,
        challenge.gold_sha256,
        label="sealed gold",
        maximum=MAX_SEALED_GOLD_BYTES,
    )
    index_bytes = _canonical_json(_gold_index_document(identifier, challenge, gold))
    _write_once(
        root / _GOLD_INDEX,
        index_bytes,
        exists_code="sealed_registry_already_initialized",
        unwritable_code="sealed_registry_unwritable",
    )
    index_sha256 = _digest(index_bytes)
    descriptor_bytes = _canonical_json(
        _registry_document(root, identifier, challenge, index_sha256)
    )
    _write_once(
        root / _REGISTRY_DESCRIPTOR,
        descriptor_bytes,
        exists_code="sealed_registry_already_initialized",
        unwritable_code="sealed_registry_unwritable",
    )
    return SealedRegistry(
        str(root), identifier, challenge, index_sha256, _digest(descriptor_bytes)
    )


def load_sealed_registry(path: str | Path) -> SealedRegistry:
    """Load a registry from canonical authority bytes in a new process."""

    root = Path(path).resolve()
    raw = _read_regular(
        root / _REGISTRY_DESCRIPTOR,
        label="sealed registry descriptor",
        maximum=MAX_SEALED_AUTHORITY_DOCUMENT_BYTES,
        code="sealed_registry_invalid",
    )
    document = _decode_canonical_object(raw, code="sealed_registry_invalid")
    _fields(
        document,
        {
            "profile",
            "root",
            "registry_id",
            "challenge",
            "challenge_sha256",
            "gold_index_sha256",
        },
        code="sealed_registry_invalid",
        label="registry descriptor",
    )
    if document["profile"] != SEALED_REGISTRY_PROFILE or document["root"] != str(root):
        _raise("sealed_registry_invalid", "registry profile/root is not canonical")
    challenge = _decode_challenge(document["challenge"], code="sealed_registry_invalid")
    if document["challenge_sha256"] != challenge.sha256:
        _raise("sealed_registry_invalid", "registry challenge digest is invalid")
    registry = SealedRegistry(
        str(root),
        _required_text(document["registry_id"], label="registry_id"),
        challenge,
        _sha(document["gold_index_sha256"], label="gold_index_sha256", code="sealed_registry_invalid"),
        _digest(raw),
    )
    _validate_registry(registry)
    _decode_gold_index(registry)
    return registry


def execute_sealed_run_once(
    *,
    registry: SealedRegistry,
    paths: SealedRunPaths,
    harness: _SealedExecutionHarness | None,
) -> SealedRunOutput:
    """Claim, run gold-blind, durably seal output, then write final receipt."""

    root = _validate_registry(registry)
    input_path, output_path = _validate_run_paths(paths, root)
    if harness is None:
        _raise("sealed_runner_unavailable", "no composition-owned sealed harness is installed")
    if type(harness) is not _SealedExecutionHarness:
        _raise("sealed_runner_invalid", "sealed execution rejects callable/plugin runners")
    manifest = harness.manifest
    run_profile = harness.run_profile
    preflight = _SealedRunArtifacts(b"", b"", run_profile, manifest)
    _validate_run_artifacts(preflight, registry.challenge, allow_empty_run=True)

    claim_bytes = _canonical_json(_claim_sealed_run_once(registry))
    execution_input = _read_content_addressed(
        input_path,
        registry.challenge.input_sha256,
        label="sealed execution input",
        maximum=MAX_SEALED_INPUT_BYTES,
    )
    result = harness.run(execution_input)
    if type(result) is not SealedRunResult:
        _raise("sealed_run_artifacts_invalid", "harness returned the wrong result type")
    artifacts = _SealedRunArtifacts(result.payload, result.runtime_trace, run_profile, manifest)
    _validate_run_artifacts(artifacts, registry.challenge)
    envelope = _output_envelope(registry, artifacts)
    if len(envelope) > MAX_SEALED_OUTPUT_ENVELOPE_BYTES:
        _raise("sealed_output_too_large", "sealed output envelope exceeds its byte bound")
    _write_once(
        output_path,
        envelope,
        exists_code="sealed_output_exists",
        unwritable_code="sealed_output_unwritable",
    )
    receipt_bytes = _canonical_json(
        _final_receipt(
            registry,
            claim_sha256=_digest(claim_bytes),
            output_sha256=_digest(envelope),
            artifacts=artifacts,
        )
    )
    _write_once(
        root / _FINAL_RECEIPT,
        receipt_bytes,
        exists_code="sealed_final_receipt_exists",
        unwritable_code="sealed_registry_unwritable",
    )
    return _run_output(
        registry,
        output_path,
        artifacts,
        output_sha256=_digest(envelope),
        claim_sha256=_digest(claim_bytes),
        receipt_sha256=_digest(receipt_bytes),
    )


def load_sealed_run_output(
    *,
    registry: SealedRegistry,
    output_path: str | Path,
) -> SealedRunOutput:
    """Strictly reconstruct and verify a durable output in another process."""

    root = _validate_registry(registry)
    path = _canonical_output_path(output_path, root=root, must_exist=True)
    envelope = _read_regular(
        path,
        label="sealed output envelope",
        maximum=MAX_SEALED_OUTPUT_ENVELOPE_BYTES,
        code="sealed_output_invalid",
    )
    artifacts = _decode_output_envelope(envelope, registry)
    claim = _read_exact(
        root / _CLAIM,
        _canonical_json(_claim_document(registry)),
        missing_code="sealed_claim_missing",
        replaced_code="sealed_claim_replaced",
    )
    receipt_expected = _canonical_json(
        _final_receipt(
            registry,
            claim_sha256=_digest(claim),
            output_sha256=_digest(envelope),
            artifacts=artifacts,
        )
    )
    receipt = _read_exact(
        root / _FINAL_RECEIPT,
        receipt_expected,
        missing_code="sealed_final_receipt_missing",
        replaced_code="sealed_final_receipt_replaced",
    )
    result = _run_output(
        registry,
        path,
        artifacts,
        output_sha256=_digest(envelope),
        claim_sha256=_digest(claim),
        receipt_sha256=_digest(receipt),
    )
    verify_sealed_run_output(result, registry=registry)
    return result


def verify_sealed_run_output(
    output: SealedRunOutput,
    *,
    registry: SealedRegistry,
) -> None:
    """Verify an output against an independent authority registry handle."""

    if type(output) is not SealedRunOutput:
        _raise("sealed_output_invalid", "sealed output has the wrong type")
    if type(registry) is not SealedRegistry or registry != output.registry:
        _raise("sealed_registry_mismatch", "output belongs to another registry")
    root = _validate_registry(registry)
    challenge = registry.challenge
    if output.challenge != challenge or output.challenge_sha256 != challenge.sha256:
        _raise("sealed_output_invalid", "output challenge does not match registry")
    claim = _read_exact(
        root / _CLAIM,
        _canonical_json(_claim_document(registry)),
        missing_code="sealed_claim_missing",
        replaced_code="sealed_claim_replaced",
    )
    if _digest(claim) != output.claim_sha256:
        _raise("sealed_claim_replaced", "claim digest changed")
    artifacts = _SealedRunArtifacts(
        output.payload,
        output.runtime_trace,
        output.run_profile,
        _manifest_from_challenge(challenge),
    )
    _validate_run_artifacts(artifacts, challenge)
    if (
        _digest(output.payload) != output.payload_sha256
        or _digest(output.runtime_trace) != output.runtime_trace_sha256
        or _digest(output.run_profile) != output.run_profile_sha256
    ):
        _raise("sealed_output_invalid", "output artifact digest changed")
    path = _canonical_output_path(output.output_path, root=root, must_exist=True)
    envelope = _read_regular(
        path,
        label="sealed output envelope",
        maximum=MAX_SEALED_OUTPUT_ENVELOPE_BYTES,
        code="sealed_output_invalid",
    )
    expected_envelope = _output_envelope(registry, artifacts)
    if envelope != expected_envelope or _digest(envelope) != output.output_sha256:
        _raise("sealed_output_invalid", "sealed output envelope changed")
    receipt_expected = _canonical_json(
        _final_receipt(
            registry,
            claim_sha256=output.claim_sha256,
            output_sha256=output.output_sha256,
            artifacts=artifacts,
        )
    )
    receipt = _read_exact(
        root / _FINAL_RECEIPT,
        receipt_expected,
        missing_code="sealed_final_receipt_missing",
        replaced_code="sealed_final_receipt_replaced",
    )
    if _digest(receipt) != output.final_receipt_sha256:
        _raise("sealed_final_receipt_replaced", "final receipt digest changed")


def open_sealed_evaluation(
    *,
    registry: SealedRegistry,
    run_output: SealedRunOutput,
    input_path: str | Path,
) -> SealedEvaluationInput:
    """Verify the durable run, then open bound input facts and indexed gold."""

    verify_sealed_run_output(run_output, registry=registry)
    root = _validate_registry(registry)
    input_file = _canonical_existing_path(
        input_path,
        label="sealed execution input",
    )
    if input_file == root or root in input_file.parents:
        _raise(
            "sealed_file_layout_invalid",
            "sealed evaluation input must stay outside the registry",
        )
    sealed_input = _read_content_addressed(
        input_file,
        registry.challenge.input_sha256,
        label="sealed execution input",
        maximum=MAX_SEALED_INPUT_BYTES,
    )
    gold_path = _decode_gold_index(registry)
    gold = _read_content_addressed(
        gold_path,
        registry.challenge.gold_sha256,
        label="sealed gold",
        maximum=MAX_SEALED_GOLD_BYTES,
    )
    return SealedEvaluationInput(run_output, sealed_input, gold)


def verify_sealed_evaluation(
    evaluation: SealedEvaluationInput,
    *,
    registry: SealedRegistry,
) -> None:
    if type(evaluation) is not SealedEvaluationInput:
        _raise("sealed_evaluation_invalid", "sealed evaluation has the wrong type")
    verify_sealed_run_output(evaluation.run_output, registry=registry)
    if (
        not isinstance(evaluation.sealed_input, bytes)
        or _digest(evaluation.sealed_input) != registry.challenge.input_sha256
        or not isinstance(evaluation.gold, bytes)
        or _digest(evaluation.gold) != registry.challenge.gold_sha256
    ):
        _raise(
            "sealed_evaluation_invalid",
            "evaluation input/gold does not match authority",
        )


def _claim_sealed_run_once(registry: SealedRegistry) -> dict[str, object]:
    root = _validate_registry(registry)
    document = _claim_document(registry)
    _write_once(
        root / _CLAIM,
        _canonical_json(document),
        exists_code="sealed_challenge_already_consumed",
        unwritable_code="sealed_registry_unwritable",
    )
    return document


def _gold_index_document(
    registry_id: str,
    challenge: ChallengeDescriptor,
    gold_path: Path,
) -> dict[str, str]:
    return {
        "profile": SEALED_GOLD_INDEX_PROFILE,
        "registry_id": registry_id,
        "challenge_id": challenge.challenge_id,
        "challenge_sha256": challenge.sha256,
        "gold_sha256": challenge.gold_sha256,
        "gold_path": str(gold_path),
    }


def _registry_document(
    root: Path,
    registry_id: str,
    challenge: ChallengeDescriptor,
    gold_index_sha256: str,
) -> dict[str, object]:
    return {
        "profile": SEALED_REGISTRY_PROFILE,
        "root": str(root),
        "registry_id": registry_id,
        "challenge": challenge.as_dict(),
        "challenge_sha256": challenge.sha256,
        "gold_index_sha256": gold_index_sha256,
    }


def _claim_document(registry: SealedRegistry) -> dict[str, str]:
    return {
        "profile": SEALED_CLAIM_PROFILE,
        "registry_id": registry.registry_id,
        "registry_descriptor_sha256": registry.descriptor_sha256,
        "gold_index_sha256": registry.gold_index_sha256,
        "challenge_id": registry.challenge.challenge_id,
        "challenge_sha256": registry.challenge.sha256,
    }


def _final_receipt(
    registry: SealedRegistry,
    *,
    claim_sha256: str,
    output_sha256: str,
    artifacts: _SealedRunArtifacts,
) -> dict[str, object]:
    return {
        "profile": SEALED_FINAL_RECEIPT_PROFILE,
        "registry_sha256": registry.sha256,
        "gold_index_sha256": registry.gold_index_sha256,
        "challenge_id": registry.challenge.challenge_id,
        "challenge_sha256": registry.challenge.sha256,
        "claim_sha256": claim_sha256,
        "output_sha256": output_sha256,
        "payload_sha256": _digest(artifacts.payload),
        "runtime_trace_sha256": _digest(artifacts.runtime_trace),
        "run_profile_sha256": _digest(artifacts.run_profile),
        "execution_manifest": artifacts.manifest.as_dict(),
    }


def _output_envelope(registry: SealedRegistry, artifacts: _SealedRunArtifacts) -> bytes:
    return _canonical_json(
        {
            "profile": SEALED_OUTPUT_PROFILE,
            "registry_sha256": registry.sha256,
            "challenge": registry.challenge.as_dict(),
            "challenge_sha256": registry.challenge.sha256,
            "execution_manifest": artifacts.manifest.as_dict(),
            "payload_sha256": _digest(artifacts.payload),
            "runtime_trace_sha256": _digest(artifacts.runtime_trace),
            "run_profile_sha256": _digest(artifacts.run_profile),
            "payload_base64": base64.b64encode(artifacts.payload).decode("ascii"),
            "runtime_trace_base64": base64.b64encode(artifacts.runtime_trace).decode("ascii"),
            "run_profile_base64": base64.b64encode(artifacts.run_profile).decode("ascii"),
        }
    )


def _decode_output_envelope(raw: bytes, registry: SealedRegistry) -> _SealedRunArtifacts:
    payload = _decode_canonical_object(raw, code="sealed_output_invalid")
    _fields(
        payload,
        {
            "profile",
            "registry_sha256",
            "challenge",
            "challenge_sha256",
            "execution_manifest",
            "payload_sha256",
            "runtime_trace_sha256",
            "run_profile_sha256",
            "payload_base64",
            "runtime_trace_base64",
            "run_profile_base64",
        },
        code="sealed_output_invalid",
        label="sealed output envelope",
    )
    if payload["profile"] != SEALED_OUTPUT_PROFILE or payload["registry_sha256"] != registry.sha256:
        _raise("sealed_output_invalid", "output profile/registry binding is invalid")
    challenge = _decode_challenge(payload["challenge"], code="sealed_output_invalid")
    if challenge != registry.challenge or payload["challenge_sha256"] != challenge.sha256:
        _raise("sealed_output_invalid", "output challenge binding is invalid")
    manifest = _decode_manifest(payload["execution_manifest"], code="sealed_output_invalid")
    artifacts = _SealedRunArtifacts(
        _decode_base64(payload["payload_base64"], label="payload", maximum=MAX_SEALED_PAYLOAD_BYTES),
        _decode_base64(payload["runtime_trace_base64"], label="runtime trace", maximum=MAX_SEALED_RUNTIME_TRACE_BYTES),
        _decode_base64(payload["run_profile_base64"], label="run profile", maximum=MAX_SEALED_RUN_PROFILE_BYTES),
        manifest,
    )
    _validate_run_artifacts(artifacts, registry.challenge)
    for name, data in (
        ("payload", artifacts.payload),
        ("runtime_trace", artifacts.runtime_trace),
        ("run_profile", artifacts.run_profile),
    ):
        if payload[f"{name.replace(' ', '_')}_sha256"] != _digest(data):
            _raise("sealed_output_invalid", f"{name} digest is invalid")
    return artifacts


def _run_output(
    registry: SealedRegistry,
    output_path: Path,
    artifacts: _SealedRunArtifacts,
    *,
    output_sha256: str,
    claim_sha256: str,
    receipt_sha256: str,
) -> SealedRunOutput:
    challenge = registry.challenge
    return SealedRunOutput(
        registry=registry,
        challenge=challenge,
        challenge_sha256=challenge.sha256,
        claim_sha256=claim_sha256,
        final_receipt_sha256=receipt_sha256,
        output_path=str(output_path),
        output_sha256=output_sha256,
        payload_sha256=_digest(artifacts.payload),
        runtime_trace_sha256=_digest(artifacts.runtime_trace),
        run_profile_sha256=_digest(artifacts.run_profile),
        payload=artifacts.payload,
        runtime_trace=artifacts.runtime_trace,
        run_profile=artifacts.run_profile,
    )


def _manifest_from_challenge(challenge: ChallengeDescriptor) -> ExecutionManifest:
    return ExecutionManifest(
        **{
            name: getattr(challenge, name)
            for name in _MANIFEST_FIELDS - {"profile"}
        }
    )


def _encode_prepare_claim(
    *,
    challenge_id: str,
    manifest: ExecutionManifest,
) -> bytes:
    _sha(
        challenge_id,
        label="challenge_id",
        code="sealed_prepare_claim_invalid",
    )
    _validate_manifest(manifest, code="sealed_prepare_claim_invalid")
    manifest_document = manifest.as_dict()
    return _canonical_json(
        {
            "profile": SEALED_PREPARE_CLAIM_PROFILE,
            "challenge_id": challenge_id,
            "execution_manifest_sha256": _digest(
                _canonical_json(manifest_document)
            ),
            **{
                field: manifest_document[field]
                for field in _MANIFEST_FIELDS - {"profile"}
            },
        }
    )


def _verify_prepare_claim(
    root: Path,
    challenge: ChallengeDescriptor,
) -> bytes:
    raw = _read_regular(
        root / _PREPARE_CLAIM,
        label="sealed prepare claim",
        maximum=MAX_SEALED_AUTHORITY_DOCUMENT_BYTES,
        code="sealed_prepare_claim_invalid",
    )
    if _digest(raw) != challenge.prepare_claim_sha256:
        _raise(
            "sealed_prepare_claim_replaced",
            "sealed prepare claim digest changed",
        )
    payload = _decode_canonical_object(raw, code="sealed_prepare_claim_invalid")
    _fields(
        payload,
        _PREPARE_CLAIM_FIELDS,
        code="sealed_prepare_claim_invalid",
        label="sealed prepare claim",
    )
    if payload["profile"] != SEALED_PREPARE_CLAIM_PROFILE:
        _raise("sealed_prepare_claim_invalid", "prepare claim profile is unsupported")
    manifest = _manifest_from_challenge(challenge)
    expected = json.loads(_encode_prepare_claim(
        challenge_id=challenge.challenge_id,
        manifest=manifest,
    ))
    if payload != expected:
        _raise(
            "sealed_prepare_claim_invalid",
            "prepare claim differs from the registered challenge",
        )
    return raw


def _validate_run_artifacts(
    artifacts: _SealedRunArtifacts,
    challenge: ChallengeDescriptor,
    *,
    allow_empty_run: bool = False,
) -> None:
    if (
        type(artifacts) is not _SealedRunArtifacts
        or not isinstance(artifacts.payload, bytes)
        or not isinstance(artifacts.runtime_trace, bytes)
        or not isinstance(artifacts.run_profile, bytes)
        or type(artifacts.manifest) is not ExecutionManifest
    ):
        _raise("sealed_run_artifacts_invalid", "harness returned invalid artifacts")
    for label, data, maximum in (
        ("payload", artifacts.payload, MAX_SEALED_PAYLOAD_BYTES),
        ("runtime trace", artifacts.runtime_trace, MAX_SEALED_RUNTIME_TRACE_BYTES),
        ("run profile", artifacts.run_profile, MAX_SEALED_RUN_PROFILE_BYTES),
    ):
        if len(data) > maximum:
            _raise("sealed_run_artifacts_invalid", f"{label} exceeds its byte bound")
        if not allow_empty_run and not data:
            _raise("sealed_run_artifacts_invalid", f"{label} must not be empty")
    if not artifacts.run_profile:
        _raise("sealed_run_artifacts_invalid", "run profile must not be empty")
    if _digest(artifacts.run_profile) != challenge.run_profile_sha256:
        _raise("sealed_run_binding_mismatch", "harness used another run profile")
    _validate_manifest(artifacts.manifest, code="sealed_run_artifacts_invalid")
    for label, value in artifacts.manifest.as_dict().items():
        if label != "profile" and value != getattr(challenge, label):
            _raise("sealed_run_binding_mismatch", f"harness binding differs: {label}")


def _validate_challenge(challenge: ChallengeDescriptor) -> None:
    if type(challenge) is not ChallengeDescriptor:
        _raise("sealed_challenge_invalid", "challenge has the wrong type")
    for label, value in challenge.as_dict().items():
        if label != "profile":
            _sha(value, label=label, code="sealed_challenge_invalid")


def _validate_manifest(manifest: ExecutionManifest, *, code: str) -> None:
    if type(manifest) is not ExecutionManifest:
        _raise(code, "execution manifest has the wrong type")
    for label, value in manifest.as_dict().items():
        if label != "profile":
            _sha(value, label=label, code=code)


def _validate_registry(registry: SealedRegistry) -> Path:
    if type(registry) is not SealedRegistry:
        _raise("sealed_registry_invalid", "registry has the wrong type")
    _validate_challenge(registry.challenge)
    root = Path(registry.root)
    if not root.is_absolute() or root.resolve() != root:
        _raise("sealed_registry_invalid", "registry root must stay canonical")
    _verify_prepare_claim(root, registry.challenge)
    _sha(registry.gold_index_sha256, label="gold_index_sha256", code="sealed_registry_invalid")
    expected = _canonical_json(
        _registry_document(root, registry.registry_id, registry.challenge, registry.gold_index_sha256)
    )
    descriptor = _read_exact(
        root / _REGISTRY_DESCRIPTOR,
        expected,
        missing_code="sealed_registry_invalid",
        replaced_code="sealed_registry_replaced",
    )
    if _digest(descriptor) != registry.descriptor_sha256:
        _raise("sealed_registry_replaced", "registry descriptor digest changed")
    index = _read_regular(
        root / _GOLD_INDEX,
        label="sealed gold index",
        maximum=MAX_SEALED_AUTHORITY_DOCUMENT_BYTES,
        code="sealed_gold_index_missing",
    )
    if _digest(index) != registry.gold_index_sha256:
        _raise("sealed_gold_index_replaced", "sealed gold index digest changed")
    return root


def _decode_gold_index(registry: SealedRegistry) -> Path:
    root = _validate_registry(registry)
    raw = _read_regular(
        root / _GOLD_INDEX,
        label="sealed gold index",
        maximum=MAX_SEALED_AUTHORITY_DOCUMENT_BYTES,
        code="sealed_gold_index_missing",
    )
    payload = _decode_canonical_object(raw, code="sealed_gold_index_invalid")
    _fields(
        payload,
        {"profile", "registry_id", "challenge_id", "challenge_sha256", "gold_sha256", "gold_path"},
        code="sealed_gold_index_invalid",
        label="sealed gold index",
    )
    challenge = registry.challenge
    if (
        payload["profile"] != SEALED_GOLD_INDEX_PROFILE
        or payload["registry_id"] != registry.registry_id
        or payload["challenge_id"] != challenge.challenge_id
        or payload["challenge_sha256"] != challenge.sha256
        or payload["gold_sha256"] != challenge.gold_sha256
    ):
        _raise("sealed_gold_index_invalid", "gold index binding is invalid")
    path = Path(_required_text(payload["gold_path"], label="gold_path"))
    if not path.is_absolute() or path.resolve() != path or path == root or root in path.parents:
        _raise("sealed_gold_index_invalid", "gold index path is not canonical")
    return path


def _validate_run_paths(paths: SealedRunPaths, root: Path) -> tuple[Path, Path]:
    if type(paths) is not SealedRunPaths:
        _raise("sealed_file_layout_invalid", "sealed run paths have the wrong type")
    input_path = _canonical_existing_path(paths.input_path, label="sealed execution input")
    output_path = _canonical_output_path(paths.output_path, root=root, must_exist=False)
    if input_path == output_path or input_path == root or root in input_path.parents:
        _raise("sealed_file_layout_invalid", "input/output must be separate and outside registry")
    return input_path, output_path


def _canonical_existing_path(path: str | Path, *, label: str) -> Path:
    raw = Path(path)
    resolved = raw.resolve()
    if raw.is_symlink() or not resolved.is_file():
        _raise("sealed_file_missing", f"{label} must be a regular non-symlink file")
    return resolved


def _canonical_output_path(path: str | Path, *, root: Path, must_exist: bool) -> Path:
    raw = Path(path)
    if not raw.is_absolute():
        _raise("sealed_output_invalid", "sealed output path must be absolute")
    resolved = raw.resolve()
    if raw.is_symlink() or resolved == root or root in resolved.parents:
        _raise("sealed_output_invalid", "sealed output path is not canonical/outside authority")
    if must_exist:
        if not resolved.is_file():
            _raise("sealed_output_invalid", "sealed output is unavailable")
    elif resolved.exists():
        _raise("sealed_output_exists", "sealed output path already exists")
    return resolved


def _read_content_addressed(
    path: Path,
    expected: str,
    *,
    label: str,
    maximum: int,
) -> bytes:
    payload = _read_regular(path, label=label, maximum=maximum, code="sealed_artifact_unreadable")
    if _digest(payload) != expected:
        _raise("sealed_artifact_digest_mismatch", f"{label} changed after registration")
    return payload


def _read_regular(path: Path, *, label: str, maximum: int, code: str) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        _raise(code, f"cannot open {label}: {exc}")
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            _raise(code, f"{label} must be a regular file")
        if before.st_size > maximum:
            _raise(code, f"{label} exceeds its byte bound")
        chunks: list[bytes] = []
        remaining = maximum + 1
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        after = os.fstat(descriptor)
        if len(payload) > maximum:
            _raise(code, f"{label} exceeds its byte bound")
        if before.st_size != after.st_size or len(payload) != after.st_size:
            _raise(code, f"{label} changed while being read")
        return payload
    except OSError as exc:
        _raise(code, f"cannot read {label}: {exc}")
    finally:
        os.close(descriptor)


def _read_exact(
    path: Path,
    expected: bytes,
    *,
    missing_code: str,
    replaced_code: str,
) -> bytes:
    observed = _read_regular(
        path,
        label="write-once authority artifact",
        maximum=MAX_SEALED_AUTHORITY_DOCUMENT_BYTES,
        code=missing_code,
    )
    if observed != expected:
        _raise(replaced_code, f"write-once artifact changed: {path}")
    return observed


def _write_once(
    path: Path,
    payload: bytes,
    *,
    exists_code: str,
    unwritable_code: str,
) -> None:
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0),
            0o600,
        )
    except FileExistsError:
        _raise(exists_code, f"write-once path already exists: {path}")
    except OSError as exc:
        _raise(unwritable_code, f"cannot write {path}: {exc}")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except BaseException:
        raise  # A partial authority artifact deliberately remains burned.


def _decode_challenge(value: object, *, code: str) -> ChallengeDescriptor:
    payload = _object(value, label="challenge", code=code)
    _fields(payload, _CHALLENGE_FIELDS, code=code, label="challenge")
    if payload["profile"] != CHALLENGE_PROFILE:
        _raise(code, "challenge profile is unsupported")
    challenge = ChallengeDescriptor(
        **{
            name: _sha(payload[name], label=name, code=code)
            for name in _CHALLENGE_FIELDS - {"profile"}
        }
    )
    _validate_challenge(challenge)
    return challenge


def _decode_manifest(value: object, *, code: str) -> ExecutionManifest:
    payload = _object(value, label="execution manifest", code=code)
    _fields(payload, _MANIFEST_FIELDS, code=code, label="execution manifest")
    if payload["profile"] != EXECUTION_MANIFEST_PROFILE:
        _raise(code, "execution manifest profile is unsupported")
    manifest = ExecutionManifest(
        **{
            name: _sha(payload[name], label=name, code=code)
            for name in _MANIFEST_FIELDS - {"profile"}
        }
    )
    _validate_manifest(manifest, code=code)
    return manifest


class _StrictJSONError(ValueError):
    pass


def _decode_canonical_object(
    raw: bytes,
    *,
    code: str,
    newline_terminated: bool = True,
) -> dict[str, object]:
    try:
        payload = json.loads(
            raw.decode("ascii"),
            object_pairs_hook=_unique_object,
            parse_constant=lambda value: (_ for _ in ()).throw(_StrictJSONError(value)),
        )
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        _StrictJSONError,
        RecursionError,
        ValueError,
    ) as exc:
        _raise(code, f"invalid strict JSON: {exc}")
    _check_json_depth(payload)
    result = _object(payload, label="document", code=code)
    canonical = _canonical_json(result)
    if not newline_terminated:
        canonical = canonical[:-1]
    if raw != canonical:
        _raise(code, "JSON document is not in canonical byte form")
    return result


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _StrictJSONError(f"duplicate key: {key}")
        result[key] = value
    return result


def _check_json_depth(value: object) -> None:
    pending = [(value, 1)]
    while pending:
        current, depth = pending.pop()
        if depth > _MAX_JSON_DEPTH:
            _raise("sealed_json_too_deep", "sealed JSON exceeds its nesting bound")
        if isinstance(current, dict):
            pending.extend((item, depth + 1) for item in current.values())
        elif isinstance(current, list):
            pending.extend((item, depth + 1) for item in current)


def _decode_base64(value: object, *, label: str, maximum: int) -> bytes:
    if not isinstance(value, str) or len(value) > 4 * math.ceil(maximum / 3):
        _raise("sealed_output_invalid", f"{label} base64 exceeds its byte bound")
    try:
        result = base64.b64decode(value.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        _raise("sealed_output_invalid", f"{label} base64 is invalid: {exc}")
    if len(result) > maximum or base64.b64encode(result).decode("ascii") != value:
        _raise("sealed_output_invalid", f"{label} base64 is non-canonical")
    return result


def _fields(payload: dict[str, object], expected: set[str], *, code: str, label: str) -> None:
    if set(payload) != expected:
        _raise(code, f"{label} fields must be exactly {sorted(expected)}")


def _object(value: object, *, label: str, code: str) -> dict[str, object]:
    if type(value) is not dict or any(type(key) is not str for key in value):
        _raise(code, f"{label} must be an object")
    return value


def _sha(value: object, *, label: str, code: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        _raise(code, f"{label} must be a lowercase SHA-256")
    return value


def _required_text(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _raise("sealed_registry_invalid", f"{label} must be non-empty text")
    return value


def _canonical_json(payload: object) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("ascii")


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _raise(code: str, message: str) -> None:
    raise LearningFrontierInputError(code, message)


__all__ = [
    "ChallengeDescriptor",
    "ExecutionManifest",
    "SealedEvaluationInput",
    "SealedRegistry",
    "SealedRunOutput",
    "SealedRunPaths",
    "SealedRunResult",
    "execute_sealed_run_once",
    "initialize_sealed_registry",
    "load_sealed_registry",
    "load_sealed_run_output",
    "open_sealed_evaluation",
    "verify_sealed_evaluation",
    "verify_sealed_run_output",
]
