"""Fixed-path, single-use sealed rollout workflow for the repository CLI."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from .dataset import (
    LearningFrontierInputError,
    load_dataset_split,
)
from .experiment import experiment_config_from_json
from .rollout import (
    RolloutEvaluation,
    evaluate_sealed_rollout,
    write_rollout_dossier_once,
)
from .rollout_catalog import decode_rollout_policy_json
from .report import decode_and_verify_f0_report
from .runtime_trace import decode_runtime_trace_run_profile
from .sealed import (
    EXECUTION_MANIFEST_PROFILE,
    MAX_SEALED_AUTHORITY_DOCUMENT_BYTES,
    MAX_SEALED_GOLD_BYTES,
    MAX_SEALED_INPUT_BYTES,
    MAX_SEALED_RUN_PROFILE_BYTES,
    ChallengeDescriptor,
    ExecutionManifest,
    SealedRegistry,
    SealedRunOutput,
    SealedRunPaths,
    execute_sealed_run_once,
    initialize_sealed_registry,
    load_sealed_registry,
    load_sealed_run_output,
    _encode_prepare_claim,
    _write_once,
)
from .experiment_records import _partition_sealed_records


PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_ROOT = PROJECT_ROOT / ".artifacts/g2-learning-frontier"


@dataclass(frozen=True, slots=True)
class SealedArtifactPaths:
    """Repository-owned paths; production commands expose no override."""

    root: Path

    @property
    def authority_root(self) -> Path:
        return self.root / "sealed-authority"

    @property
    def prepare_claim(self) -> Path:
        return self.authority_root / "prepare-claim.json"

    @property
    def execution_manifest(self) -> Path:
        return self.root / "sealed-execution-manifest.json"

    @property
    def dataset_manifest(self) -> Path:
        return self.root / "dataset-manifest.json"

    @property
    def gate_thresholds(self) -> Path:
        return self.root / "f0-gates.json"

    @property
    def freeze_receipt(self) -> Path:
        return self.root / "freeze-receipt.json"

    @property
    def f0_report(self) -> Path:
        return self.root / "f0-report.json"

    @property
    def input(self) -> Path:
        return self.root / "sealed-input.jsonl"

    @property
    def gold(self) -> Path:
        return self.root / "sealed-gold.jsonl"

    @property
    def rollout_policy(self) -> Path:
        return self.root / "rollout-policy.json"

    @property
    def experiment_config(self) -> Path:
        return self.root / "experiment-config.json"

    @property
    def run_profile(self) -> Path:
        return self.root / "runtime-run-profile.json"

    @property
    def environment(self) -> Path:
        return self.root / "runtime-environment.json"

    @property
    def output(self) -> Path:
        return self.root / "sealed-run-output.json"

    @property
    def dossier(self) -> Path:
        return self.root / "rollout-dossier.json"


SEALED_PATHS = SealedArtifactPaths(DEFAULT_ROOT)


def prepare_sealed_authority() -> SealedRegistry:
    """Bind fixed artifacts into the repository's sole write-once registry."""

    paths = SEALED_PATHS
    f0 = decode_and_verify_f0_report(
        f0_report_path=paths.f0_report,
        dataset_manifest_path=paths.dataset_manifest,
        gate_thresholds_path=paths.gate_thresholds,
        freeze_receipt_path=paths.freeze_receipt,
        experiment_config_path=paths.experiment_config,
        rollout_policy_path=paths.rollout_policy,
    )
    dataset_manifest = f0.manifest
    receipt = f0.receipt

    run_profile_raw = _read_fixed(
        paths.run_profile,
        label="runtime run profile",
        maximum=MAX_SEALED_RUN_PROFILE_BYTES,
    )
    run_profile = decode_runtime_trace_run_profile(run_profile_raw)
    environment_sha256 = _sha256_file(
        paths.environment,
        label="runtime environment",
        maximum=MAX_SEALED_AUTHORITY_DOCUMENT_BYTES,
    )

    bindings = f0.bindings
    expected = {
        "dataset_manifest_sha256": dataset_manifest.sha256,
        "freeze_receipt_sha256": f0.freeze_receipt_sha256,
        "frozen_test_sha256": dataset_manifest.frozen_test_sha256,
        "f0_report_sha256": f0.report_sha256,
        "experiment_artifact_sha256": f0.experiment_artifact_sha256,
        "experiment_bindings_sha256": f0.experiment_bindings_sha256,
        "throughput_artifact_sha256": f0.throughput_artifact_sha256,
        "throughput_environment_sha256": f0.throughput_environment_sha256,
        "experiment_code_sha256": bindings.code_sha256,
        "train_input_sha256": bindings.train_input_sha256,
        "validation_input_sha256": bindings.validation_input_sha256,
        "rollout_policy_sha256": receipt.rollout_policy_sha256,
        "experiment_config_sha256": receipt.experiment_config_sha256,
        "code_sha256": receipt.rollout_code_sha256,
        "feature_schema_sha256": receipt.feature_schema_sha256,
        "model_sha256": bindings.model_sha256,
        "environment_sha256": environment_sha256,
        "run_profile_sha256": run_profile.sha256,
    }
    execution_manifest = _load_execution_manifest(paths.execution_manifest)
    for field, digest in expected.items():
        if getattr(execution_manifest, field) != digest:
            _error(
                "sealed_authority_binding_mismatch",
                f"execution manifest {field} differs from the fixed artifact",
            )

    prepare_claim = _encode_prepare_claim(
        challenge_id=run_profile.challenge_id,
        manifest=execution_manifest,
    )
    _write_once(
        paths.prepare_claim,
        prepare_claim,
        exists_code="sealed_prepare_already_claimed",
        unwritable_code="sealed_prepare_claim_unwritable",
    )
    prepare_claim_sha256 = hashlib.sha256(prepare_claim).hexdigest()

    frozen_test = load_dataset_split(dataset_manifest, "frozen_test")
    sealed_input, sealed_gold = _partition_sealed_records(frozen_test.records)
    fixed_input = _read_fixed(
        paths.input,
        label="sealed input",
        maximum=MAX_SEALED_INPUT_BYTES,
    )
    fixed_gold = _read_fixed(
        paths.gold,
        label="sealed gold",
        maximum=MAX_SEALED_GOLD_BYTES,
    )
    if fixed_input != sealed_input or fixed_gold != sealed_gold:
        _error(
            "sealed_authority_partition_mismatch",
            "fixed sealed input/gold differ from the complete frozen-test partition",
        )
    challenge = ChallengeDescriptor(
        challenge_id=run_profile.challenge_id,
        prepare_claim_sha256=prepare_claim_sha256,
        input_sha256=hashlib.sha256(sealed_input).hexdigest(),
        gold_sha256=hashlib.sha256(sealed_gold).hexdigest(),
        **expected,
    )
    return initialize_sealed_registry(
        paths.authority_root,
        registry_id=run_profile.challenge_id,
        challenge=challenge,
        gold_path=paths.gold,
    )


def run_sealed_authority() -> SealedRunOutput:
    """Consume the fixed challenge with the exact composition-owned harness."""

    paths = SEALED_PATHS
    registry = load_sealed_registry(paths.authority_root)
    return execute_sealed_run_once(
        registry=registry,
        paths=SealedRunPaths(paths.input.resolve(), paths.output.resolve()),
        harness=_composition_harness(registry),  # type: ignore[arg-type]
    )


def evaluate_sealed_authority() -> tuple[RolloutEvaluation, str]:
    """Verify durable run facts, reveal gold, and write one fixed dossier."""

    paths = SEALED_PATHS
    registry = load_sealed_registry(paths.authority_root)
    output = load_sealed_run_output(
        registry=registry,
        output_path=paths.output.resolve(),
    )
    config = experiment_config_from_json(
        _read_fixed(
            paths.experiment_config,
            label="experiment config",
            maximum=MAX_SEALED_AUTHORITY_DOCUMENT_BYTES,
        )
    )
    policy = decode_rollout_policy_json(
        _read_fixed(
            paths.rollout_policy,
            label="rollout policy",
            maximum=MAX_SEALED_AUTHORITY_DOCUMENT_BYTES,
        )
    )
    evaluation = evaluate_sealed_rollout(
        registry=registry,
        run_output=output,
        input_path=paths.input.resolve(),
        experiment_config=config,
        policy=policy,
    )
    return evaluation, write_rollout_dossier_once(paths.dossier, evaluation)


def _composition_harness(registry: SealedRegistry) -> object | None:
    """Exact production composition hook; unavailable until implemented."""

    del registry
    return None


def _load_execution_manifest(path: Path) -> ExecutionManifest:
    raw = _read_fixed(
        path,
        label="sealed execution manifest",
        maximum=MAX_SEALED_AUTHORITY_DOCUMENT_BYTES,
    )
    try:
        payload = json.loads(
            raw,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise LearningFrontierInputError(
            "sealed_authority_input_invalid",
            "sealed execution manifest is not strict JSON",
        ) from exc
    fields = {"profile", *ExecutionManifest.__dataclass_fields__}
    if type(payload) is not dict or set(payload) != fields:
        _error(
            "sealed_authority_input_invalid",
            "sealed execution manifest has unexpected fields",
        )
    if payload["profile"] != EXECUTION_MANIFEST_PROFILE:
        _error(
            "sealed_authority_input_invalid",
            "sealed execution manifest profile is unsupported",
        )
    manifest = ExecutionManifest(
        **{field: payload[field] for field in fields - {"profile"}},  # type: ignore[arg-type]
    )
    if _canonical_json(manifest.as_dict()) != raw:
        _error(
            "sealed_authority_input_invalid",
            "sealed execution manifest is not canonical",
        )
    return manifest


def _read_fixed(path: Path, *, label: str, maximum: int) -> bytes:
    descriptor = _open_fixed(path, label=label, maximum=maximum)
    with os.fdopen(descriptor, "rb") as stream:
        raw = stream.read(maximum + 1)
    if not raw or len(raw) > maximum:
        _error(
            "sealed_authority_input_invalid",
            f"fixed {label} is empty or exceeds its byte bound",
        )
    return raw


def _sha256_file(path: Path, *, label: str, maximum: int) -> str:
    descriptor = _open_fixed(path, label=label, maximum=maximum)
    digest = hashlib.sha256()
    size = 0
    with os.fdopen(descriptor, "rb") as stream:
        while block := stream.read(1024 * 1024):
            size += len(block)
            if size > maximum:
                _error(
                    "sealed_authority_input_invalid",
                    f"fixed {label} exceeds its byte bound",
                )
            digest.update(block)
    if size == 0:
        _error("sealed_authority_input_invalid", f"fixed {label} is empty")
    return digest.hexdigest()


def _open_fixed(path: Path, *, label: str, maximum: int) -> int:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise LearningFrontierInputError(
            "sealed_authority_input_invalid",
            f"cannot open fixed {label}: {exc}",
        ) from exc
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > maximum:
            _error(
                "sealed_authority_input_invalid",
                f"fixed {label} is not a bounded regular file",
            )
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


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


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON constant: {value}")


def _error(code: str, message: str) -> None:
    raise LearningFrontierInputError(code, message)


__all__ = [
    "evaluate_sealed_authority",
    "prepare_sealed_authority",
    "run_sealed_authority",
]
