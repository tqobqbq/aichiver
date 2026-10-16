from __future__ import annotations

import inspect
import json
import os
import stat
from pathlib import Path
from types import TracebackType
from typing import Any, BinaryIO

import pytest

import benchmarks.g2.learning_frontier as public_api
import benchmarks.g2.learning_frontier.dataset as dataset_module
import benchmarks.g2.learning_frontier.freeze as freeze_module
from benchmarks.g2.learning_frontier import (
    LearningFrontierInputError,
    freeze_learning_frontier_inputs,
)
from benchmarks.g2.learning_frontier.dataset import (
    DATASET_MANIFEST_PROFILE,
    F0_GATE_NAMES,
    GATE_THRESHOLDS_PROFILE,
    REQUIRED_SPLITS,
    _load_freeze_receipt_with_raw,
    load_dataset_manifest,
    load_freeze_receipt,
    load_gate_thresholds,
    verify_freeze_receipt,
)
from benchmarks.g2.learning_frontier.experiment import (
    ExperimentConfig,
    experiment_config_to_json,
)
from benchmarks.g2.learning_frontier.rollout_catalog import (
    encode_rollout_policy_json,
)
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.discovery.policy import load_topic_learning_policy
from tests.unit.g2_benchmarks.test_learning_frontier_rollout import _policy

_WINDOWS = {
    "train": ("2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"),
    "validation": ("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z"),
    "frozen_test": ("2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z"),
}


def test_freeze_is_the_only_public_raw_authority_and_accepts_paths_only() -> None:
    assert public_api.__all__ == [
        "REPORT_PROFILE",
        "LearningFrontierInputError",
        "build_f0_report",
        "freeze_learning_frontier_inputs",
    ]
    assert tuple(inspect.signature(freeze_learning_frontier_inputs).parameters) == (
        "dataset_manifest_path",
        "gate_thresholds_path",
        "experiment_config_path",
        "rollout_policy_path",
        "receipt_path",
    )
    assert all(
        parameter.kind is inspect.Parameter.KEYWORD_ONLY
        for parameter in inspect.signature(
            freeze_learning_frontier_inputs
        ).parameters.values()
    )
    for removed in (
        "DatasetEvidence",
        "FreezeReceipt",
        "GateThresholdEvidence",
        "build_freeze_receipt",
        "evaluate_metrics_and_gates",
        "write_freeze_receipt",
    ):
        assert not hasattr(public_api, removed)


def test_freeze_validates_authority_before_all_splits_in_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    authority = _write_inputs(tmp_path)
    authority["dataset_manifest_path"].unlink()
    authority["gate_thresholds_path"].unlink()
    with pytest.raises(LearningFrontierInputError) as missing:
        freeze_learning_frontier_inputs(
            **authority,
            receipt_path=tmp_path / "receipt.json",
        )
    assert missing.value.code == "gate_thresholds_missing"

    authority = _write_inputs(tmp_path)
    receipt_path = tmp_path / "authority" / "freeze-receipt.json"
    observed: list[str] = []
    strict_validator = freeze_module.validate_experiment_records

    def validate(
        records: tuple[dict[str, object], ...], *, split: str
    ) -> tuple[dict[str, object], ...]:
        observed.append(split)
        return strict_validator(records, split=split)  # type: ignore[arg-type]

    monkeypatch.setattr(freeze_module, "validate_experiment_records", validate)
    result = freeze_learning_frontier_inputs(
        **authority,
        receipt_path=receipt_path,
    )

    assert observed == list(REQUIRED_SPLITS)
    assert result == load_freeze_receipt(receipt_path).as_dict()
    assert stat.S_IMODE(receipt_path.stat().st_mode) == 0o600
    receipt = load_freeze_receipt(receipt_path)
    assert stat.S_IMODE(receipt.snapshot_root.stat().st_mode) == 0o700
    for name, original in {
        "manifest.json": authority["dataset_manifest_path"],
        "gates.json": authority["gate_thresholds_path"],
        "experiment-config.json": authority["experiment_config_path"],
        "rollout-policy.json": authority["rollout_policy_path"],
        **{split + ".jsonl": tmp_path / (split + ".jsonl") for split in REQUIRED_SPLITS},
    }.items():
        assert receipt.read_snapshot(name) == original.read_bytes()
        assert stat.S_IMODE((receipt.snapshot_root / name).stat().st_mode) == 0o600
    assert result["dataset_manifest_snapshot"] == json.loads(
        authority["dataset_manifest_path"].read_bytes()
    )
    assert result["gate_thresholds_snapshot"] == json.loads(
        authority["gate_thresholds_path"].read_bytes()
    )
    source = json.loads(receipt.read_snapshot("source.json"))
    assert source["files"] and all(set(item) == {"path", "content"} for item in source["files"])


def test_gate_and_receipt_authority_never_follow_symlinks(
    tmp_path: Path,
) -> None:
    authority = _write_inputs(tmp_path)
    gate_path = authority["gate_thresholds_path"]
    real_gate = tmp_path / "real-f0-gates.json"
    gate_path.replace(real_gate)
    gate_path.symlink_to(real_gate)

    with pytest.raises(LearningFrontierInputError) as gate_error:
        load_gate_thresholds(gate_path)
    assert gate_error.value.code == "gate_thresholds_missing"

    gate_path.unlink()
    real_gate.replace(gate_path)
    receipt_path = tmp_path / "freeze-receipt.json"
    freeze_learning_frontier_inputs(
        **authority,
        receipt_path=receipt_path,
    )
    real_receipt = tmp_path / "real-freeze-receipt.json"
    receipt_path.replace(real_receipt)
    receipt_path.symlink_to(real_receipt)

    with pytest.raises(LearningFrontierInputError) as receipt_error:
        load_freeze_receipt(receipt_path)
    assert receipt_error.value.code == "freeze_receipt_missing"


def test_gate_and_receipt_authority_have_hard_byte_bounds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    authority = _write_inputs(tmp_path)
    receipt_path = tmp_path / "freeze-receipt.json"
    freeze_learning_frontier_inputs(
        **authority,
        receipt_path=receipt_path,
    )
    gate_path = authority["gate_thresholds_path"]
    original_bound = dataset_module.MAX_DATASET_AUTHORITY_DOCUMENT_BYTES

    monkeypatch.setattr(
        dataset_module,
        "MAX_DATASET_AUTHORITY_DOCUMENT_BYTES",
        gate_path.stat().st_size - 1,
    )
    with pytest.raises(LearningFrontierInputError) as gate_error:
        load_gate_thresholds(gate_path)
    assert gate_error.value.code == "gate_thresholds_invalid"

    monkeypatch.setattr(
        dataset_module,
        "MAX_DATASET_AUTHORITY_DOCUMENT_BYTES",
        receipt_path.stat().st_size - 1,
    )
    with pytest.raises(LearningFrontierInputError) as receipt_error:
        load_freeze_receipt(receipt_path)
    assert receipt_error.value.code == "freeze_receipt_invalid"

    monkeypatch.setattr(
        dataset_module,
        "MAX_DATASET_AUTHORITY_DOCUMENT_BYTES",
        original_bound,
    )


def test_receipt_raw_and_typed_authority_come_from_one_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    authority = _write_inputs(tmp_path)
    receipt_path = tmp_path / "freeze-receipt.json"
    freeze_learning_frontier_inputs(
        **authority,
        receipt_path=receipt_path,
    )
    expected_raw = receipt_path.read_bytes()
    read_json_object = dataset_module._read_json_object
    reads = 0

    def counted_read(
        path: Path,
        *,
        missing_code: str,
        invalid_code: str,
    ) -> tuple[bytes, dict[str, Any]]:
        nonlocal reads
        reads += 1
        return read_json_object(
            path,
            missing_code=missing_code,
            invalid_code=invalid_code,
        )

    monkeypatch.setattr(dataset_module, "_read_json_object", counted_read)

    raw, receipt = _load_freeze_receipt_with_raw(receipt_path)

    assert reads == 1
    assert raw == expected_raw
    assert receipt.as_dict() == json.loads(expected_raw)


def test_invalid_experiment_split_never_claims_the_receipt_path(
    tmp_path: Path,
) -> None:
    authority = _write_inputs(
        tmp_path,
        validation_extra={"future_raw_evidence": {"authority": "human"}},
    )
    receipt_path = tmp_path / "freeze-receipt.json"

    with pytest.raises(LearningFrontierInputError) as observed:
        freeze_learning_frontier_inputs(
            **authority,
            receipt_path=receipt_path,
        )

    assert observed.value.code == "dataset_split_schema_invalid"
    assert not receipt_path.exists()


@pytest.mark.parametrize(
    "authority_field",
    ("experiment_config_path", "rollout_policy_path"),
)
def test_noncanonical_precommit_is_rejected_before_any_split_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    authority_field: str,
) -> None:
    authority = _write_inputs(tmp_path)
    target = authority[authority_field]
    target.write_bytes(target.read_bytes() + b" ")
    split_loader_called = False

    def forbidden_split_load(path: str | Path) -> object:
        nonlocal split_loader_called
        split_loader_called = True
        raise AssertionError(f"read split authority before validating {path}")

    monkeypatch.setattr(
        freeze_module,
        "_load_dataset_for_freeze",
        forbidden_split_load,
    )

    with pytest.raises(LearningFrontierInputError) as captured:
        freeze_learning_frontier_inputs(
            **authority,
            receipt_path=tmp_path / "freeze-receipt.json",
        )

    assert captured.value.code == "freeze_authority_input_invalid"
    assert not split_loader_called


def test_existing_receipt_path_is_always_a_write_once_conflict(
    tmp_path: Path,
) -> None:
    authority = _write_inputs(tmp_path)
    receipt_path = tmp_path / "freeze-receipt.json"
    freeze_learning_frontier_inputs(
        **authority,
        receipt_path=receipt_path,
    )
    original = receipt_path.read_bytes()

    with pytest.raises(LearningFrontierInputError) as observed:
        freeze_learning_frontier_inputs(
            **authority,
            receipt_path=receipt_path,
        )

    assert observed.value.code == "freeze_receipt_conflict"
    assert receipt_path.read_bytes() == original


@pytest.mark.parametrize("failed_file", ("manifest.json", "freeze-receipt.json"))
def test_partial_authority_write_burns_the_claimed_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failed_file: str,
) -> None:
    authority = _write_inputs(tmp_path)
    receipt_path = tmp_path / "freeze-receipt.json"
    real_fdopen = os.fdopen
    write_bytes_once = freeze_module._write_bytes_once

    def short_fdopen(descriptor: int, mode: str) -> _ShortStream:
        return _ShortStream(real_fdopen(descriptor, mode))

    def partial_write(target: Path, raw: bytes) -> None:
        if target.name != failed_file:
            write_bytes_once(target, raw)
            return
        with monkeypatch.context() as patch:
            patch.setattr(freeze_module.os, "fdopen", short_fdopen)
            write_bytes_once(target, raw)

    monkeypatch.setattr(freeze_module, "_write_bytes_once", partial_write)
    with pytest.raises(LearningFrontierInputError) as failed:
        freeze_learning_frontier_inputs(
            **authority,
            receipt_path=receipt_path,
        )
    assert failed.value.code == "freeze_receipt_unwritable"
    claimed_path = (
        receipt_path if failed_file == receipt_path.name
        else Path(str(receipt_path) + ".inputs") / failed_file
    )
    assert claimed_path.is_file()
    assert claimed_path.stat().st_size > 0

    monkeypatch.setattr(freeze_module, "_write_bytes_once", write_bytes_once)
    with pytest.raises(LearningFrontierInputError) as retry:
        freeze_learning_frontier_inputs(
            **authority,
            receipt_path=receipt_path,
        )
    assert retry.value.code == "freeze_receipt_conflict"


def test_success_syncs_all_frozen_copies_before_receipt_and_parent_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    authority = _write_inputs(tmp_path)
    receipt_path = tmp_path / "authority" / "freeze-receipt.json"
    real_fsync = os.fsync
    observed: list[tuple[str, int]] = []

    def fsync(descriptor: int) -> None:
        metadata = os.fstat(descriptor)
        observed.append((
            "directory" if stat.S_ISDIR(metadata.st_mode) else "file", metadata.st_ino
        ))
        real_fsync(descriptor)

    monkeypatch.setattr(freeze_module.os, "fsync", fsync)
    freeze_learning_frontier_inputs(
        **authority,
        receipt_path=receipt_path,
    )

    receipt = load_freeze_receipt(receipt_path)
    receipt_sync = ("file", receipt_path.stat().st_ino)
    before_receipt = observed[:observed.index(receipt_sync)]
    assert all(
        ("file", path.stat().st_ino) in before_receipt
        for path in receipt.snapshot_root.iterdir()
    )
    assert ("directory", receipt.snapshot_root.stat().st_ino) in before_receipt
    assert observed[-2:] == [
        receipt_sync, ("directory", receipt_path.parent.stat().st_ino)
    ]


@pytest.mark.parametrize(
    ("document", "side"),
    (("manifest", "original"), ("gates", "original"), ("manifest", "copy"), ("gates", "copy")),
)
def test_receipt_rejects_changed_authority_bytes_even_when_json_values_match(
    tmp_path: Path, document: str, side: str
) -> None:
    authority = _write_inputs(tmp_path)
    receipt_path = tmp_path / "receipt.json"
    freeze_learning_frontier_inputs(**authority, receipt_path=receipt_path)
    receipt = load_freeze_receipt(receipt_path)
    original = authority[
        "dataset_manifest_path" if document == "manifest" else "gate_thresholds_path"
    ]
    changed = original if side == "original" else receipt.snapshot_root / (document + ".json")
    changed.write_bytes(changed.read_bytes() + b" ")

    with pytest.raises(LearningFrontierInputError) as observed:
        verify_freeze_receipt(
            receipt,
            load_dataset_manifest(authority["dataset_manifest_path"]),
            load_gate_thresholds(authority["gate_thresholds_path"]),
        )
    assert observed.value.code == "freeze_receipt_mismatch"


def test_receipt_rejects_changed_frozen_source_copy(tmp_path: Path) -> None:
    authority = _write_inputs(tmp_path)
    receipt_path = tmp_path / "receipt.json"
    freeze_learning_frontier_inputs(**authority, receipt_path=receipt_path)
    receipt = load_freeze_receipt(receipt_path)
    source_path = receipt.snapshot_root / "source.json"
    source = json.loads(source_path.read_bytes())
    source["files"][0]["content"] += "\n# changed frozen source\n"
    source_path.write_bytes(dataset_module._canonical_json(source))

    with pytest.raises(LearningFrontierInputError) as observed:
        receipt.verify_source()
    assert observed.value.code == "rollout_source_mismatch"


class _ShortStream:
    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream

    def __enter__(self) -> _ShortStream:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._stream.close()

    def write(self, payload: bytes) -> int:
        return self._stream.write(payload[: max(1, len(payload) // 2)])

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def flush(self) -> None:
        self._stream.flush()

    def fileno(self) -> int:
        return self._stream.fileno()


def _write_inputs(
    root: Path,
    *,
    validation_extra: dict[str, object] | None = None,
) -> dict[str, Path]:
    splits: dict[str, dict[str, object]] = {}
    for name, (window_start, window_end) in _WINDOWS.items():
        row = _page_row(name)
        if name == "validation" and validation_extra:
            row.update(validation_extra)
        split_path = root / f"{name}.jsonl"
        split_path.write_text(
            json.dumps(row, allow_nan=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        splits[name] = {
            "path": split_path.name,
            "record_count": 1,
            "window_start": window_start,
            "window_end": window_end,
        }
    manifest_path = root / "dataset-manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "profile": DATASET_MANIFEST_PROFILE,
                "dataset_id": "freeze-authority-fixture",
                "grouping_fields": [
                    "apex",
                    "template",
                    "language",
                    "page_length",
                ],
                "splits": splits,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    gates_path = root / "f0-gates.json"
    gates_path.write_text(
        json.dumps(
            {
                "profile": GATE_THRESHOLDS_PROFILE,
                "dataset_manifest_snapshot": json.loads(manifest_path.read_bytes()),
                "confidence_interval": {
                    "method": "stratified-bootstrap-v1",
                    "confidence_level": 0.95,
                    "resamples": 1_000,
                    "seed": 7,
                },
                "minimum_slice_sizes": {name: 1 for name in F0_GATE_NAMES},
                "thresholds": {
                    "page_strong_auprc_min": 0.5,
                    "link_direct_ndcg_at_k_lift_min": 0.0,
                    "one_hop_exact_sample_count_min": 1,
                    "weak_expansion_error_delta_max": 0.0,
                    "admission_high_value_recall_min": 0.5,
                    "urgency_never_attempted_starvation_rate_max": 0.1,
                    "urgency_unreachable_threshold_round_rate_max": 0.1,
                    "feature_candidates_per_second_min": 1.0,
                },
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    config_path = root / "experiment-config.json"
    config_path.write_text(
        experiment_config_to_json(
            ExperimentConfig(
                policy=load_topic_learning_policy(),
                matcher=KeywordMatcherSnapshot.from_terms(
                    version="freeze-authority-v1",
                    canonical_name="alpha",
                ),
                seed="freeze-authority-seed",
            )
        ),
        encoding="ascii",
    )
    policy_path = root / "rollout-policy.json"
    policy_path.write_bytes(encode_rollout_policy_json(_policy()))
    return {
        "dataset_manifest_path": manifest_path,
        "gate_thresholds_path": gates_path,
        "experiment_config_path": config_path,
        "rollout_policy_path": policy_path,
    }


def _page_row(split: str) -> dict[str, object]:
    observed_at = _WINDOWS[split][0]
    return {
        "record_id": f"{split}-1",
        "kind": "page",
        "observed_at": observed_at,
        "group": {
            "apex": f"{split}.example",
            "template": f"{split}-template",
            "language": "en",
            "page_length": "medium",
        },
        "document": f"raw {split} document",
        "noisy": False,
        "label_observations": [
            {
                "id": 1,
                "created_at": observed_at,
                "label": "strong",
                "source_kind": "human",
                "sample_weight": 1.0,
                "provider": None,
                "model": None,
                "prompt_version": None,
            }
        ],
    }
