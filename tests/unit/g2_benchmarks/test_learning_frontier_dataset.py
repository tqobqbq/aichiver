from __future__ import annotations

import json
from pathlib import Path

import pytest

import benchmarks.g2.learning_frontier.dataset as dataset_module
from benchmarks.g2.learning_frontier.dataset import (
    DATASET_MANIFEST_PROFILE,
    LearningFrontierInputError,
    load_dataset_evidence,
    load_dataset_manifest,
    load_dataset_split,
    load_freeze_receipt,
)
from benchmarks.g2.learning_frontier.freeze import freeze_learning_frontier_inputs
from tests.unit.g2_benchmarks.test_learning_frontier_freeze import _write_inputs

_WINDOWS = {
    "train": ("2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"),
    "validation": ("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z"),
    "frozen_test": ("2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z"),
}


def test_manifest_and_selected_split_never_touch_frozen_test_bytes(
    tmp_path: Path,
) -> None:
    manifest_path = _write_dataset(tmp_path, missing={"frozen_test"})

    manifest = load_dataset_manifest(manifest_path)
    validation = load_dataset_split(manifest, "validation")

    assert manifest.raw == manifest_path.read_bytes()
    assert manifest.snapshot["splits"]["frozen_test"]["path"] == "frozen_test.jsonl"
    assert tuple(row["record_id"] for row in validation.records) == ("validation-1",)
    with pytest.raises(LearningFrontierInputError) as observed:
        load_dataset_evidence(manifest_path)
    assert observed.value.code == "dataset_split_missing"


@pytest.mark.parametrize(
    ("identity", "leaked_value"),
    [("apex", "train.example"), ("template", "train-template")],
)
def test_full_evidence_verifies_every_split_and_cross_split_identities(
    tmp_path: Path,
    identity: str,
    leaked_value: str,
) -> None:
    manifest_path = _write_dataset(tmp_path)
    evidence = load_dataset_evidence(manifest_path)

    assert evidence.as_dict()["total_record_count"] == 3
    frozen = _raw_row("frozen_test")
    frozen_group = frozen["group"]
    assert isinstance(frozen_group, dict)
    frozen_group[identity] = leaked_value
    _rewrite_split(manifest_path, "frozen_test", [frozen])

    with pytest.raises(
        LearningFrontierInputError,
        match=rf"{identity} identity '{leaked_value}'",
    ) as observed:
        load_dataset_evidence(manifest_path)
    assert observed.value.code == "dataset_leakage_identity_overlap"


def test_dataset_accepts_unrecognized_raw_fields_for_the_producer_to_validate(
    tmp_path: Path,
) -> None:
    manifest_path = _write_dataset(tmp_path)
    train = _raw_row("train")
    train["future_raw_evidence"] = {"authority": "human", "weights": [1, 2]}
    _rewrite_split(manifest_path, "train", [train])

    loaded = load_dataset_split(load_dataset_manifest(manifest_path), "train")

    assert loaded.records[0]["future_raw_evidence"] == {
        "authority": "human",
        "weights": [1, 2],
    }


@pytest.mark.parametrize("changed", ("original", "frozen_copy"))
def test_split_bytes_must_match_the_frozen_copy(tmp_path: Path, changed: str) -> None:
    inputs = _write_inputs(tmp_path)
    receipt_path = tmp_path / "receipt.json"
    freeze_learning_frontier_inputs(**inputs, receipt_path=receipt_path)
    receipt = load_freeze_receipt(receipt_path)
    target = (
        tmp_path / "train.jsonl"
        if changed == "original"
        else receipt.snapshot_root / "train.jsonl"
    )
    target.write_bytes(target.read_bytes().replace(b"raw train document", b"new train document"))

    with pytest.raises(LearningFrontierInputError) as observed:
        load_dataset_split(
            load_dataset_manifest(inputs["dataset_manifest_path"]), "train", receipt=receipt
        )
    assert observed.value.code == "dataset_split_snapshot_mismatch"


def test_manifest_and_split_authority_never_follow_symlinks(
    tmp_path: Path,
) -> None:
    manifest_path = _write_dataset(tmp_path)
    real_manifest = tmp_path / "real-dataset-manifest.json"
    manifest_path.replace(real_manifest)
    manifest_path.symlink_to(real_manifest)

    with pytest.raises(LearningFrontierInputError) as manifest_error:
        load_dataset_manifest(manifest_path)
    assert manifest_error.value.code == "dataset_manifest_missing"

    manifest_path.unlink()
    real_manifest.replace(manifest_path)
    manifest = load_dataset_manifest(manifest_path)
    split_path = tmp_path / "train.jsonl"
    real_split = tmp_path / "real-train.jsonl"
    split_path.replace(real_split)
    split_path.symlink_to(real_split)

    with pytest.raises(LearningFrontierInputError) as split_error:
        load_dataset_split(manifest, "train")
    assert split_error.value.code == "dataset_split_missing"


def test_manifest_and_split_authority_have_hard_byte_bounds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest_path = _write_dataset(tmp_path)
    original_bound = dataset_module.MAX_DATASET_AUTHORITY_DOCUMENT_BYTES
    monkeypatch.setattr(
        dataset_module,
        "MAX_DATASET_AUTHORITY_DOCUMENT_BYTES",
        manifest_path.stat().st_size - 1,
    )
    with pytest.raises(LearningFrontierInputError) as manifest_error:
        load_dataset_manifest(manifest_path)
    assert manifest_error.value.code == "dataset_manifest_invalid"

    monkeypatch.setattr(
        dataset_module,
        "MAX_DATASET_AUTHORITY_DOCUMENT_BYTES",
        original_bound,
    )
    manifest = load_dataset_manifest(manifest_path)
    split_path = tmp_path / "train.jsonl"
    monkeypatch.setattr(
        dataset_module,
        "MAX_DATASET_SPLIT_BYTES",
        split_path.stat().st_size - 1,
    )
    with pytest.raises(LearningFrontierInputError) as split_error:
        load_dataset_split(manifest, "train")
    assert split_error.value.code == "dataset_split_unreadable"


def test_authority_read_rejects_unstable_descriptor_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest_path = _write_dataset(tmp_path)
    identities = iter(((1,), (2,)))
    monkeypatch.setattr(
        dataset_module,
        "_file_identity",
        lambda _metadata: next(identities),
    )

    with pytest.raises(LearningFrontierInputError) as observed:
        load_dataset_manifest(manifest_path)
    assert observed.value.code == "dataset_manifest_invalid"


def test_record_must_fall_inside_its_declared_split_window(tmp_path: Path) -> None:
    manifest_path = _write_dataset(tmp_path)
    train = _raw_row("train")
    train["observed_at"] = _WINDOWS["validation"][0]
    _rewrite_split(manifest_path, "train", [train])

    with pytest.raises(LearningFrontierInputError) as observed:
        load_dataset_split(load_dataset_manifest(manifest_path), "train")
    assert observed.value.code == "dataset_record_outside_window"


def test_full_evidence_rejects_record_id_reuse_across_splits(tmp_path: Path) -> None:
    manifest_path = _write_dataset(tmp_path)
    frozen = _raw_row("frozen_test")
    frozen["record_id"] = "train-1"
    _rewrite_split(manifest_path, "frozen_test", [frozen])

    with pytest.raises(LearningFrontierInputError) as observed:
        load_dataset_evidence(manifest_path)
    assert observed.value.code == "dataset_record_overlap"


@pytest.mark.parametrize("defect", ["kind", "group"])
def test_split_requires_a_known_kind_and_canonical_group(
    tmp_path: Path,
    defect: str,
) -> None:
    manifest_path = _write_dataset(tmp_path)
    validation = _raw_row("validation")
    if defect == "kind":
        validation["kind"] = "precomputed_metric"
    else:
        group = validation["group"]
        assert isinstance(group, dict)
        group["extra_slice"] = "forbidden"
    _rewrite_split(manifest_path, "validation", [validation])

    with pytest.raises(LearningFrontierInputError) as observed:
        load_dataset_split(load_dataset_manifest(manifest_path), "validation")
    assert observed.value.code == "dataset_split_invalid"


@pytest.mark.parametrize(
    "field",
    [
        "prediction",
        "predicted_score",
        "normal_admitted",
        "threshold_reachable",
        "elapsed_seconds",
        "metric_payload",
        "replay_outcome",
    ],
)
def test_dataset_rejects_derived_fields_at_any_depth(
    tmp_path: Path,
    field: str,
) -> None:
    manifest_path = _write_dataset(tmp_path)
    validation = _raw_row("validation")
    validation["opaque"] = {field: 1}
    _rewrite_split(manifest_path, "validation", [validation])

    with pytest.raises(LearningFrontierInputError, match=field) as observed:
        load_dataset_split(load_dataset_manifest(manifest_path), "validation")
    assert observed.value.code == "dataset_derived_field_forbidden"


def test_unknown_manifest_profile_is_rejected_without_a_compatibility_path(
    tmp_path: Path,
) -> None:
    manifest_path = _write_dataset(tmp_path)
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload["profile"] = DATASET_MANIFEST_PROFILE + "-unsupported"
    manifest_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(LearningFrontierInputError) as observed:
        load_dataset_manifest(manifest_path)
    assert observed.value.code == "dataset_manifest_invalid"


def test_split_json_must_be_finite_and_have_unique_keys(tmp_path: Path) -> None:
    manifest_path = _write_dataset(tmp_path)
    train_path = tmp_path / "train.jsonl"
    train_path.write_text(
        '{"record_id":"train-1","record_id":"train-2",'
        '"kind":"page","observed_at":"2026-01-01T00:00:00Z",'
        '"group":{"apex":"train.example","template":"train-template",'
        '"language":"en","page_length":"medium"},"evidence":NaN}\n',
        encoding="utf-8",
    )
    _bind_split(manifest_path, "train", train_path, record_count=1)

    with pytest.raises(LearningFrontierInputError) as observed:
        load_dataset_split(load_dataset_manifest(manifest_path), "train")
    assert observed.value.code == "dataset_split_invalid"


def _write_dataset(tmp_path: Path, *, missing: set[str] | None = None) -> Path:
    missing = missing or set()
    splits: dict[str, dict[str, object]] = {}
    for name, (window_start, window_end) in _WINDOWS.items():
        split_path = tmp_path / f"{name}.jsonl"
        if name not in missing:
            _write_jsonl(split_path, [_raw_row(name)])
        splits[name] = {
            "path": split_path.name,
            "record_count": 1,
            "window_start": window_start,
            "window_end": window_end,
        }
    manifest_path = tmp_path / "dataset-manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "profile": DATASET_MANIFEST_PROFILE,
                "dataset_id": "raw-envelope-fixture",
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
    return manifest_path


def _raw_row(split: str) -> dict[str, object]:
    return {
        "record_id": f"{split}-1",
        "kind": "page",
        "observed_at": _WINDOWS[split][0],
        "group": {
            "apex": f"{split}.example",
            "template": f"{split}-template",
            "language": "en",
            "page_length": "medium",
        },
        "document": f"raw {split} document",
        "gold_label": "strong",
        "sample_weight": 1.0,
    }


def _rewrite_split(
    manifest_path: Path,
    split: str,
    rows: list[dict[str, object]],
) -> None:
    split_path = manifest_path.parent / f"{split}.jsonl"
    _write_jsonl(split_path, rows)
    _bind_split(manifest_path, split, split_path, record_count=len(rows))


def _bind_split(
    manifest_path: Path,
    split: str,
    split_path: Path,
    *,
    record_count: int,
) -> None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["splits"][split]["path"] = split_path.name
    manifest["splits"][split]["record_count"] = record_count
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")


def _write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text(
        "".join(
            json.dumps(row, allow_nan=False, sort_keys=True) + "\n" for row in rows
        ),
        encoding="utf-8",
    )
