"""Content-addressed raw evidence for the learning/frontier benchmark.

This module owns the dataset envelope, never an experiment's row schema.  It
binds split bytes, time windows, record identities, kinds, and leakage groups.
The experiment producer alone validates the kind-specific raw observations and
derives predictions, replay outcomes, and metrics from them.
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

DATASET_MANIFEST_PROFILE = "aichiver-learning-frontier-dataset-manifest-v1"
GATE_THRESHOLDS_PROFILE = "aichiver-learning-frontier-f0-gates-v1"
FREEZE_RECEIPT_PROFILE = "aichiver-learning-frontier-freeze-receipt-v2"

MAX_DATASET_AUTHORITY_DOCUMENT_BYTES = 1 * 1024 * 1024
MAX_DATASET_SPLIT_BYTES = 256 * 1024 * 1024
_READ_CHUNK_BYTES = 1024 * 1024
_MISSING_OPEN_ERRNOS = frozenset(
    {errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENODEV, errno.ENXIO}
)

REQUIRED_SPLITS = ("train", "validation", "frozen_test")
IDENTITY_GROUPING_FIELDS = ("apex", "template")
STRATIFICATION_GROUPING_FIELDS = ("language", "page_length")
REQUIRED_GROUPING_FIELDS = IDENTITY_GROUPING_FIELDS + STRATIFICATION_GROUPING_FIELDS
RECORD_KINDS = frozenset(
    {
        "page",
        "html_link_direct",
        "one_hop",
        "admission",
        "urgency",
        "feature_throughput",
    }
)
_DERIVED_FIELD_MARKERS = ("predict", "outcome", "metric", "replay")
_DERIVED_OUTPUT_FIELDS = frozenset(
    {
        "baseline_prediction",
        "candidate_count",
        "elapsed_seconds",
        "fast_override",
        "final_admitted",
        "gold_source",
        "gold_value",
        "lower_bound",
        "normal_admitted",
        "sample_type",
        "shadow_prediction",
        "starved",
        "threshold_reachable",
        "weak_prediction",
    }
)
F0_GATE_NAMES = (
    "page_strong_auprc_min",
    "link_direct_ndcg_at_k_lift_min",
    "one_hop_exact_sample_count_min",
    "weak_expansion_error_delta_max",
    "admission_high_value_recall_min",
    "urgency_never_attempted_starvation_rate_max",
    "urgency_unreachable_threshold_round_rate_max",
    "feature_candidates_per_second_min",
)

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_MANIFEST_FIELDS = frozenset({"profile", "dataset_id", "grouping_fields", "splits"})
_SPLIT_FIELDS = frozenset(
    {"path", "sha256", "record_count", "window_start", "window_end"}
)
_GATE_FIELDS = frozenset(
    {
        "profile",
        "dataset_manifest_sha256",
        "confidence_interval",
        "minimum_slice_sizes",
        "thresholds",
    }
)
_CONFIDENCE_FIELDS = frozenset({"method", "confidence_level", "resamples", "seed"})
_FREEZE_FIELDS = frozenset(
    {
        "profile",
        "dataset_manifest_sha256",
        "gate_thresholds_sha256",
        "frozen_test_sha256",
        "experiment_config_sha256",
        "rollout_policy_sha256",
        "experiment_code_sha256",
        "feature_schema_sha256",
        "rollout_code_sha256",
    }
)


class LearningFrontierInputError(ValueError):
    """One stable fail-closed input reason suitable for an audit report."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class SplitMetadata:
    name: str
    path: str
    sha256: str
    record_count: int
    window_start: str
    window_end: str

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "path": self.path,
            "sha256": self.sha256,
            "record_count": self.record_count,
            "window_start": self.window_start,
            "window_end": self.window_end,
        }


@dataclass(frozen=True, slots=True)
class DatasetManifest:
    path: str
    sha256: str
    dataset_id: str
    grouping_fields: tuple[str, ...]
    splits: tuple[SplitMetadata, ...]

    def split(self, name: str) -> SplitMetadata:
        if name not in REQUIRED_SPLITS:
            raise ValueError(f"split must be one of: {', '.join(REQUIRED_SPLITS)}")
        return next(item for item in self.splits if item.name == name)

    @property
    def frozen_test_sha256(self) -> str:
        return self.split("frozen_test").sha256

    def as_dict(self) -> dict[str, object]:
        return {
            "manifest_path": self.path,
            "manifest_sha256": self.sha256,
            "dataset_id": self.dataset_id,
            "grouping_fields": list(self.grouping_fields),
            "declared_record_count": sum(item.record_count for item in self.splits),
            "splits": {item.name: item.as_dict() for item in self.splits},
        }


@dataclass(frozen=True, slots=True)
class SplitEvidence:
    metadata: SplitMetadata
    record_kind_counts: tuple[tuple[str, int], ...]
    identity_counts: tuple[tuple[str, int], ...]

    def as_dict(self) -> dict[str, object]:
        return {
            **self.metadata.as_dict(),
            "record_kind_counts": dict(self.record_kind_counts),
            "identity_counts": dict(self.identity_counts),
        }


@dataclass(frozen=True, slots=True)
class DatasetEvidence:
    manifest: DatasetManifest
    splits: tuple[SplitEvidence, ...]

    @property
    def frozen_test_sha256(self) -> str:
        return self.manifest.frozen_test_sha256

    def as_dict(self) -> dict[str, object]:
        return {
            "manifest_path": self.manifest.path,
            "manifest_sha256": self.manifest.sha256,
            "dataset_id": self.manifest.dataset_id,
            "grouping_fields": list(self.manifest.grouping_fields),
            "total_record_count": sum(
                item.metadata.record_count for item in self.splits
            ),
            "splits": {item.metadata.name: item.as_dict() for item in self.splits},
        }


@dataclass(frozen=True, slots=True)
class GateThresholdEvidence:
    path: str
    sha256: str
    dataset_manifest_sha256: str
    confidence_interval: tuple[tuple[str, object], ...]
    minimum_slice_sizes: tuple[tuple[str, int], ...]
    thresholds: tuple[tuple[str, int | float], ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "sha256": self.sha256,
            "dataset_manifest_sha256": self.dataset_manifest_sha256,
            "confidence_interval": dict(self.confidence_interval),
            "minimum_slice_sizes": dict(self.minimum_slice_sizes),
            "thresholds": dict(self.thresholds),
        }


@dataclass(frozen=True, slots=True)
class FreezeReceipt:
    dataset_manifest_sha256: str
    gate_thresholds_sha256: str
    frozen_test_sha256: str
    experiment_config_sha256: str
    rollout_policy_sha256: str
    experiment_code_sha256: str
    feature_schema_sha256: str
    rollout_code_sha256: str

    def as_dict(self) -> dict[str, str]:
        return {
            "profile": FREEZE_RECEIPT_PROFILE,
            "dataset_manifest_sha256": self.dataset_manifest_sha256,
            "gate_thresholds_sha256": self.gate_thresholds_sha256,
            "frozen_test_sha256": self.frozen_test_sha256,
            "experiment_config_sha256": self.experiment_config_sha256,
            "rollout_policy_sha256": self.rollout_policy_sha256,
            "experiment_code_sha256": self.experiment_code_sha256,
            "feature_schema_sha256": self.feature_schema_sha256,
            "rollout_code_sha256": self.rollout_code_sha256,
        }


@dataclass(frozen=True, slots=True)
class DatasetSplit:
    evidence: SplitEvidence
    records: tuple[dict[str, object], ...]
    record_ids: frozenset[str]
    apex_identities: frozenset[object]
    template_identities: frozenset[object]


def load_dataset_split(
    manifest: DatasetManifest,
    split: str,
) -> DatasetSplit:
    """Load and verify exactly one raw split; no other split path is touched."""

    if type(manifest) is not DatasetManifest:
        raise TypeError("manifest must be a DatasetManifest")
    return _load_split_records(manifest, manifest.split(split))


def load_dataset_manifest(path: str | Path) -> DatasetManifest:
    """Load only manifest metadata, without opening or statting split paths."""

    manifest_path = Path(path)
    raw, payload = _read_json_object(
        manifest_path,
        missing_code="dataset_manifest_missing",
        invalid_code="dataset_manifest_invalid",
    )
    _require_exact_fields(payload, _MANIFEST_FIELDS, label="dataset manifest")
    if payload["profile"] != DATASET_MANIFEST_PROFILE:
        _raise("dataset_manifest_invalid", "dataset manifest profile is unsupported")
    dataset_id = _required_text(payload["dataset_id"], label="dataset_id")
    grouping_fields = _string_tuple(payload["grouping_fields"], label="grouping_fields")
    if grouping_fields != REQUIRED_GROUPING_FIELDS:
        _raise(
            "dataset_manifest_invalid",
            "grouping_fields must be exactly apex/template/language/page_length",
        )
    split_payloads = payload["splits"]
    if not isinstance(split_payloads, dict) or set(split_payloads) != set(
        REQUIRED_SPLITS
    ):
        _raise(
            "dataset_manifest_invalid",
            "splits must be exactly train, validation, frozen_test",
        )

    windows: list[tuple[str, datetime, datetime]] = []
    splits: list[SplitMetadata] = []
    for name in REQUIRED_SPLITS:
        split_payload = split_payloads[name]
        if not isinstance(split_payload, dict):
            _raise("dataset_manifest_invalid", f"split {name} must be an object")
        _require_exact_fields(split_payload, _SPLIT_FIELDS, label=f"split {name}")
        relative_path = _safe_relative_path(
            split_payload["path"], label=f"split {name} path"
        )
        expected_sha256 = _sha256_text(
            split_payload["sha256"], label=f"split {name} sha256"
        )
        expected_count = _positive_int(
            split_payload["record_count"],
            label=f"split {name} record_count",
        )
        start = _utc_timestamp(
            split_payload["window_start"], label=f"split {name} window_start"
        )
        end = _utc_timestamp(
            split_payload["window_end"], label=f"split {name} window_end"
        )
        if start >= end:
            _raise("dataset_manifest_invalid", f"split {name} window must be non-empty")
        windows.append((name, start, end))
        splits.append(
            SplitMetadata(
                name=name,
                path=relative_path,
                sha256=expected_sha256,
                record_count=expected_count,
                window_start=str(split_payload["window_start"]),
                window_end=str(split_payload["window_end"]),
            )
        )

    for previous, current in zip(windows, windows[1:]):
        if previous[2] > current[1]:
            _raise(
                "dataset_split_window_overlap",
                f"{previous[0]} and {current[0]} time windows overlap",
            )
    return DatasetManifest(
        path=str(manifest_path),
        sha256=hashlib.sha256(raw).hexdigest(),
        dataset_id=dataset_id,
        grouping_fields=grouping_fields,
        splits=tuple(splits),
    )


def load_dataset_evidence(path: str | Path) -> DatasetEvidence:
    """Fully verify all splits for freezing, including cross-split leakage."""

    evidence, _splits = _load_dataset_for_freeze(path)
    return evidence


def _load_dataset_for_freeze(
    path: str | Path,
) -> tuple[DatasetEvidence, tuple[DatasetSplit, ...]]:
    """Load every raw byte once and retain records for the freeze authority."""

    manifest = load_dataset_manifest(path)
    loaded = tuple(load_dataset_split(manifest, name) for name in REQUIRED_SPLITS)
    _require_disjoint_records(loaded)
    _require_disjoint_identities(loaded)
    return (
        DatasetEvidence(
            manifest=manifest,
            splits=tuple(item.evidence for item in loaded),
        ),
        loaded,
    )


def load_gate_thresholds(path: str | Path) -> GateThresholdEvidence:
    """Load the complete numerical F0 policy without supplying defaults."""

    gate_path = Path(path)
    raw, payload = _read_json_object(
        gate_path,
        missing_code="gate_thresholds_missing",
        invalid_code="gate_thresholds_invalid",
    )
    _require_exact_fields(payload, _GATE_FIELDS, label="gate thresholds")
    if payload["profile"] != GATE_THRESHOLDS_PROFILE:
        _raise("gate_thresholds_invalid", "gate threshold profile is unsupported")
    dataset_digest = _sha256_text(
        payload["dataset_manifest_sha256"],
        label="dataset_manifest_sha256",
    )
    confidence = payload["confidence_interval"]
    if not isinstance(confidence, dict):
        _raise("gate_thresholds_invalid", "confidence_interval must be an object")
    _require_exact_fields(confidence, _CONFIDENCE_FIELDS, label="confidence_interval")
    method = _required_text(confidence["method"], label="confidence_interval.method")
    if method != "stratified-bootstrap-v1":
        _raise(
            "gate_thresholds_invalid",
            "confidence_interval.method must be stratified-bootstrap-v1",
        )
    confidence_level = _finite_number(
        confidence["confidence_level"], label="confidence_interval.confidence_level"
    )
    if not 0.0 < confidence_level < 1.0:
        _raise("gate_thresholds_invalid", "confidence level must be in (0, 1)")
    resamples = _positive_int(
        confidence["resamples"], label="confidence_interval.resamples"
    )
    if resamples < 1_000:
        _raise(
            "gate_thresholds_invalid",
            "confidence interval requires at least 1000 resamples",
        )
    seed = _nonnegative_int(confidence["seed"], label="confidence_interval.seed")

    minimum_slice_sizes = _gate_mapping(
        payload["minimum_slice_sizes"],
        label="minimum_slice_sizes",
        parser=_positive_int,
    )
    thresholds = _gate_mapping(
        payload["thresholds"],
        label="thresholds",
        parser=_threshold_number,
    )
    threshold_values = dict(thresholds)
    _bounded_threshold(threshold_values, "page_strong_auprc_min", 0.0, 1.0)
    _bounded_threshold(threshold_values, "link_direct_ndcg_at_k_lift_min", -1.0, 1.0)
    exact_count = threshold_values["one_hop_exact_sample_count_min"]
    if (
        isinstance(exact_count, bool)
        or not isinstance(exact_count, int)
        or exact_count < 1
    ):
        _raise(
            "gate_thresholds_invalid",
            "one_hop_exact_sample_count_min must be a positive integer",
        )
    _bounded_threshold(threshold_values, "weak_expansion_error_delta_max", -1.0, 1.0)
    _bounded_threshold(threshold_values, "admission_high_value_recall_min", 0.0, 1.0)
    _bounded_threshold(
        threshold_values,
        "urgency_never_attempted_starvation_rate_max",
        0.0,
        1.0,
    )
    _bounded_threshold(
        threshold_values,
        "urgency_unreachable_threshold_round_rate_max",
        0.0,
        1.0,
    )
    if threshold_values["feature_candidates_per_second_min"] <= 0:
        _raise(
            "gate_thresholds_invalid",
            "feature_candidates_per_second_min must be greater than zero",
        )
    return GateThresholdEvidence(
        path=str(gate_path),
        sha256=hashlib.sha256(raw).hexdigest(),
        dataset_manifest_sha256=dataset_digest,
        confidence_interval=(
            ("method", method),
            ("confidence_level", confidence_level),
            ("resamples", resamples),
            ("seed", seed),
        ),
        minimum_slice_sizes=minimum_slice_sizes,
        thresholds=thresholds,
    )


def load_freeze_receipt(path: str | Path) -> FreezeReceipt:
    """Load one strict receipt from a bounded, stable file snapshot."""

    return _load_freeze_receipt_with_raw(path)[1]


def _load_freeze_receipt_with_raw(
    path: str | Path,
) -> tuple[bytes, FreezeReceipt]:
    """Return exact receipt bytes and typed authority from the same read."""

    receipt_path = Path(path)
    raw, payload = _read_json_object(
        receipt_path,
        missing_code="freeze_receipt_missing",
        invalid_code="freeze_receipt_invalid",
    )
    _require_exact_fields(payload, _FREEZE_FIELDS, label="freeze receipt")
    if payload["profile"] != FREEZE_RECEIPT_PROFILE:
        _raise("freeze_receipt_invalid", "freeze receipt profile is unsupported")
    return (
        raw,
        FreezeReceipt(
            dataset_manifest_sha256=_sha256_text(
                payload["dataset_manifest_sha256"],
                label="dataset_manifest_sha256",
            ),
            gate_thresholds_sha256=_sha256_text(
                payload["gate_thresholds_sha256"],
                label="gate_thresholds_sha256",
            ),
            frozen_test_sha256=_sha256_text(
                payload["frozen_test_sha256"], label="frozen_test_sha256"
            ),
            experiment_config_sha256=_sha256_text(
                payload["experiment_config_sha256"],
                label="experiment_config_sha256",
            ),
            rollout_policy_sha256=_sha256_text(
                payload["rollout_policy_sha256"],
                label="rollout_policy_sha256",
            ),
            experiment_code_sha256=_sha256_text(
                payload["experiment_code_sha256"],
                label="experiment_code_sha256",
            ),
            feature_schema_sha256=_sha256_text(
                payload["feature_schema_sha256"],
                label="feature_schema_sha256",
            ),
            rollout_code_sha256=_sha256_text(
                payload["rollout_code_sha256"],
                label="rollout_code_sha256",
            ),
        ),
    )


def verify_freeze_receipt(
    receipt: FreezeReceipt,
    manifest: DatasetManifest,
    gates: GateThresholdEvidence,
) -> None:
    if (
        receipt.dataset_manifest_sha256 != manifest.sha256
        or receipt.gate_thresholds_sha256 != gates.sha256
        or receipt.frozen_test_sha256 != manifest.frozen_test_sha256
        or gates.dataset_manifest_sha256 != manifest.sha256
    ):
        _raise(
            "freeze_receipt_digest_mismatch",
            "freeze receipt does not match the manifest metadata and gates",
        )


def _build_freeze_receipt(
    manifest: DatasetManifest,
    gates: GateThresholdEvidence,
    *,
    experiment_config_sha256: str,
    rollout_policy_sha256: str,
    experiment_code_sha256: str,
    feature_schema_sha256: str,
    rollout_code_sha256: str,
) -> FreezeReceipt:
    if gates.dataset_manifest_sha256 != manifest.sha256:
        _raise(
            "gate_dataset_digest_mismatch",
            "gate thresholds are not bound to this dataset manifest",
        )
    return FreezeReceipt(
        dataset_manifest_sha256=manifest.sha256,
        gate_thresholds_sha256=gates.sha256,
        frozen_test_sha256=manifest.frozen_test_sha256,
        experiment_config_sha256=_sha256_text(
            experiment_config_sha256,
            label="experiment_config_sha256",
        ),
        rollout_policy_sha256=_sha256_text(
            rollout_policy_sha256,
            label="rollout_policy_sha256",
        ),
        experiment_code_sha256=_sha256_text(
            experiment_code_sha256,
            label="experiment_code_sha256",
        ),
        feature_schema_sha256=_sha256_text(
            feature_schema_sha256,
            label="feature_schema_sha256",
        ),
        rollout_code_sha256=_sha256_text(
            rollout_code_sha256,
            label="rollout_code_sha256",
        ),
    )


def _load_split_records(
    manifest: DatasetManifest,
    metadata: SplitMetadata,
) -> DatasetSplit:
    name = metadata.name
    split_path = Path(manifest.path).parent / metadata.path
    raw = _read_bounded_regular(
        split_path,
        maximum=MAX_DATASET_SPLIT_BYTES,
        label=f"split {name}",
        missing_code="dataset_split_missing",
        unreadable_code="dataset_split_unreadable",
    )
    actual_sha256 = hashlib.sha256(raw).hexdigest()
    if actual_sha256 != metadata.sha256:
        _raise(
            "dataset_split_digest_mismatch",
            f"split {name} sha256 does not match manifest",
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        _raise("dataset_split_invalid", f"split {name} is not UTF-8: {exc}")
    lines = text.splitlines()
    if any(not line.strip() for line in lines):
        _raise("dataset_split_invalid", f"split {name} contains a blank JSONL record")
    if len(lines) != metadata.record_count:
        _raise(
            "dataset_split_count_mismatch",
            f"split {name} has {len(lines)} records; "
            f"manifest declares {metadata.record_count}",
        )
    window_start = _utc_timestamp(
        metadata.window_start,
        label=f"split {name} window_start",
    )
    window_end = _utc_timestamp(
        metadata.window_end,
        label=f"split {name} window_end",
    )
    record_ids: set[str] = set()
    apex_identities: set[object] = set()
    template_identities: set[object] = set()
    records: list[dict[str, object]] = []
    kind_counts = {kind: 0 for kind in sorted(RECORD_KINDS)}
    for line_number, line in enumerate(lines, 1):
        try:
            record = json.loads(
                line,
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
        except (json.JSONDecodeError, ValueError, RecursionError) as exc:
            _raise(
                "dataset_split_invalid",
                f"split {name} line {line_number} is not strict JSON: {exc}",
            )
        if not isinstance(record, dict):
            _raise(
                "dataset_split_invalid",
                f"split {name} line {line_number} must be an object",
            )
        label = f"split {name} line {line_number}"
        _reject_derived_fields(record, label=label)
        record_id = _required_text(
            record.get("record_id"),
            label=f"{label} record_id",
        )
        if record_id in record_ids:
            _raise(
                "dataset_record_overlap",
                f"split {name} repeats record_id {record_id!r}",
            )
        record_ids.add(record_id)
        kind = record.get("kind")
        if kind not in RECORD_KINDS:
            _raise(
                "dataset_split_invalid",
                f"split {name} line {line_number} has unsupported kind {kind!r}",
            )
        kind_counts[str(kind)] += 1
        observed_at = _utc_timestamp(
            record.get("observed_at"),
            label=f"{label} observed_at",
        )
        if not window_start <= observed_at < window_end:
            _raise(
                "dataset_record_outside_window",
                f"split {name} line {line_number} falls outside its declared window",
            )
        group = record.get("group")
        if not isinstance(group, dict) or set(group) != set(manifest.grouping_fields):
            _raise(
                "dataset_split_invalid",
                f"split {name} line {line_number} group fields are not canonical",
            )
        group_values = {
            field: _group_value(group[field], label=f"group.{field}")
            for field in manifest.grouping_fields
        }
        apex_identities.add(group_values["apex"])
        template_identities.add(group_values["template"])
        records.append(record)
    return DatasetSplit(
        evidence=SplitEvidence(
            metadata=metadata,
            record_kind_counts=tuple(
                (kind, count) for kind, count in kind_counts.items() if count
            ),
            identity_counts=(
                ("apex", len(apex_identities)),
                ("template", len(template_identities)),
            ),
        ),
        records=tuple(records),
        record_ids=frozenset(record_ids),
        apex_identities=frozenset(apex_identities),
        template_identities=frozenset(template_identities),
    )


def _require_disjoint_records(splits: list[DatasetSplit]) -> None:
    for index, left in enumerate(splits):
        for right in splits[index + 1 :]:
            overlap = left.record_ids & right.record_ids
            if overlap:
                sample = min(overlap)
                _raise(
                    "dataset_record_overlap",
                    f"record_id {sample!r} appears in "
                    f"{left.evidence.metadata.name} and {right.evidence.metadata.name}",
                )


def _require_disjoint_identities(splits: list[DatasetSplit]) -> None:
    for index, left in enumerate(splits):
        for right in splits[index + 1 :]:
            for field, left_values, right_values in (
                ("apex", left.apex_identities, right.apex_identities),
                ("template", left.template_identities, right.template_identities),
            ):
                overlap = left_values & right_values
                if overlap:
                    sample = min(
                        overlap,
                        key=lambda value: (type(value).__name__, str(value)),
                    )
                    _raise(
                        "dataset_leakage_identity_overlap",
                        f"{field} identity {sample!r} appears in "
                        f"{left.evidence.metadata.name} and "
                        f"{right.evidence.metadata.name}",
                    )


def _reject_derived_fields(value: object, *, label: str) -> None:
    """Reject producer outputs anywhere inside a purported raw observation."""

    pending = [(label, value)]
    while pending:
        location, current = pending.pop()
        if isinstance(current, dict):
            for field, nested in current.items():
                folded = field.casefold()
                if folded in _DERIVED_OUTPUT_FIELDS or any(
                    marker in folded for marker in _DERIVED_FIELD_MARKERS
                ):
                    _raise(
                        "dataset_derived_field_forbidden",
                        f"{location} contains derived field {field!r}",
                    )
                pending.append((f"{location}.{field}", nested))
        elif isinstance(current, list):
            pending.extend(
                (f"{location}[{index}]", nested) for index, nested in enumerate(current)
            )


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON constant {value}")


def _read_json_object(
    path: Path,
    *,
    missing_code: str,
    invalid_code: str,
) -> tuple[bytes, dict[str, Any]]:
    raw = _read_bounded_regular(
        path,
        maximum=MAX_DATASET_AUTHORITY_DOCUMENT_BYTES,
        label="required file",
        missing_code=missing_code,
        unreadable_code=invalid_code,
    )
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        _raise(invalid_code, f"invalid JSON in {path}: {exc}")
    if not isinstance(payload, dict):
        _raise(invalid_code, f"JSON root must be an object: {path}")
    return raw, payload


def _read_bounded_regular(
    path: Path,
    *,
    maximum: int,
    label: str,
    missing_code: str,
    unreadable_code: str,
) -> bytes:
    """Read one stable bounded snapshot without following the final symlink."""

    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        code = missing_code if exc.errno in _MISSING_OPEN_ERRNOS else unreadable_code
        _raise(code, f"cannot open {label} {path}: {exc}")

    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            _raise(missing_code, f"{label} is not a regular file: {path}")
        if before.st_size > maximum:
            _raise(unreadable_code, f"{label} exceeds its byte bound: {path}")

        chunks: list[bytes] = []
        remaining = before.st_size + 1
        while remaining:
            chunk = os.read(
                descriptor,
                min(_READ_CHUNK_BYTES, remaining),
            )
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(descriptor)
        if len(raw) > maximum:
            _raise(unreadable_code, f"{label} exceeds its byte bound: {path}")
        if len(raw) != before.st_size or _file_identity(before) != _file_identity(
            after
        ):
            _raise(unreadable_code, f"{label} changed while being read: {path}")
        return raw
    except OSError as exc:
        _raise(unreadable_code, f"cannot read {label} {path}: {exc}")
    finally:
        os.close(descriptor)


def _file_identity(metadata: os.stat_result) -> tuple[int, ...]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _require_exact_fields(
    payload: Mapping[str, object],
    expected: frozenset[str],
    *,
    label: str,
) -> None:
    actual = set(payload)
    if actual != expected:
        missing = sorted(expected - actual)
        unknown = sorted(actual - expected)
        details = []
        if missing:
            details.append("missing=" + ",".join(missing))
        if unknown:
            details.append("unknown=" + ",".join(unknown))
        _raise(
            "benchmark_input_fields_invalid",
            f"{label} fields are invalid ({'; '.join(details)})",
        )


def _safe_relative_path(value: object, *, label: str) -> str:
    text = _required_text(value, label=label)
    if "\\" in text:
        _raise("dataset_manifest_invalid", f"{label} must use POSIX separators")
    path = PurePosixPath(text)
    if (
        path.is_absolute()
        or not path.parts
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        _raise("dataset_manifest_invalid", f"{label} must be a safe relative path")
    return path.as_posix()


def _string_tuple(value: object, *, label: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        _raise("dataset_manifest_invalid", f"{label} must be an array")
    return tuple(_required_text(item, label=label) for item in value)


def _required_text(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        _raise(
            "benchmark_input_value_invalid", f"{label} must be non-empty canonical text"
        )
    if len(value.encode("utf-8")) > 512:
        _raise("benchmark_input_value_invalid", f"{label} is too long")
    return value


def _sha256_text(value: object, *, label: str) -> str:
    text = _required_text(value, label=label)
    if _SHA256_RE.fullmatch(text) is None:
        _raise("benchmark_input_value_invalid", f"{label} must be lowercase sha256")
    return text


def _utc_timestamp(value: object, *, label: str) -> datetime:
    text = _required_text(value, label=label)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        _raise(
            "benchmark_input_value_invalid", f"{label} must be an ISO-8601 timestamp"
        )
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        _raise("benchmark_input_value_invalid", f"{label} must use UTC")
    return parsed.astimezone(timezone.utc)


def _group_value(value: object, *, label: str) -> object:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        _raise("dataset_split_invalid", f"{label} must be canonical text or integer")
    if isinstance(value, str):
        return _required_text(value, label=label)
    return value


def _positive_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        _raise("benchmark_input_value_invalid", f"{label} must be a positive integer")
    return value


def _nonnegative_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        _raise(
            "benchmark_input_value_invalid", f"{label} must be a non-negative integer"
        )
    return value


def _finite_number(value: object, *, label: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _raise("benchmark_input_value_invalid", f"{label} must be numeric")
    if not math.isfinite(float(value)):
        _raise("benchmark_input_value_invalid", f"{label} must be finite")
    return value


def _threshold_number(value: object, *, label: str) -> int | float:
    return _finite_number(value, label=label)


def _gate_mapping(
    value: object,
    *,
    label: str,
    parser: Any,
) -> tuple[tuple[str, Any], ...]:
    if not isinstance(value, dict) or set(value) != set(F0_GATE_NAMES):
        _raise(
            "gate_thresholds_invalid",
            f"{label} keys must match the frozen F0 gate contract",
        )
    return tuple(
        (name, parser(value[name], label=f"{label}.{name}")) for name in F0_GATE_NAMES
    )


def _bounded_threshold(
    thresholds: Mapping[str, int | float],
    name: str,
    minimum: float,
    maximum: float,
) -> None:
    value = float(thresholds[name])
    if not minimum <= value <= maximum:
        _raise(
            "gate_thresholds_invalid",
            f"{name} must be in [{minimum}, {maximum}]",
        )


def _canonical_json(payload: object) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _raise(code: str, message: str) -> None:
    raise LearningFrontierInputError(code, message)


__all__ = [
    "DATASET_MANIFEST_PROFILE",
    "F0_GATE_NAMES",
    "FREEZE_RECEIPT_PROFILE",
    "GATE_THRESHOLDS_PROFILE",
    "RECORD_KINDS",
    "REQUIRED_GROUPING_FIELDS",
    "REQUIRED_SPLITS",
    "STRATIFICATION_GROUPING_FIELDS",
    "DatasetManifest",
    "DatasetSplit",
    "LearningFrontierInputError",
    "load_dataset_manifest",
    "load_dataset_split",
    "load_freeze_receipt",
    "load_gate_thresholds",
    "verify_freeze_receipt",
]
