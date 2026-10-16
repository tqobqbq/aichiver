"""One authoritative, path-only freeze workflow for learning/frontier inputs."""

from __future__ import annotations

import os
import json
import stat
from pathlib import Path

from .dataset import (
    REQUIRED_SPLITS,
    FreezeReceipt,
    LearningFrontierInputError,
    _build_freeze_receipt,
    _canonical_json,
    _load_dataset_for_freeze,
    load_gate_thresholds,
)
from .experiment import (
    canonical_experiment_config_snapshot,
    experiment_config_from_json,
    experiment_config_to_json,
    validate_experiment_records,
)
from .experiment_artifacts import _feature_schema_snapshot
from .rollout_catalog import (
    decode_rollout_policy_json,
    encode_rollout_policy_json,
)
from .rollout_conformance import rollout_source_snapshot, verify_rollout_source

MAX_FREEZE_AUTHORITY_DOCUMENT_BYTES = 1 * 1024 * 1024


def freeze_learning_frontier_inputs(
    *,
    dataset_manifest_path: str | Path,
    gate_thresholds_path: str | Path,
    experiment_config_path: str | Path,
    rollout_policy_path: str | Path,
    receipt_path: str | Path,
) -> dict[str, object]:
    """Validate every frozen raw input and durably claim one receipt path.

    The authority accepts paths only. It always loads the numerical policy
    first, reads every split exactly once, applies both envelope/leakage checks
    and the producer's strict row schema, then creates the receipt internally.
    """

    config_raw = _read_authority_document(
        experiment_config_path,
        label="experiment config",
    )
    config = experiment_config_from_json(config_raw)
    if experiment_config_to_json(config).encode("ascii") != config_raw:
        raise LearningFrontierInputError(
            "freeze_authority_input_invalid",
            "experiment config is not canonical",
        )
    policy_raw = _read_authority_document(
        rollout_policy_path,
        label="rollout policy",
    )
    policy = decode_rollout_policy_json(policy_raw)
    if encode_rollout_policy_json(policy) != policy_raw:
        raise LearningFrontierInputError(
            "freeze_authority_input_invalid",
            "rollout policy is not canonical",
        )
    source = rollout_source_snapshot()
    authority = {
        "experiment_config_snapshot": canonical_experiment_config_snapshot(config),
        "rollout_policy_snapshot": json.loads(policy_raw),
        "feature_schema_snapshot": _feature_schema_snapshot(),
    }
    gates = load_gate_thresholds(gate_thresholds_path)
    dataset, splits = _load_dataset_for_freeze(dataset_manifest_path)
    if tuple(item.evidence.metadata.name for item in splits) != REQUIRED_SPLITS:
        raise AssertionError("dataset loader returned a noncanonical split order")
    for split in splits:
        name = split.evidence.metadata.name
        try:
            validate_experiment_records(split.records, split=name)  # type: ignore[arg-type]
        except LearningFrontierInputError:
            raise
        except (KeyError, OverflowError, RecursionError, TypeError, ValueError) as exc:
            raise LearningFrontierInputError(
                "dataset_split_schema_invalid",
                f"split {name} violates the experiment input contract: {exc}",
            ) from exc
    receipt = _build_freeze_receipt(
        dataset.manifest, gates, path=receipt_path, **authority
    )
    verify_rollout_source(source)
    target = Path(receipt_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        receipt.snapshot_root.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise LearningFrontierInputError(
            "freeze_receipt_conflict", "freeze snapshot directory already exists"
        ) from exc
    snapshots = {
        "manifest.json": dataset.manifest.raw,
        "gates.json": gates.raw,
        "experiment-config.json": config_raw,
        "rollout-policy.json": policy_raw,
        "source.json": _canonical_json(source),
        **{split.evidence.metadata.name + ".jsonl": split.raw for split in splits},
    }
    for name, raw in snapshots.items():
        _write_bytes_once(receipt.snapshot_root / name, raw)
    _write_receipt_once(target, receipt)
    return receipt.as_dict()


def _read_authority_document(path: str | Path, *, label: str) -> bytes:
    target = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(target, flags)
    except OSError as exc:
        raise LearningFrontierInputError(
            "freeze_authority_input_invalid",
            f"cannot open {label}: {exc}",
        ) from exc
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size > MAX_FREEZE_AUTHORITY_DOCUMENT_BYTES
        ):
            raise LearningFrontierInputError(
                "freeze_authority_input_invalid",
                f"{label} must be a bounded regular file",
            )
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            raw = stream.read(MAX_FREEZE_AUTHORITY_DOCUMENT_BYTES + 1)
            after = os.fstat(stream.fileno())
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if (
        not raw
        or len(raw) > MAX_FREEZE_AUTHORITY_DOCUMENT_BYTES
        or len(raw) != before.st_size
        or (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        )
        != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        )
    ):
        raise LearningFrontierInputError(
            "freeze_authority_input_invalid",
            f"{label} is empty or exceeds its byte bound",
        )
    return raw


def _write_receipt_once(target: Path, receipt: FreezeReceipt) -> None:
    _write_bytes_once(target, _canonical_json(receipt.as_dict()))


def _write_bytes_once(target: Path, encoded: bytes) -> None:
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
    except FileExistsError as exc:
        raise LearningFrontierInputError(
            "freeze_receipt_conflict",
            f"write-once freeze receipt path already exists: {target}",
        ) from exc
    except OSError as exc:
        raise LearningFrontierInputError(
            "freeze_receipt_unwritable",
            f"cannot claim freeze receipt path {target}: {exc}",
        ) from exc

    try:
        with os.fdopen(descriptor, "wb") as stream:
            written = stream.write(encoded)
            if written != len(encoded):
                raise OSError("short write while freezing receipt")
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as exc:
        # O_EXCL already burned the authority path. Keeping the artifact makes
        # every retry fail closed even when the failed write happened to look
        # complete in the page cache.
        raise LearningFrontierInputError(
            "freeze_receipt_unwritable",
            f"cannot durably write freeze receipt {target}: {exc}",
        ) from exc


__all__ = ["freeze_learning_frontier_inputs"]
