"""Single-use sealed execution with explicit private byte snapshots.

The runner reads only the registered input, source and public manifest. Gold is
opened only by the evaluator after the output copy and final receipt exist.
There is no derived content identity: every replacement check compares bytes.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import stat

from .dataset import LearningFrontierInputError
from .rollout_conformance import verify_rollout_source

CHALLENGE_PROFILE = "aichiver-learning-frontier-challenge-v3"
EXECUTION_MANIFEST_PROFILE = "aichiver-learning-frontier-execution-manifest-v3"
SEALED_PREPARE_CLAIM_PROFILE = "aichiver-learning-frontier-prepare-claim-v2"
SEALED_REGISTRY_PROFILE = "aichiver-learning-frontier-sealed-registry-v2"
SEALED_CLAIM_PROFILE = "aichiver-learning-frontier-sealed-claim-v2"
SEALED_FINAL_RECEIPT_PROFILE = "aichiver-learning-frontier-sealed-final-receipt-v2"
SEALED_OUTPUT_PROFILE = "aichiver-learning-frontier-sealed-run-output-v2"
MAX_SEALED_INPUT_BYTES = 256 * 1024 * 1024
MAX_SEALED_GOLD_BYTES = 256 * 1024 * 1024
MAX_SEALED_PAYLOAD_BYTES = 256 * 1024 * 1024
MAX_SEALED_RUNTIME_TRACE_BYTES = 64 * 1024 * 1024
MAX_SEALED_RUN_PROFILE_BYTES = 16 * 1024 * 1024
MAX_SEALED_OUTPUT_ENVELOPE_BYTES = 800 * 1024 * 1024
MAX_SEALED_AUTHORITY_DOCUMENT_BYTES = 64 * 1024 * 1024
_MAX_JSON_DEPTH = 64
_REGISTRY_DESCRIPTOR = "registry.json"
_PREPARE_CLAIM = "prepare-claim.json"
_CLAIM = "claim.json"
_FINAL_RECEIPT = "final-receipt.json"
_INPUT_SNAPSHOT = "input.jsonl"
_GOLD_SNAPSHOT = "gold.jsonl"
_SOURCE_SNAPSHOT = "source.json"
_OUTPUT_SNAPSHOT = "output.json"


@dataclass(frozen=True, slots=True)
class ExecutionManifest:
    dataset_id: str
    freeze_receipt_path: str
    experiment_bindings: dict[str, object]
    rollout_policy: dict[str, object]
    environment: dict[str, object]
    run_profile: dict[str, object]

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": EXECUTION_MANIFEST_PROFILE,
            **{name: getattr(self, name) for name in self.__dataclass_fields__},
        }


@dataclass(frozen=True, slots=True)
class ChallengeDescriptor:
    challenge_id: str
    manifest: ExecutionManifest

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": CHALLENGE_PROFILE,
            "challenge_id": self.challenge_id,
            "manifest": self.manifest.as_dict(),
        }


@dataclass(frozen=True, slots=True)
class SealedRunResult:
    payload: bytes
    runtime_trace: bytes


_COMPOSITION_HARNESS_TOKEN = object()


class _SealedExecutionHarness:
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
        self._manifest, self._run_profile, self._run_once = (
            manifest,
            run_profile,
            run_once,
        )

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
    if (
        type(manifest) is not ExecutionManifest
        or type(run_profile) is not bytes
        or not callable(run_once)
    ):
        raise TypeError(
            "composition harness requires a manifest, profile and implementation"
        )
    return _SealedExecutionHarness(
        token=_COMPOSITION_HARNESS_TOKEN,
        manifest=manifest,
        run_profile=run_profile,
        run_once=run_once,
    )


@dataclass(frozen=True, slots=True)
class SealedRegistry:
    root: str
    registry_id: str
    challenge: ChallengeDescriptor
    gold_source_path: str

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": SEALED_REGISTRY_PROFILE,
            "root": self.root,
            "registry_id": self.registry_id,
            "challenge": self.challenge.as_dict(),
            "gold_source_path": self.gold_source_path,
        }


@dataclass(frozen=True, slots=True)
class SealedRunPaths:
    input_path: str | Path
    output_path: str | Path


@dataclass(frozen=True, slots=True)
class SealedRunOutput:
    registry: SealedRegistry
    output_path: str
    payload: bytes
    runtime_trace: bytes
    run_profile: bytes

    @property
    def challenge(self) -> ChallengeDescriptor:
        return self.registry.challenge

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": SEALED_OUTPUT_PROFILE,
            "registry_id": self.registry.registry_id,
            "challenge_id": self.challenge.challenge_id,
            "output_path": self.output_path,
        }


@dataclass(frozen=True, slots=True)
class SealedEvaluationInput:
    run_output: SealedRunOutput
    sealed_input: bytes
    gold: bytes
    source_snapshot: dict[str, object]

    @property
    def challenge(self) -> ChallengeDescriptor:
        return self.run_output.challenge


def initialize_sealed_registry(
    path: str | Path,
    *,
    registry_id: str,
    challenge: ChallengeDescriptor,
    input_snapshot: bytes,
    gold_snapshot: bytes,
    gold_path: str | Path,
    source_snapshot: dict[str, object],
) -> SealedRegistry:
    _validate_challenge(challenge)
    root = Path(path).resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    registry = SealedRegistry(
        str(root),
        _required_text(registry_id, label="registry_id"),
        challenge,
        str(_canonical_existing_path(gold_path, label="sealed gold")),
    )
    _verify_prepare_claim(root, challenge)
    gold_file = Path(registry.gold_source_path)
    if root in gold_file.parents:
        _raise("sealed_file_layout_invalid", "gold source must be outside authority")
    for label, value, maximum in (
        ("input", input_snapshot, MAX_SEALED_INPUT_BYTES),
        ("gold", gold_snapshot, MAX_SEALED_GOLD_BYTES),
    ):
        if type(value) is not bytes or not value or len(value) > maximum:
            _raise(
                "sealed_artifact_invalid",
                f"sealed {label} snapshot must be nonempty bounded bytes",
            )
    verify_rollout_source(source_snapshot)
    for name, value in (
        (_INPUT_SNAPSHOT, input_snapshot),
        (_GOLD_SNAPSHOT, gold_snapshot),
        (_SOURCE_SNAPSHOT, _canonical_json(source_snapshot)),
    ):
        _write_once(
            root / name,
            value,
            exists_code="sealed_registry_already_initialized",
            unwritable_code="sealed_registry_unwritable",
        )
    verify_rollout_source(source_snapshot)
    _write_once(
        root / _REGISTRY_DESCRIPTOR,
        _canonical_json(registry.as_dict()),
        exists_code="sealed_registry_already_initialized",
        unwritable_code="sealed_registry_unwritable",
    )
    return registry


def load_sealed_registry(path: str | Path) -> SealedRegistry:
    root = Path(path).resolve()
    payload = _decode_canonical_object(
        _read_regular(
            root / _REGISTRY_DESCRIPTOR,
            label="registry",
            maximum=MAX_SEALED_AUTHORITY_DOCUMENT_BYTES,
            code="sealed_registry_invalid",
        ),
        code="sealed_registry_invalid",
    )
    _fields(
        payload,
        {"profile", "root", "registry_id", "challenge", "gold_source_path"},
        code="sealed_registry_invalid",
        label="registry",
    )
    if payload["profile"] != SEALED_REGISTRY_PROFILE or payload["root"] != str(root):
        _raise("sealed_registry_invalid", "registry profile/root is not canonical")
    registry = SealedRegistry(
        str(root),
        _required_text(payload["registry_id"], label="registry_id"),
        _decode_challenge(payload["challenge"], code="sealed_registry_invalid"),
        _required_text(payload["gold_source_path"], label="gold_source_path"),
    )
    _validate_registry(registry)
    return registry


def execute_sealed_run_once(
    *,
    registry: SealedRegistry,
    paths: SealedRunPaths,
    harness: _SealedExecutionHarness | None,
) -> SealedRunOutput:
    root = _validate_registry(registry)
    input_path, output_path = _validate_run_paths(paths, root)
    if input_path == Path(registry.gold_source_path) or output_path == Path(
        registry.gold_source_path
    ):
        _raise("sealed_file_layout_invalid", "runner paths cannot name evaluator gold")
    if harness is None:
        _raise(
            "sealed_runner_unavailable",
            "no composition-owned sealed harness is installed",
        )
    if type(harness) is not _SealedExecutionHarness:
        _raise(
            "sealed_runner_invalid", "sealed execution rejects callable/plugin runners"
        )
    manifest = registry.challenge.manifest
    if _canonical_json(harness.manifest.as_dict()) != _canonical_json(
        manifest.as_dict()
    ) or harness.run_profile != _canonical_json(
        manifest.run_profile, newline_terminated=False
    ):
        _raise(
            "sealed_run_binding_mismatch",
            "harness manifest or run profile differs from authority",
        )
    _claim_sealed_run_once(registry)
    execution_input = _compare_snapshot(
        input_path,
        root / _INPUT_SNAPSHOT,
        maximum=MAX_SEALED_INPUT_BYTES,
        label="sealed input",
    )
    result = harness.run(execution_input)
    if type(result) is not SealedRunResult:
        _raise("sealed_run_artifacts_invalid", "harness returned the wrong result type")
    output = SealedRunOutput(
        registry,
        str(output_path),
        result.payload,
        result.runtime_trace,
        harness.run_profile,
    )
    _validate_output(output)
    _validate_registry(registry)  # Execution source must remain the frozen tree.
    envelope = _output_envelope(output)
    if len(envelope) > MAX_SEALED_OUTPUT_ENVELOPE_BYTES:
        _raise("sealed_output_too_large", "sealed output exceeds its byte bound")
    _write_once(
        output_path,
        envelope,
        exists_code="sealed_output_exists",
        unwritable_code="sealed_output_unwritable",
    )
    _write_once(
        root / _OUTPUT_SNAPSHOT,
        envelope,
        exists_code="sealed_output_exists",
        unwritable_code="sealed_output_unwritable",
    )
    _write_once(
        root / _FINAL_RECEIPT,
        _canonical_json(_final_receipt(output)),
        exists_code="sealed_final_receipt_exists",
        unwritable_code="sealed_registry_unwritable",
    )
    return output


def load_sealed_run_output(
    *, registry: SealedRegistry, output_path: str | Path
) -> SealedRunOutput:
    root = _validate_registry(registry)
    path = _canonical_output_path(output_path, root=root, must_exist=True)
    envelope = _compare_snapshot(
        path,
        root / _OUTPUT_SNAPSHOT,
        maximum=MAX_SEALED_OUTPUT_ENVELOPE_BYTES,
        label="sealed output",
    )
    output = _decode_output_envelope(envelope, registry, path)
    verify_sealed_run_output(output, registry=registry)
    return output


def verify_sealed_run_output(
    output: SealedRunOutput, *, registry: SealedRegistry
) -> None:
    if (
        type(output) is not SealedRunOutput
        or type(registry) is not SealedRegistry
        or _canonical_json(output.registry.as_dict())
        != _canonical_json(registry.as_dict())
    ):
        _raise("sealed_registry_mismatch", "output belongs to another registry")
    root = _validate_registry(registry)
    _read_exact(
        root / _CLAIM,
        _canonical_json(_claim_document(registry)),
        missing_code="sealed_claim_missing",
        replaced_code="sealed_claim_replaced",
    )
    _validate_output(output)
    path = _canonical_output_path(output.output_path, root=root, must_exist=True)
    observed = _compare_snapshot(
        path,
        root / _OUTPUT_SNAPSHOT,
        maximum=MAX_SEALED_OUTPUT_ENVELOPE_BYTES,
        label="sealed output",
    )
    if observed != _output_envelope(output):
        _raise("sealed_output_invalid", "output object differs from its durable bytes")
    _read_exact(
        root / _FINAL_RECEIPT,
        _canonical_json(_final_receipt(output)),
        missing_code="sealed_final_receipt_missing",
        replaced_code="sealed_final_receipt_replaced",
    )


def open_sealed_evaluation(
    *, registry: SealedRegistry, run_output: SealedRunOutput, input_path: str | Path
) -> SealedEvaluationInput:
    verify_sealed_run_output(run_output, registry=registry)
    root = Path(registry.root)
    input_file = _canonical_existing_path(input_path, label="sealed input")
    if (
        input_file == root
        or root in input_file.parents
        or input_file == Path(registry.gold_source_path)
    ):
        _raise(
            "sealed_file_layout_invalid",
            "evaluator input must be separate from gold and authority",
        )
    execution_input = _compare_snapshot(
        input_file,
        root / _INPUT_SNAPSHOT,
        maximum=MAX_SEALED_INPUT_BYTES,
        label="sealed input",
    )
    gold = _compare_snapshot(
        Path(registry.gold_source_path),
        root / _GOLD_SNAPSHOT,
        maximum=MAX_SEALED_GOLD_BYTES,
        label="sealed gold",
    )
    return SealedEvaluationInput(
        run_output, execution_input, gold, _source_snapshot(root)
    )


def verify_sealed_evaluation(
    evaluation: SealedEvaluationInput, *, registry: SealedRegistry
) -> None:
    if type(evaluation) is not SealedEvaluationInput:
        _raise("sealed_evaluation_invalid", "evaluation has the wrong type")
    verify_sealed_run_output(evaluation.run_output, registry=registry)
    root = Path(registry.root)
    for value, name, maximum in (
        (evaluation.sealed_input, _INPUT_SNAPSHOT, MAX_SEALED_INPUT_BYTES),
        (evaluation.gold, _GOLD_SNAPSHOT, MAX_SEALED_GOLD_BYTES),
    ):
        if type(value) is not bytes or value != _read_regular(
            root / name, label=name, maximum=maximum, code="sealed_evaluation_invalid"
        ):
            _raise(
                "sealed_evaluation_invalid",
                "evaluation input/gold differs from private snapshots",
            )
    if _canonical_json(evaluation.source_snapshot) != _canonical_json(
        _source_snapshot(root)
    ):
        _raise(
            "sealed_evaluation_invalid",
            "evaluation source differs from private snapshot",
        )


def _claim_document(registry: SealedRegistry) -> dict[str, object]:
    return {
        "profile": SEALED_CLAIM_PROFILE,
        "registry_id": registry.registry_id,
        "challenge": registry.challenge.as_dict(),
    }


def _claim_sealed_run_once(registry: SealedRegistry) -> dict[str, object]:
    document = _claim_document(registry)
    _write_once(
        Path(registry.root) / _CLAIM,
        _canonical_json(document),
        exists_code="sealed_challenge_already_consumed",
        unwritable_code="sealed_registry_unwritable",
    )
    return document


def _final_receipt(output: SealedRunOutput) -> dict[str, object]:
    return {
        "profile": SEALED_FINAL_RECEIPT_PROFILE,
        "registry_id": output.registry.registry_id,
        "challenge_id": output.challenge.challenge_id,
        "output_path": output.output_path,
        "output_snapshot": _OUTPUT_SNAPSHOT,
    }


def _output_envelope(output: SealedRunOutput) -> bytes:
    return _canonical_json(
        {
            "profile": SEALED_OUTPUT_PROFILE,
            "registry_id": output.registry.registry_id,
            "challenge": output.challenge.as_dict(),
            "payload_base64": base64.b64encode(output.payload).decode("ascii"),
            "runtime_trace_base64": base64.b64encode(output.runtime_trace).decode(
                "ascii"
            ),
            "run_profile": output.challenge.manifest.run_profile,
        }
    )


def _decode_output_envelope(
    raw: bytes, registry: SealedRegistry, path: Path
) -> SealedRunOutput:
    payload = _decode_canonical_object(raw, code="sealed_output_invalid")
    _fields(
        payload,
        {
            "profile",
            "registry_id",
            "challenge",
            "payload_base64",
            "runtime_trace_base64",
            "run_profile",
        },
        code="sealed_output_invalid",
        label="sealed output",
    )
    if (
        payload["profile"] != SEALED_OUTPUT_PROFILE
        or payload["registry_id"] != registry.registry_id
        or _canonical_json(payload["challenge"])
        != _canonical_json(registry.challenge.as_dict())
        or _canonical_json(payload["run_profile"])
        != _canonical_json(registry.challenge.manifest.run_profile)
    ):
        _raise("sealed_output_invalid", "output registry/challenge/profile differs")
    output = SealedRunOutput(
        registry,
        str(path),
        _decode_base64(
            payload["payload_base64"], label="payload", maximum=MAX_SEALED_PAYLOAD_BYTES
        ),
        _decode_base64(
            payload["runtime_trace_base64"],
            label="runtime trace",
            maximum=MAX_SEALED_RUNTIME_TRACE_BYTES,
        ),
        _canonical_json(payload["run_profile"], newline_terminated=False),
    )
    _validate_output(output)
    return output


def _validate_output(output: SealedRunOutput) -> None:
    from .runtime_trace import (
        RuntimeTraceBindings,
        decode_and_verify_runtime_trace,
        decode_runtime_trace_run_profile,
    )

    for label, value, maximum in (
        ("payload", output.payload, MAX_SEALED_PAYLOAD_BYTES),
        ("runtime trace", output.runtime_trace, MAX_SEALED_RUNTIME_TRACE_BYTES),
        ("run profile", output.run_profile, MAX_SEALED_RUN_PROFILE_BYTES),
    ):
        if type(value) is not bytes or not value or len(value) > maximum:
            _raise(
                "sealed_run_artifacts_invalid",
                f"{label} must be nonempty bounded bytes",
            )
    profile = decode_runtime_trace_run_profile(output.run_profile)
    if (
        profile.challenge_id != output.challenge.challenge_id
        or output.run_profile
        != _canonical_json(
            output.challenge.manifest.run_profile, newline_terminated=False
        )
    ):
        _raise("sealed_run_binding_mismatch", "output run profile differs")
    decode_and_verify_runtime_trace(
        output.runtime_trace,
        bindings=RuntimeTraceBindings(output.challenge.challenge_id, profile),
        run_profile=profile,
    )


def _encode_prepare_claim(*, challenge_id: str, manifest: ExecutionManifest) -> bytes:
    _required_text(challenge_id, label="challenge_id")
    _validate_manifest(manifest, code="sealed_prepare_claim_invalid")
    return _canonical_json(
        {
            "profile": SEALED_PREPARE_CLAIM_PROFILE,
            "challenge_id": challenge_id,
            "manifest": manifest.as_dict(),
        }
    )


def _verify_prepare_claim(root: Path, challenge: ChallengeDescriptor) -> bytes:
    return _read_exact(
        root / _PREPARE_CLAIM,
        _encode_prepare_claim(
            challenge_id=challenge.challenge_id, manifest=challenge.manifest
        ),
        missing_code="sealed_prepare_claim_invalid",
        replaced_code="sealed_prepare_claim_replaced",
    )


def _source_snapshot(root: Path) -> dict[str, object]:
    return _decode_canonical_object(
        _read_regular(
            root / _SOURCE_SNAPSHOT,
            label="execution source",
            maximum=MAX_SEALED_AUTHORITY_DOCUMENT_BYTES,
            code="sealed_registry_invalid",
        ),
        code="sealed_registry_invalid",
    )


def _validate_registry(registry: SealedRegistry) -> Path:
    if type(registry) is not SealedRegistry:
        _raise("sealed_registry_invalid", "registry has the wrong type")
    _validate_challenge(registry.challenge)
    root = Path(registry.root)
    if not root.is_absolute() or root.resolve() != root:
        _raise("sealed_registry_invalid", "registry root must be canonical")
    _verify_prepare_claim(root, registry.challenge)
    _read_exact(
        root / _REGISTRY_DESCRIPTOR,
        _canonical_json(registry.as_dict()),
        missing_code="sealed_registry_invalid",
        replaced_code="sealed_registry_replaced",
    )
    verify_rollout_source(_source_snapshot(root))
    return root


def _validate_challenge(challenge: ChallengeDescriptor) -> None:
    if type(challenge) is not ChallengeDescriptor:
        _raise("sealed_challenge_invalid", "challenge has the wrong type")
    _required_text(challenge.challenge_id, label="challenge_id")
    _validate_manifest(challenge.manifest, code="sealed_challenge_invalid")
    if challenge.manifest.run_profile.get("challenge_id") != challenge.challenge_id:
        _raise("sealed_challenge_invalid", "challenge and run profile differ")


def _validate_manifest(manifest: ExecutionManifest, *, code: str) -> None:
    if type(manifest) is not ExecutionManifest:
        _raise(code, "manifest has the wrong type")
    _required_text(manifest.dataset_id, label="dataset_id")
    _required_text(manifest.freeze_receipt_path, label="freeze_receipt_path")
    for name in ("experiment_bindings", "rollout_policy", "environment", "run_profile"):
        _object(getattr(manifest, name), label=name, code=code)
    _canonical_json(manifest.as_dict())


def _decode_manifest(value: object, *, code: str) -> ExecutionManifest:
    payload = _object(value, label="execution manifest", code=code)
    _fields(
        payload,
        {"profile", *ExecutionManifest.__dataclass_fields__},
        code=code,
        label="execution manifest",
    )
    if payload["profile"] != EXECUTION_MANIFEST_PROFILE:
        _raise(code, "manifest profile is unsupported")
    manifest = ExecutionManifest(
        **{name: payload[name] for name in ExecutionManifest.__dataclass_fields__}
    )
    _validate_manifest(manifest, code=code)
    return manifest


def _decode_challenge(value: object, *, code: str) -> ChallengeDescriptor:
    payload = _object(value, label="challenge", code=code)
    _fields(
        payload, {"profile", "challenge_id", "manifest"}, code=code, label="challenge"
    )
    if payload["profile"] != CHALLENGE_PROFILE:
        _raise(code, "challenge profile is unsupported")
    challenge = ChallengeDescriptor(
        _required_text(payload["challenge_id"], label="challenge_id"),
        _decode_manifest(payload["manifest"], code=code),
    )
    _validate_challenge(challenge)
    return challenge


def _compare_snapshot(path: Path, snapshot: Path, *, maximum: int, label: str) -> bytes:
    expected = _read_regular(
        snapshot,
        label=f"frozen {label}",
        maximum=maximum,
        code="sealed_snapshot_missing",
    )
    current = _read_regular(
        path, label=label, maximum=maximum, code="sealed_artifact_unreadable"
    )
    if current != expected:
        _raise(
            "sealed_artifact_snapshot_mismatch", f"{label} changed after registration"
        )
    return current


def _validate_run_paths(paths: SealedRunPaths, root: Path) -> tuple[Path, Path]:
    if type(paths) is not SealedRunPaths:
        _raise("sealed_file_layout_invalid", "sealed run paths have the wrong type")
    input_path = _canonical_existing_path(
        paths.input_path, label="sealed execution input"
    )
    output_path = _canonical_output_path(paths.output_path, root=root, must_exist=False)
    if input_path == output_path or input_path == root or root in input_path.parents:
        _raise(
            "sealed_file_layout_invalid",
            "input/output must be separate and outside registry",
        )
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
        _raise(
            "sealed_output_invalid",
            "sealed output path is not canonical/outside authority",
        )
    if must_exist:
        if not resolved.is_file():
            _raise("sealed_output_invalid", "sealed output is unavailable")
    elif resolved.exists():
        _raise("sealed_output_exists", "sealed output path already exists")
    return resolved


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
        if (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ) or len(
            payload
        ) != after.st_size:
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
            if stream.write(payload) != len(payload):
                raise OSError("short write while writing authority artifact")
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as exc:
        # The partial artifact remains claimed, so a failed run cannot retry.
        _raise(unwritable_code, f"cannot durably write {path}: {exc}")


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


def _fields(
    payload: dict[str, object], expected: set[str], *, code: str, label: str
) -> None:
    if set(payload) != expected:
        _raise(code, f"{label} fields must be exactly {sorted(expected)}")


def _object(value: object, *, label: str, code: str) -> dict[str, object]:
    if type(value) is not dict or any(type(key) is not str for key in value):
        _raise(code, f"{label} must be an object")
    return value


def _required_text(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _raise("sealed_registry_invalid", f"{label} must be non-empty text")
    return value


def _canonical_json(payload: object, *, newline_terminated: bool = True) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + ("\n" if newline_terminated else "")
    ).encode("ascii")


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
