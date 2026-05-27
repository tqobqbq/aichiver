from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
import math
import re
import secrets
from typing import Protocol

from sqlalchemy.orm import Session

from webarchiver.db.models import (
    ArtifactStorageBillingReconciliation,
    ArtifactStorageCostAllocation,
    ArtifactStorageCostAllocationRule,
    ArtifactStorageDeletionApproval,
    ArtifactStorageFixityResult,
    ArtifactStorageFixityWorkItem,
    ArtifactStorageInventoryManifestRun,
    ArtifactStorageInvoiceLineSummary,
    ArtifactStoragePriceVersion,
    GeneratedSiteCrawlerPayload,
    GetArtifact,
    PendingNetworkResponse,
    PostArtifact,
)
from webarchiver.storage.factory import build_artifact_storage


_CONTENT_ADDRESSED_KEY_RE = re.compile(
    r"(?P<namespace>get-artifacts|post-artifacts)/(?P<shard>[0-9a-f]{2})/"
    r"(?P<digest>[0-9a-f]{64})\.(?P<suffix>html|bin)$"
)
_OCFL_INVENTORY_DIGEST_SIDECAR_BYTES = 128
_OCFL_PER_PAYLOAD_OBJECT_METADATA_FILE_COUNT = 4


def _is_sqlalchemy_session(db: object) -> bool:
    return isinstance(db, Session)


class ArtifactStorage(Protocol):
    def put_bytes(self, key: str, data: bytes, content_type: str | None = None):
        ...

    def list_keys(self, prefix: str | None = None) -> list[str]:
        ...

    def list_keys_page(self, *, prefix: str | None = None, limit: int = 100, cursor: str | None = None) -> dict[str, object]:
        ...

    def get_bytes(self, key: str) -> bytes:
        ...

    def delete_key(self, key: str) -> None:
        ...

    def backend_capability_profile(self) -> dict[str, object]:
        ...

    def object_lock_metadata(self, key: str) -> dict[str, object]:
        ...


@dataclass(slots=True)
class ArtifactStorageAudit:
    mode: str
    storage_backend: str
    prefix: str | None
    referenced_count: int
    stored_count: int
    orphan_count: int
    orphan_key_limit: int | None
    orphan_key_count: int
    orphan_key_truncated: bool
    orphan_keys: list[str]
    truncated: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "storage_backend": self.storage_backend,
            "prefix": self.prefix,
            "referenced_count": self.referenced_count,
            "stored_count": self.stored_count,
            "orphan_count": self.orphan_count,
            "orphan_key_limit": self.orphan_key_limit,
            "orphan_key_count": self.orphan_key_count,
            "orphan_key_truncated": self.orphan_key_truncated,
            "orphan_keys": self.orphan_keys,
            "truncated": self.truncated,
        }


def audit_artifact_storage(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
    limit: int = 100,
) -> dict[str, object]:
    storage = storage or _build_storage()
    referenced_keys = _referenced_artifact_storage_keys(db)
    stored_keys = _stored_artifact_keys(storage, prefix=prefix)
    orphan_keys = [key for key in stored_keys if key not in referenced_keys]
    return _build_audit_report(
        storage=storage,
        prefix=prefix,
        referenced_keys=referenced_keys,
        stored_keys=stored_keys,
        orphan_keys=orphan_keys,
        limit=limit,
        mode="audit",
    ).as_dict()


def artifact_storage_backend_capability_profile(*, storage: ArtifactStorage | None = None) -> dict[str, object]:
    storage = storage or _build_storage()
    if not hasattr(storage, "backend_capability_profile"):
        return {
            "profile": "artifact-storage-backend-capability-profile-v1",
            "backend": type(storage).__name__,
            "source": "storage_lifecycle.fallback_capability_profile",
            "s3_compatible": False,
            "content_addressed_put": {
                "conditional_create": "unknown",
                "idempotent_existing_key": "unknown",
                "payload_digest_returned": "unknown",
            },
            "listing": {
                "live_listing_supported": hasattr(storage, "list_keys"),
                "paged_listing_supported": hasattr(storage, "list_keys_page"),
                "live_listing_scale": "unknown",
                "recommended_billion_object_audit": "explicit_backend_profile_required",
            },
            "retention": {
                "versioning_supported": "unknown",
                "object_lock_supported": "unknown",
                "lifecycle_policy_supported": "unknown",
            },
            "inventory": {
                "scheduled_inventory_supported": "unknown",
                "inventory_manifest_formats": [],
            },
            "limitations": [
                "fallback_profile_only",
                "capabilities_not_live_probed",
                "backend_should_implement_capability_profile",
            ],
        }
    profile = dict(storage.backend_capability_profile())
    profile.setdefault("profile", "artifact-storage-backend-capability-profile-v1")
    profile["source"] = "storage.backend_capability_profile"
    return profile


def artifact_storage_object_lock_readiness_profile(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    limit: int = 100,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 0:
        raise ValueError("limit must be non-negative")
    storage = storage or _build_storage()
    capability_profile = artifact_storage_backend_capability_profile(storage=storage)
    retention_capabilities = capability_profile.get("retention")
    if not isinstance(retention_capabilities, dict):
        retention_capabilities = {}
    reference_profile = artifact_storage_reference_profile(db, limit=limit)
    object_lock_status = _object_lock_support_status(retention_capabilities.get("object_lock_supported"))
    if object_lock_status == "supported":
        readiness_status = "backend_object_lock_available"
    elif object_lock_status == "unsupported":
        readiness_status = "application_gates_only"
    else:
        readiness_status = "backend_capability_unknown"
    return {
        "profile": "s3-object-lock-inspired-artifact-retention-readiness-profile-v1",
        "source": "artifact_storage_backend_capability_and_active_references",
        "storage_backend": capability_profile.get("backend", type(storage).__name__),
        "backend_retention_capabilities": dict(retention_capabilities),
        "application_retention_controls": {
            "content_addressed_keys": True,
            "immutable_write_policy_audit_profile": "content-addressed-artifact-immutable-write-policy-audit-v1",
            "deletion_plan_profile": "content-addressed-artifact-deletion-plan-v1",
            "deletion_plan_page_profile": "content-addressed-artifact-deletion-plan-page-v1",
            "deletion_approval_profile": "content-addressed-artifact-deletion-approval-v1",
            "deletion_approval_status_profile": "content-addressed-artifact-deletion-approval-status-v1",
            "minimum_age_gate_field": "minimum_age_seconds",
            "blocked_retention_key_field": "blocked_retention_keys",
        },
        "reference_coverage": _reference_profile_counts(reference_profile),
        "object_lock_contract": {
            "reference_model": "s3_object_lock_retention_legal_hold",
            "retention_modes": ["governance", "compliance"],
            "legal_hold": "supported_when_backend_reports_object_lock",
            "backend_object_lock_source": (
                "artifact_storage_backend_capability_profile.retention.object_lock_supported"
            ),
            "application_delete_gate_source": "artifact_storage_deletion_plan_and_approval_status",
            "delete_gate_policy": (
                "object_lock_or_minimum_age_plus_latest_approval_required_before_delete_execution"
            ),
            "payload_bytes_read": False,
            "raw_urls_returned": False,
            "artifact_paths_returned": False,
        },
        "readiness": {
            "backend_object_lock_supported": object_lock_status == "supported",
            "backend_object_lock_status": object_lock_status,
            "application_delete_gate_available": True,
            "minimum_age_gate_available": True,
            "approval_gate_available": True,
            "inventory_audit_available": True,
            "readiness_status": readiness_status,
        },
        "limitations": [
            "read_only_profile",
            "metadata_only",
            "payload_bytes_not_read",
            "not_object_lock_configuration",
            "not_object_lock_verification",
            "not_legal_hold_writer",
            "not_retention_policy_enforcement",
            "not_delete_execution",
            "not_storage_inventory_reader",
            "not_payload_fixity_verification",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def artifact_storage_object_lock_verification_profile(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
    limit: int = 100,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 0:
        raise ValueError("limit must be non-negative")
    storage = storage or _build_storage()
    capability_profile = artifact_storage_backend_capability_profile(storage=storage)
    active_entries = _active_storage_reference_entries(db, prefix=prefix)
    reference_counts_by_key: dict[str, int] = {}
    size_by_key: dict[str, object] = {}
    for entry in active_entries:
        storage_key = entry.get("storage_key")
        if not isinstance(storage_key, str) or not storage_key.strip():
            continue
        normalized_key = storage_key.strip()
        reference_counts_by_key[normalized_key] = reference_counts_by_key.get(normalized_key, 0) + 1
        if normalized_key not in size_by_key:
            size_by_key[normalized_key] = entry.get("size_bytes")
    selected_keys = sorted(reference_counts_by_key)[:limit]
    object_lock_reader = getattr(storage, "object_lock_metadata", None)
    verification_status_counts: dict[str, int] = {}
    retention_mode_counts: dict[str, int] = {}
    legal_hold_status_counts: dict[str, int] = {}
    sample_rows: list[dict[str, object]] = []
    covered_key_count = 0
    missing_key_count = 0
    for storage_key in selected_keys:
        if callable(object_lock_reader):
            metadata = _safe_object_lock_metadata(object_lock_reader, storage_key)
        else:
            metadata = {
                "profile": "artifact-storage-object-lock-object-metadata-v1",
                "object_lock_supported": False,
                "verification_status": "unsupported_backend",
                "object_lock_status": "unknown_or_unsupported",
                "error_kind": "object_lock_metadata_method_missing",
            }
        verification_status = _compact_metadata_text(metadata.get("verification_status"), default="unknown")
        object_lock_status = _compact_metadata_text(metadata.get("object_lock_status"), default="unknown")
        retention_mode = _compact_metadata_text(metadata.get("retention_mode"), default="none")
        legal_hold_status = _compact_metadata_text(metadata.get("legal_hold_status"), default="none")
        _increment_count(verification_status_counts, verification_status)
        _increment_count(retention_mode_counts, retention_mode)
        _increment_count(legal_hold_status_counts, legal_hold_status)
        if object_lock_status == "covered":
            covered_key_count += 1
        else:
            missing_key_count += 1
        sample_rows.append(
            {
                "storage_key_hash_prefix": hashlib.sha256(storage_key.encode("utf-8")).hexdigest()[:16],
                "reference_count": reference_counts_by_key[storage_key],
                "content_length_bucket": _byte_size_bucket(size_by_key.get(storage_key)),
                "verification_status": verification_status,
                "object_lock_status": object_lock_status,
                "retention_mode": retention_mode,
                "legal_hold_status": legal_hold_status,
                "error_kind": _compact_metadata_text(metadata.get("error_kind"), default=None),
            }
        )
    return {
        "profile": "s3-object-lock-inspired-artifact-retention-verification-profile-v1",
        "source": "artifact_storage_object_lock_metadata_and_active_references",
        "storage_backend": capability_profile.get("backend", type(storage).__name__),
        "prefix": prefix,
        "active_reference_count": len(active_entries),
        "distinct_storage_key_count": len(reference_counts_by_key),
        "checked_storage_key_limit": limit,
        "checked_storage_key_count": len(selected_keys),
        "checked_storage_key_truncated": len(reference_counts_by_key) > len(selected_keys),
        "object_lock_covered_key_count": covered_key_count,
        "object_lock_missing_key_count": missing_key_count,
        "verification_status_counts": dict(sorted(verification_status_counts.items())),
        "retention_mode_counts": dict(sorted(retention_mode_counts.items())),
        "legal_hold_status_counts": dict(sorted(legal_hold_status_counts.items())),
        "sample_rows": sample_rows,
        "execution_policy": {
            "metadata_only": True,
            "object_lock_verified": True,
            "payload_bytes_read": False,
            "object_lock_configuration": False,
            "legal_hold_write": False,
            "retention_policy_enforcement": False,
            "delete_execution": False,
            "raw_urls_returned": False,
            "artifact_paths_returned": False,
        },
        "limitations": [
            "bounded_object_lock_verification",
            "current_version_only",
            "not_object_lock_configuration",
            "not_legal_hold_writer",
            "not_retention_policy_enforcement",
            "not_delete_execution",
            "not_payload_fixity_verification",
            "payload_bytes_not_read",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
            "not_exactly_once_worker_runtime",
        ],
    }


def artifact_storage_payload_fixity_sample_profile(
    db: Session,
    *,
    daily_sample_rate: float = 0.001,
    rolling_rescan_interval_days: int = 365,
    sample_day: str | None = None,
    sample_seed: str = "webarchiver-payload-fixity-sample-v1",
    digest_prefix_length: int = 16,
    limit: int = 100,
) -> dict[str, object]:
    if isinstance(daily_sample_rate, bool) or not 0 <= daily_sample_rate <= 1:
        raise ValueError("daily_sample_rate must be between 0 and 1")
    if isinstance(rolling_rescan_interval_days, bool) or rolling_rescan_interval_days < 1:
        raise ValueError("rolling_rescan_interval_days must be >= 1")
    if not isinstance(sample_seed, str) or not sample_seed.strip():
        raise ValueError("sample_seed must be non-empty")
    if isinstance(digest_prefix_length, bool) or digest_prefix_length < 8 or digest_prefix_length > 64:
        raise ValueError("digest_prefix_length must be between 8 and 64")
    if isinstance(limit, bool) or limit < 0:
        raise ValueError("limit must be non-negative")

    normalized_sample_day = _normalize_sample_day(sample_day)
    sample_day_ordinal = normalized_sample_day.toordinal()
    active_entries = _active_content_addressed_payload_entries(db)
    distinct_digest_count = len({str(entry["payload_digest"]) for entry in active_entries})
    sample_rows: list[dict[str, object]] = []
    for entry in active_entries:
        digest = str(entry["payload_digest"])
        sample_score = _deterministic_sample_score(sample_seed.strip(), digest)
        sample_reasons: list[str] = []
        if sample_score < daily_sample_rate:
            sample_reasons.append("daily_random_sample")
        if _rolling_rescan_bucket(digest, rolling_rescan_interval_days) == sample_day_ordinal % rolling_rescan_interval_days:
            sample_reasons.append("rolling_rescan_window")
        if not sample_reasons:
            continue
        sample_rows.append(
            {
                "artifact_kind": entry["artifact_kind"],
                "artifact_id": entry["artifact_id"],
                "payload_digest_prefix": digest[:digest_prefix_length],
                "content_length_bucket": _byte_size_bucket(entry.get("size_bytes")),
                "content_type_bucket": entry["content_type_bucket"],
                "storage_backend": "artifact_storage",
                "sample_score_bucket": _sample_score_bucket(sample_score),
                "sample_reasons": sample_reasons,
                "fixity_status": "selected_for_future_payload_read",
            }
        )
    sample_rows.sort(
        key=lambda row: (
            str(row["payload_digest_prefix"]),
            str(row["artifact_kind"]),
            str(row["content_length_bucket"]),
        )
    )
    bounded_sample_rows = sample_rows[:limit]
    return {
        "profile": "bagit-warcio-inspired-payload-fixity-sample-profile-v1",
        "source": "active_content_addressed_artifact_metadata",
        "sample_day": normalized_sample_day.isoformat(),
        "daily_sample_rate": daily_sample_rate,
        "rolling_rescan_interval_days": rolling_rescan_interval_days,
        "sample_seed_hash_prefix": hashlib.sha256(sample_seed.strip().encode("utf-8")).hexdigest()[:16],
        "digest_prefix_length": digest_prefix_length,
        "active_payload_reference_count": len(active_entries),
        "distinct_payload_digest_count": distinct_digest_count,
        "eligible_sample_count": len(sample_rows),
        "sample_row_limit": limit,
        "sample_row_count": len(bounded_sample_rows),
        "sample_row_truncated": len(sample_rows) > limit,
        "sample_rows": bounded_sample_rows,
        "manifest_policy": {
            "reference": "bagit_manifest_sha256_and_warc_payload_digest_fixity",
            "selection_model": "deterministic_daily_sample_plus_even_rolling_rescan",
            "payload_read_policy": "future_worker_reads_bounded_selected_payloads_only",
            "digest_algorithm": "sha256",
            "raw_urls_returned": False,
            "payload_bytes_returned": False,
            "artifact_paths_returned": False,
        },
        "limitations": [
            "metadata_only",
            "payload_bytes_not_read",
            "not_runtime_fixity_verifier",
            "not_storage_inventory_reader",
            "not_warc_writer",
            "not_wacz_builder",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
            "sample_rows_bounded",
        ],
    }


def enqueue_artifact_storage_payload_fixity_work_items(
    db: Session,
    sample_profile: dict[str, object],
    *,
    worker_id: str | None = None,
    enqueue_run_id: str | None = None,
    max_attempts: int = 3,
    next_attempt_at: datetime | None = None,
) -> dict[str, object]:
    if not isinstance(sample_profile, dict):
        raise ValueError("sample_profile must be a dict")
    if sample_profile.get("profile") != "bagit-warcio-inspired-payload-fixity-sample-profile-v1":
        raise ValueError("sample_profile must be bagit-warcio-inspired-payload-fixity-sample-profile-v1")
    if isinstance(max_attempts, bool) or max_attempts < 1:
        raise ValueError("max_attempts must be positive")
    rows = sample_profile.get("sample_rows")
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise ValueError("sample_profile.sample_rows must be a list")

    normalized_worker_id = _ledger_text(worker_id, max_length=255)
    normalized_enqueue_run_id = _ledger_text(enqueue_run_id, max_length=96) or _payload_fixity_work_queue_run_id(
        sample_profile,
        worker_id=normalized_worker_id,
    )
    sample_day = _ledger_text(sample_profile.get("sample_day"), max_length=10)
    due_at = _normalize_queue_due_at(next_attempt_at)
    prepared_rows: list[tuple[str, dict[str, object]]] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("sample_profile.sample_rows must contain dict rows")
        prepared_rows.append((_payload_fixity_work_queue_key(sample_profile, row), row))

    existing_queue_keys = _existing_fixity_work_queue_keys(db, [queue_key for queue_key, _ in prepared_rows])
    queued_queue_keys = set(existing_queue_keys)
    status_counts: dict[str, int] = {"pending": 0, "already_queued": 0}
    enqueued_work_item_count = 0
    skipped_existing_count = 0
    for index, (queue_key, row) in enumerate(prepared_rows):
        if queue_key in queued_queue_keys:
            skipped_existing_count += 1
            status_counts["already_queued"] += 1
            continue
        artifact_kind = _ledger_text(row.get("artifact_kind"), max_length=16, default="unknown")
        artifact_id = _ledger_int(row.get("artifact_id"))
        if artifact_id is None:
            raise ValueError("sample row artifact_id must be an integer")
        item = ArtifactStorageFixityWorkItem(
            queue_key=queue_key,
            enqueue_run_id=normalized_enqueue_run_id,
            enqueue_worker_id=normalized_worker_id,
            source_profile=str(sample_profile.get("profile")),
            sample_day=sample_day,
            artifact_kind=artifact_kind,
            artifact_id=artifact_id,
            expected_digest_prefix=_ledger_text(row.get("payload_digest_prefix"), max_length=64),
            expected_content_length_bucket=_ledger_text(row.get("content_length_bucket"), max_length=32),
            content_type_bucket=_ledger_text(row.get("content_type_bucket"), max_length=64),
            sample_score_bucket=_ledger_text(row.get("sample_score_bucket"), max_length=32),
            status="pending",
            attempt_count=0,
            max_attempts=max_attempts,
            next_attempt_at=due_at,
            claimed_by=None,
            claim_token_hash=None,
            lease_expires_at=None,
            last_result_status=None,
            last_error_kind=None,
            work_item_json=_compact_fixity_work_item_metadata(row, row_index=index),
        )
        db.add(item)
        queued_queue_keys.add(queue_key)
        enqueued_work_item_count += 1
        status_counts["pending"] += 1
    if enqueued_work_item_count:
        db.flush()
    return {
        "profile": "artifact-storage-payload-fixity-work-queue-enqueue-v1",
        "source_profile": sample_profile.get("profile"),
        "work_item_table": "artifact_storage_fixity_work_items",
        "enqueue_run_id": normalized_enqueue_run_id,
        "worker_id": normalized_worker_id,
        "sample_day": sample_day,
        "input_sample_row_count": len(rows),
        "enqueued_work_item_count": enqueued_work_item_count,
        "skipped_existing_work_item_count": skipped_existing_count,
        "work_item_status_counts": status_counts,
        "execution_policy": {
            "durable_work_queue_write": True,
            "payload_bytes_read": False,
            "payload_bytes_stored": False,
            "raw_urls_stored": False,
            "artifact_paths_stored": False,
            "repair_execution": False,
            "delete_execution": False,
        },
        "limitations": [
            "durable_work_queue_enqueue_only",
            "bounded_sample_rows_only",
            "not_payload_fixity_queue_consumer",
            "not_repair_executor",
            "not_delete_execution",
            "not_object_lock_verification",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_stored",
            "not_exactly_once_worker_runtime",
        ],
    }


def claim_next_artifact_storage_payload_fixity_work_item(
    db: Session,
    *,
    worker_id: str,
    visibility_timeout_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_fixity_worker_id(worker_id)
    timeout_seconds = _bounded_fixity_visibility_timeout_seconds(visibility_timeout_seconds)
    claim_now = now or datetime.now(timezone.utc)
    claim_expires_at = claim_now + timedelta(seconds=timeout_seconds)
    rows = (
        db.query(ArtifactStorageFixityWorkItem)
        .filter(
            ArtifactStorageFixityWorkItem.status == "pending",
            ArtifactStorageFixityWorkItem.next_attempt_at <= claim_now,
            ArtifactStorageFixityWorkItem.attempt_count < ArtifactStorageFixityWorkItem.max_attempts,
        )
        .order_by(ArtifactStorageFixityWorkItem.next_attempt_at.asc(), ArtifactStorageFixityWorkItem.id.asc())
        .with_for_update(skip_locked=True)
        .limit(1)
        .all()
    )
    row = rows[0] if rows else None
    if row is None:
        return _fixity_work_item_claim_next_response(
            row=None,
            claim_next_result="no_pending_work_item",
            worker_id=normalized_worker_id,
            visibility_timeout_seconds=timeout_seconds,
            claim_token=None,
            claim_token_hash_prefix=None,
            claimed_at=claim_now,
            lease_expires_at=claim_expires_at,
        )

    claim_token = secrets.token_urlsafe(32)
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    claim_token_hash_prefix = claim_token_hash[:16]
    attempt_count = (_ledger_int(getattr(row, "attempt_count", None), default=0) or 0) + 1
    row.status = "claimed"
    row.claimed_by = normalized_worker_id
    row.claim_token_hash = claim_token_hash
    row.lease_expires_at = claim_expires_at
    row.attempt_count = attempt_count
    row.work_item_json = _fixity_work_item_metadata_with_event(
        getattr(row, "work_item_json", None),
        event_name="last_claim",
        event_metadata={
            "profile": "artifact-storage-payload-fixity-work-item-claim-metadata-v1",
            "worker_id": normalized_worker_id,
            "claimed_at": claim_now.isoformat(),
            "lease_expires_at": claim_expires_at.isoformat(),
            "visibility_timeout_seconds": timeout_seconds,
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "attempt_count": attempt_count,
            "execution_policy": {"payload_bytes_read": False},
        },
    )
    db.flush()
    return _fixity_work_item_claim_next_response(
        row=row,
        claim_next_result="claimed",
        worker_id=normalized_worker_id,
        visibility_timeout_seconds=timeout_seconds,
        claim_token=claim_token,
        claim_token_hash_prefix=claim_token_hash_prefix,
        claimed_at=claim_now,
        lease_expires_at=claim_expires_at,
    )


def complete_artifact_storage_payload_fixity_work_item(
    db: Session,
    *,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    completion_status: str,
    result_status: str | None = None,
    error_kind: str | None = None,
    retry_delay_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_fixity_worker_id(worker_id)
    normalized_claim_token = _required_fixity_claim_token(claim_token)
    normalized_completion_status = _required_fixity_completion_status(completion_status)
    retry_delay = _bounded_fixity_retry_delay_seconds(retry_delay_seconds)
    completed_at = now or datetime.now(timezone.utc)
    row = (
        db.query(ArtifactStorageFixityWorkItem)
        .filter(ArtifactStorageFixityWorkItem.id == int(work_item_id))
        .with_for_update()
        .one_or_none()
    )
    if row is None:
        return _fixity_work_item_completion_response(
            row=None,
            completion_result="not_found",
            worker_id=normalized_worker_id,
            completion_status=None,
            completed_at=completed_at,
            claim_token_hash_prefix=None,
        )

    claim_token_hash_prefix = _claim_token_hash_prefix(getattr(row, "claim_token_hash", None))
    completion_guard_result = _fixity_work_item_completion_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        now=completed_at,
    )
    if completion_guard_result is not None:
        return _fixity_work_item_completion_response(
            row=row,
            completion_result=completion_guard_result,
            worker_id=normalized_worker_id,
            completion_status=None,
            completed_at=completed_at,
            claim_token_hash_prefix=claim_token_hash_prefix,
        )

    compact_result_status = _ledger_text(result_status, max_length=32) or normalized_completion_status
    compact_error_kind = _ledger_text(error_kind, max_length=120)
    next_attempt_at = completed_at
    if normalized_completion_status == "completed":
        next_status = "completed"
    elif normalized_completion_status == "failed":
        next_status = "failed"
    else:
        max_attempts = _ledger_int(getattr(row, "max_attempts", None), default=3) or 3
        attempt_count = _ledger_int(getattr(row, "attempt_count", None), default=0) or 0
        if attempt_count >= max_attempts:
            next_status = "failed"
            compact_result_status = "retry_exhausted"
        else:
            next_status = "pending"
            next_attempt_at = completed_at + timedelta(seconds=retry_delay)

    row.status = next_status
    row.claimed_by = None
    row.claim_token_hash = None
    row.lease_expires_at = None
    row.next_attempt_at = next_attempt_at
    row.last_result_status = compact_result_status
    row.last_error_kind = compact_error_kind
    row.work_item_json = _fixity_work_item_metadata_with_event(
        getattr(row, "work_item_json", None),
        event_name="last_completion",
        event_metadata={
            "profile": "artifact-storage-payload-fixity-work-item-completion-metadata-v1",
            "worker_id": normalized_worker_id,
            "completion_status": normalized_completion_status,
            "next_status": next_status,
            "completed_at": completed_at.isoformat(),
            "next_attempt_at": next_attempt_at.isoformat(),
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "result_status": compact_result_status,
            "error_kind": compact_error_kind,
            "attempt_count": _ledger_int(getattr(row, "attempt_count", None), default=0) or 0,
            "execution_policy": {"payload_bytes_read": False},
        },
    )
    db.flush()
    return _fixity_work_item_completion_response(
        row=row,
        completion_result=next_status,
        worker_id=normalized_worker_id,
        completion_status=normalized_completion_status,
        completed_at=completed_at,
        claim_token_hash_prefix=claim_token_hash_prefix,
    )


def renew_artifact_storage_payload_fixity_work_item_claim(
    db: Session,
    *,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    visibility_timeout_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_fixity_worker_id(worker_id)
    normalized_claim_token = _required_fixity_claim_token(claim_token)
    timeout_seconds = _bounded_fixity_visibility_timeout_seconds(visibility_timeout_seconds)
    renewed_at = now or datetime.now(timezone.utc)
    next_lease_expires_at = renewed_at + timedelta(seconds=timeout_seconds)
    row = (
        db.query(ArtifactStorageFixityWorkItem)
        .filter(ArtifactStorageFixityWorkItem.id == int(work_item_id))
        .with_for_update()
        .one_or_none()
    )
    if row is None:
        return _fixity_work_item_renewal_response(
            row=None,
            renewal_result="not_found",
            worker_id=normalized_worker_id,
            visibility_timeout_seconds=timeout_seconds,
            renewed_at=renewed_at,
            lease_expires_at=None,
            claim_token_hash_prefix=None,
        )

    claim_token_hash_prefix = _claim_token_hash_prefix(getattr(row, "claim_token_hash", None))
    guard_result = _fixity_work_item_completion_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        now=renewed_at,
    )
    if guard_result is not None:
        return _fixity_work_item_renewal_response(
            row=row,
            renewal_result=guard_result,
            worker_id=normalized_worker_id,
            visibility_timeout_seconds=timeout_seconds,
            renewed_at=renewed_at,
            lease_expires_at=getattr(row, "lease_expires_at", None),
            claim_token_hash_prefix=claim_token_hash_prefix,
        )

    previous_lease_expires_at = getattr(row, "lease_expires_at", None)
    row.lease_expires_at = next_lease_expires_at
    row.work_item_json = _fixity_work_item_metadata_with_event(
        getattr(row, "work_item_json", None),
        event_name="last_renewal",
        event_metadata={
            "profile": "artifact-storage-payload-fixity-work-item-renewal-metadata-v1",
            "worker_id": normalized_worker_id,
            "renewed_at": renewed_at.isoformat(),
            "previous_lease_expires_at": (
                previous_lease_expires_at.isoformat()
                if isinstance(previous_lease_expires_at, datetime)
                else None
            ),
            "lease_expires_at": next_lease_expires_at.isoformat(),
            "visibility_timeout_seconds": timeout_seconds,
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "execution_policy": {"payload_bytes_read": False},
        },
    )
    db.flush()
    return _fixity_work_item_renewal_response(
        row=row,
        renewal_result="renewed",
        worker_id=normalized_worker_id,
        visibility_timeout_seconds=timeout_seconds,
        renewed_at=renewed_at,
        lease_expires_at=next_lease_expires_at,
        claim_token_hash_prefix=claim_token_hash_prefix,
    )


def heartbeat_artifact_storage_payload_fixity_work_item(
    db: Session,
    *,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    worker_stage: str = "working",
    progress_summary: dict[str, object] | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_fixity_worker_id(worker_id)
    normalized_claim_token = _required_fixity_claim_token(claim_token)
    normalized_worker_stage = _required_fixity_worker_stage(worker_stage)
    compact_progress = _compact_fixity_progress_summary(progress_summary)
    heartbeat_at = now or datetime.now(timezone.utc)
    row = (
        db.query(ArtifactStorageFixityWorkItem)
        .filter(ArtifactStorageFixityWorkItem.id == int(work_item_id))
        .with_for_update()
        .one_or_none()
    )
    if row is None:
        return _fixity_work_item_heartbeat_response(
            row=None,
            heartbeat_result="not_found",
            worker_id=normalized_worker_id,
            worker_stage=normalized_worker_stage,
            heartbeat_at=heartbeat_at,
            progress_summary=compact_progress,
            claim_token_hash_prefix=None,
        )

    claim_token_hash_prefix = _claim_token_hash_prefix(getattr(row, "claim_token_hash", None))
    guard_result = _fixity_work_item_completion_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        now=heartbeat_at,
    )
    if guard_result is not None:
        return _fixity_work_item_heartbeat_response(
            row=row,
            heartbeat_result=guard_result,
            worker_id=normalized_worker_id,
            worker_stage=normalized_worker_stage,
            heartbeat_at=heartbeat_at,
            progress_summary=compact_progress,
            claim_token_hash_prefix=claim_token_hash_prefix,
        )

    row.work_item_json = _fixity_work_item_metadata_with_event(
        getattr(row, "work_item_json", None),
        event_name="last_heartbeat",
        event_metadata={
            "profile": "artifact-storage-payload-fixity-work-item-heartbeat-metadata-v1",
            "worker_id": normalized_worker_id,
            "worker_stage": normalized_worker_stage,
            "heartbeat_at": heartbeat_at.isoformat(),
            "lease_expires_at": (
                row.lease_expires_at.isoformat() if isinstance(getattr(row, "lease_expires_at", None), datetime) else None
            ),
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "progress_summary": compact_progress,
            "execution_policy": {
                "heartbeat_only": True,
                "payload_bytes_read": False,
                "lease_renewal": False,
            },
        },
    )
    db.flush()
    return _fixity_work_item_heartbeat_response(
        row=row,
        heartbeat_result="recorded",
        worker_id=normalized_worker_id,
        worker_stage=normalized_worker_stage,
        heartbeat_at=heartbeat_at,
        progress_summary=compact_progress,
        claim_token_hash_prefix=claim_token_hash_prefix,
    )


def artifact_storage_payload_fixity_work_item_liveness_profile(
    db: Session,
    *,
    heartbeat_stale_after_seconds: int = 120,
    limit: int = 100,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(heartbeat_stale_after_seconds, bool) or heartbeat_stale_after_seconds < 1:
        raise ValueError("heartbeat_stale_after_seconds must be positive")
    if isinstance(limit, bool) or limit < 1 or limit > 10_000:
        raise ValueError("limit must be between 1 and 10000")
    observed_at = now or datetime.now(timezone.utc)
    rows = (
        db.query(ArtifactStorageFixityWorkItem)
        .filter(ArtifactStorageFixityWorkItem.status == "claimed")
        .order_by(ArtifactStorageFixityWorkItem.lease_expires_at.asc(), ArtifactStorageFixityWorkItem.id.asc())
        .limit(limit)
        .all()
    )
    worker_counts: dict[str, int] = {}
    heartbeat_stage_counts: dict[str, int] = {}
    liveness_status_counts: dict[str, int] = {
        "active_heartbeat": 0,
        "stale_heartbeat": 0,
        "missing_heartbeat": 0,
        "expired_lease": 0,
    }
    claimed_work_item_rows: list[dict[str, object]] = []
    latest_heartbeat_at: datetime | None = None
    for row in rows:
        worker_id = _ledger_text(getattr(row, "claimed_by", None), max_length=255, default="unknown") or "unknown"
        worker_counts[worker_id] = worker_counts.get(worker_id, 0) + 1
        heartbeat = _fixity_work_item_last_heartbeat_metadata(row)
        heartbeat_at = heartbeat.get("heartbeat_at") if isinstance(heartbeat, dict) else None
        worker_stage = _ledger_text(heartbeat.get("worker_stage") if isinstance(heartbeat, dict) else None, max_length=32)
        if worker_stage is not None:
            heartbeat_stage_counts[worker_stage] = heartbeat_stage_counts.get(worker_stage, 0) + 1
        lease_expired = _fixity_work_item_claim_expired(getattr(row, "lease_expires_at", None), observed_at)
        heartbeat_age_seconds = (
            max(0, int((observed_at - heartbeat_at).total_seconds())) if isinstance(heartbeat_at, datetime) else None
        )
        if lease_expired:
            liveness_status = "expired_lease"
        elif heartbeat_age_seconds is None:
            liveness_status = "missing_heartbeat"
        elif heartbeat_age_seconds > heartbeat_stale_after_seconds:
            liveness_status = "stale_heartbeat"
        else:
            liveness_status = "active_heartbeat"
        liveness_status_counts[liveness_status] = liveness_status_counts.get(liveness_status, 0) + 1
        if isinstance(heartbeat_at, datetime) and (latest_heartbeat_at is None or heartbeat_at > latest_heartbeat_at):
            latest_heartbeat_at = heartbeat_at
        claimed_work_item_rows.append(
            {
                "work_item_id": _ledger_int(getattr(row, "id", None)),
                "worker_id": worker_id,
                "liveness_status": liveness_status,
                "worker_stage": worker_stage,
                "heartbeat_age_seconds_bucket": _seconds_age_bucket(heartbeat_age_seconds),
                "lease_expires_at": (
                    row.lease_expires_at.isoformat()
                    if isinstance(getattr(row, "lease_expires_at", None), datetime)
                    else None
                ),
                "heartbeat_at": heartbeat_at.isoformat() if isinstance(heartbeat_at, datetime) else None,
                "claim_token_hash_prefix": _claim_token_hash_prefix(getattr(row, "claim_token_hash", None)),
            }
        )
    return {
        "profile": "artifact-storage-payload-fixity-work-item-liveness-profile-v1",
        "source": "artifact_storage_fixity_work_items",
        "observed_at": observed_at.isoformat(),
        "heartbeat_stale_after_seconds": heartbeat_stale_after_seconds,
        "claimed_work_item_scan_limit": limit,
        "claimed_work_item_scan_count": len(rows),
        "claimed_work_item_truncated": len(rows) >= limit,
        "liveness_status_counts": liveness_status_counts,
        "worker_claim_counts": worker_counts,
        "heartbeat_stage_counts": heartbeat_stage_counts,
        "latest_heartbeat_at": latest_heartbeat_at.isoformat() if latest_heartbeat_at is not None else None,
        "claimed_work_items": claimed_work_item_rows,
        "execution_policy": {
            "metadata_only": True,
            "payload_bytes_read": False,
            "lease_renewal": False,
            "reclaim_execution": False,
            "repair_execution": False,
            "delete_execution": False,
        },
        "limitations": [
            "metadata_only_liveness_profile",
            "bounded_claimed_work_item_scan",
            "heartbeat_metadata_only",
            "not_background_heartbeat_loop",
            "not_worker_process_probe",
            "not_claim_renewal",
            "not_reclaim_execution",
            "not_payload_byte_verifier_runtime",
            "not_repair_executor",
            "not_delete_execution",
            "not_exactly_once_worker_runtime",
        ],
    }


def reclaim_expired_artifact_storage_payload_fixity_work_items(
    db: Session,
    *,
    worker_id: str,
    limit: int = 100,
    retry_delay_seconds: int = 0,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_fixity_worker_id(worker_id)
    if isinstance(limit, bool) or limit < 1 or limit > 10_000:
        raise ValueError("limit must be between 1 and 10000")
    retry_delay = _bounded_fixity_retry_delay_seconds(retry_delay_seconds)
    reclaim_now = now or datetime.now(timezone.utc)
    rows = (
        db.query(ArtifactStorageFixityWorkItem)
        .filter(
            ArtifactStorageFixityWorkItem.status == "claimed",
            ArtifactStorageFixityWorkItem.lease_expires_at <= reclaim_now,
        )
        .order_by(ArtifactStorageFixityWorkItem.lease_expires_at.asc(), ArtifactStorageFixityWorkItem.id.asc())
        .with_for_update(skip_locked=True)
        .limit(limit)
        .all()
    )
    reclaimed_rows: list[dict[str, object]] = []
    dead_lettered_rows: list[dict[str, object]] = []
    skipped_active_lease_count = 0
    for row in rows:
        if _ledger_text(getattr(row, "status", None), max_length=32) != "claimed":
            continue
        if not _fixity_work_item_claim_expired(getattr(row, "lease_expires_at", None), reclaim_now):
            skipped_active_lease_count += 1
            continue
        previous_claimed_by = _ledger_text(getattr(row, "claimed_by", None), max_length=255)
        previous_claim_token_hash_prefix = _claim_token_hash_prefix(getattr(row, "claim_token_hash", None))
        attempt_count = _ledger_int(getattr(row, "attempt_count", None), default=0) or 0
        max_attempts = _ledger_int(getattr(row, "max_attempts", None), default=3) or 3
        if attempt_count >= max_attempts:
            next_status = "failed"
            result_status = "claim_expired_retry_exhausted"
            next_attempt_at = reclaim_now
        else:
            next_status = "pending"
            result_status = "claim_expired_reclaimed"
            next_attempt_at = reclaim_now + timedelta(seconds=retry_delay)
        row.status = next_status
        row.claimed_by = None
        row.claim_token_hash = None
        row.lease_expires_at = None
        row.next_attempt_at = next_attempt_at
        row.last_result_status = result_status
        row.last_error_kind = "claim_expired"
        row.work_item_json = _fixity_work_item_metadata_with_event(
            getattr(row, "work_item_json", None),
            event_name="last_reclaim",
            event_metadata={
                "profile": "artifact-storage-payload-fixity-work-item-reclaim-metadata-v1",
                "worker_id": normalized_worker_id,
                "previous_claimed_by": previous_claimed_by,
                "previous_claim_token_hash_prefix": previous_claim_token_hash_prefix,
                "reclaimed_at": reclaim_now.isoformat(),
                "next_status": next_status,
                "next_attempt_at": next_attempt_at.isoformat(),
                "attempt_count": attempt_count,
                "max_attempts": max_attempts,
                "execution_policy": {"payload_bytes_read": False},
            },
        )
        serialized = _serialize_fixity_work_item(row)
        if next_status == "failed":
            dead_lettered_rows.append(serialized or {})
        else:
            reclaimed_rows.append(serialized or {})
    mutated_count = len(reclaimed_rows) + len(dead_lettered_rows)
    if mutated_count:
        db.flush()
    return {
        "profile": "artifact-storage-payload-fixity-work-item-expired-claim-reclaim-v1",
        "source": "artifact_storage_fixity_work_items",
        "worker_id": normalized_worker_id,
        "limit": limit,
        "retry_delay_seconds": retry_delay,
        "expired_claim_scan_count": len(rows),
        "reclaimed_work_item_count": len(reclaimed_rows),
        "dead_lettered_work_item_count": len(dead_lettered_rows),
        "skipped_active_lease_count": skipped_active_lease_count,
        "reclaim_truncated": len(rows) >= limit,
        "reclaimed_work_items": reclaimed_rows,
        "dead_lettered_work_items": dead_lettered_rows,
        "execution_policy": {
            "expired_claim_reclaim": True,
            "payload_bytes_read": False,
            "result_ledger_write": False,
            "repair_execution": False,
            "delete_execution": False,
            "storage_inventory_read": False,
            "object_lock_verified": False,
        },
        "limitations": [
            "bounded_expired_claim_reclaim",
            "single_process_reclaim_tick",
            "payload_bytes_not_read",
            "not_payload_byte_verifier_runtime",
            "not_claim_renewal",
            "not_worker_heartbeat",
            "not_repair_executor",
            "not_delete_execution",
            "not_object_lock_verification",
            "not_exactly_once_worker_runtime",
        ],
    }


def verify_next_artifact_storage_payload_fixity_work_item(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    worker_id: str,
    visibility_timeout_seconds: int = 300,
    max_payload_bytes: int = 10 * 1024 * 1024,
    digest_prefix_length: int = 16,
    retry_delay_seconds: int = 300,
    now: datetime | None = None,
    result_ledger_writer_fn=None,
) -> dict[str, object]:
    normalized_worker_id = _required_fixity_worker_id(worker_id)
    if isinstance(max_payload_bytes, bool) or max_payload_bytes < 1:
        raise ValueError("max_payload_bytes must be positive")
    if isinstance(digest_prefix_length, bool) or digest_prefix_length < 8 or digest_prefix_length > 64:
        raise ValueError("digest_prefix_length must be between 8 and 64")
    retry_delay = _bounded_fixity_retry_delay_seconds(retry_delay_seconds)
    run_now = now or datetime.now(timezone.utc)
    storage = storage or _build_storage()
    result_ledger_writer_fn = result_ledger_writer_fn or record_artifact_storage_payload_fixity_result_ledger
    claim = claim_next_artifact_storage_payload_fixity_work_item(
        db,
        worker_id=normalized_worker_id,
        visibility_timeout_seconds=visibility_timeout_seconds,
        now=run_now,
    )
    if claim.get("claim_next_result") != "claimed":
        return {
            "profile": "artifact-storage-payload-fixity-work-item-verifier-run-v1",
            "source": "artifact_storage_fixity_work_items",
            "worker_id": normalized_worker_id,
            "queue_consumer_result": "idle",
            "claim_next": _fixity_without_claim_token(claim),
            "verification_status_counts": {},
            "payload_bytes_read_total": 0,
            "result_ledger_write_count": 0,
            "execution_policy": _fixity_work_item_verifier_execution_policy(result_ledger_writer_fn),
            "limitations": _fixity_work_item_verifier_limitations(),
        }

    claim_token = _required_fixity_claim_token(claim.get("claim_token"))
    work_item = claim.get("work_item") if isinstance(claim.get("work_item"), dict) else {}
    work_item_id = _ledger_int(claim.get("work_item_id"))
    if work_item_id is None:
        raise ValueError("claimed work item id missing")
    heartbeat = heartbeat_artifact_storage_payload_fixity_work_item(
        db,
        work_item_id=work_item_id,
        worker_id=normalized_worker_id,
        claim_token=claim_token,
        worker_stage="reading_payload",
        progress_summary={
            "work_item_id": work_item_id,
            "artifact_kind": work_item.get("artifact_kind"),
            "artifact_id": work_item.get("artifact_id"),
        },
        now=run_now,
    )
    verifier_row = _verify_fixity_work_item_payload(
        db,
        storage=storage,
        work_item=work_item,
        max_payload_bytes=max_payload_bytes,
        digest_prefix_length=digest_prefix_length,
    )
    verifier_profile = _fixity_work_item_verifier_profile(
        claim=claim,
        verifier_row=verifier_row,
        digest_prefix_length=digest_prefix_length,
        max_payload_bytes=max_payload_bytes,
    )
    result_ledger = (
        result_ledger_writer_fn(
            db,
            verifier_profile,
            worker_id=normalized_worker_id,
            run_id=f"artifact-fixity-work-item:{work_item_id}",
        )
        if result_ledger_writer_fn is not None
        else None
    )
    completion_status = _fixity_work_item_completion_status_for_verification(verifier_row["verification_status"])
    completion = complete_artifact_storage_payload_fixity_work_item(
        db,
        work_item_id=work_item_id,
        worker_id=normalized_worker_id,
        claim_token=claim_token,
        completion_status=completion_status,
        result_status=str(verifier_row["verification_status"]),
        error_kind=verifier_row.get("error_kind") if isinstance(verifier_row.get("error_kind"), str) else None,
        retry_delay_seconds=retry_delay,
        now=run_now,
    )
    return {
        "profile": "artifact-storage-payload-fixity-work-item-verifier-run-v1",
        "source": "artifact_storage_fixity_work_items",
        "worker_id": normalized_worker_id,
        "queue_consumer_result": "verified_work_item",
        "work_item_id": work_item_id,
        "verification_status_counts": {
            str(verifier_row["verification_status"]): 1,
        },
        "payload_bytes_read_total": _ledger_int(verifier_row.get("bytes_read"), default=0) or 0,
        "result_ledger_write_count": (
            result_ledger.get("inserted_result_count")
            if isinstance(result_ledger, dict) and isinstance(result_ledger.get("inserted_result_count"), int)
            else 0
        ),
        "heartbeat": heartbeat,
        "claim_next": _fixity_without_claim_token(claim),
        "verifier_profile": verifier_profile,
        "result_ledger": result_ledger,
        "completion": completion,
        "execution_policy": _fixity_work_item_verifier_execution_policy(result_ledger_writer_fn),
        "limitations": _fixity_work_item_verifier_limitations(),
    }


def artifact_storage_payload_fixity_verifier_profile(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    daily_sample_rate: float = 0.001,
    rolling_rescan_interval_days: int = 365,
    sample_day: str | None = None,
    sample_seed: str = "webarchiver-payload-fixity-verifier-v1",
    digest_prefix_length: int = 16,
    limit: int = 100,
    max_payload_bytes: int = 10 * 1024 * 1024,
) -> dict[str, object]:
    if isinstance(daily_sample_rate, bool) or not 0 <= daily_sample_rate <= 1:
        raise ValueError("daily_sample_rate must be between 0 and 1")
    if isinstance(rolling_rescan_interval_days, bool) or rolling_rescan_interval_days < 1:
        raise ValueError("rolling_rescan_interval_days must be >= 1")
    if not isinstance(sample_seed, str) or not sample_seed.strip():
        raise ValueError("sample_seed must be non-empty")
    if isinstance(digest_prefix_length, bool) or digest_prefix_length < 8 or digest_prefix_length > 64:
        raise ValueError("digest_prefix_length must be between 8 and 64")
    if isinstance(limit, bool) or limit < 0:
        raise ValueError("limit must be non-negative")
    if isinstance(max_payload_bytes, bool) or max_payload_bytes < 1:
        raise ValueError("max_payload_bytes must be positive")

    normalized_sample_day = _normalize_sample_day(sample_day)
    sample_day_ordinal = normalized_sample_day.toordinal()
    storage = storage or _build_storage()
    active_entries = _active_content_addressed_payload_verification_entries(db)
    distinct_digest_count = len({str(entry["payload_digest"]) for entry in active_entries})
    candidate_rows: list[dict[str, object]] = []
    for entry in active_entries:
        digest = str(entry["payload_digest"])
        sample_score = _deterministic_sample_score(sample_seed.strip(), digest)
        sample_reasons: list[str] = []
        if sample_score < daily_sample_rate:
            sample_reasons.append("daily_random_sample")
        if _rolling_rescan_bucket(digest, rolling_rescan_interval_days) == sample_day_ordinal % rolling_rescan_interval_days:
            sample_reasons.append("rolling_rescan_window")
        if not sample_reasons:
            continue
        candidate_rows.append(
            {
                "artifact_kind": entry["artifact_kind"],
                "artifact_id": entry["artifact_id"],
                "storage_key": entry["storage_key"],
                "payload_digest": digest,
                "expected_size": _positive_int_or_none(entry["size_bytes"]),
                "payload_digest_prefix": digest[:digest_prefix_length],
                "expected_content_length_bucket": _byte_size_bucket(entry["size_bytes"]),
                "content_type_bucket": entry["content_type_bucket"],
                "sample_reasons": sample_reasons,
                "sample_score_bucket": _sample_score_bucket(sample_score),
            }
        )
    candidate_rows.sort(
        key=lambda row: (
            str(row["payload_digest_prefix"]),
            str(row["artifact_kind"]),
            int(row["artifact_id"]),
        )
    )
    bounded_candidate_rows = candidate_rows[:limit]
    verifier_rows: list[dict[str, object]] = []
    for row in bounded_candidate_rows:
        expected_size = row["expected_size"]
        actual_size: int | None = None
        actual_digest: str | None = None
        bytes_read = 0
        error_kind: str | None = None
        if isinstance(expected_size, int) and expected_size > max_payload_bytes:
            verification_status = "skipped_too_large"
        else:
            try:
                payload = storage.get_bytes(str(row["storage_key"]))
            except FileNotFoundError:
                verification_status = "missing_object"
                error_kind = "FileNotFoundError"
            except Exception as exc:
                verification_status = "read_error"
                error_kind = type(exc).__name__
            else:
                actual_size = len(payload)
                bytes_read = actual_size
                actual_digest = hashlib.sha256(payload).hexdigest()
                expected_size_matches = expected_size is None or expected_size == actual_size
                if actual_digest == row["payload_digest"] and expected_size_matches:
                    verification_status = "verified"
                elif actual_digest != row["payload_digest"]:
                    verification_status = "digest_mismatch"
                else:
                    verification_status = "size_mismatch"
        verifier_rows.append(
            {
                "artifact_kind": row["artifact_kind"],
                "artifact_id": row["artifact_id"],
                "payload_digest_prefix": row["payload_digest_prefix"],
                "expected_content_length_bucket": row["expected_content_length_bucket"],
                "actual_content_length_bucket": _byte_size_bucket(actual_size),
                "content_type_bucket": row["content_type_bucket"],
                "sample_reasons": row["sample_reasons"],
                "sample_score_bucket": row["sample_score_bucket"],
                "verification_status": verification_status,
                "error_kind": error_kind,
                "bytes_read": bytes_read,
                "expected_digest_prefix": row["payload_digest_prefix"],
                "actual_digest_prefix": actual_digest[:digest_prefix_length] if actual_digest is not None else None,
            }
        )
    verification_status_counts = {
        "verified": sum(1 for row in verifier_rows if row["verification_status"] == "verified"),
        "digest_mismatch": sum(1 for row in verifier_rows if row["verification_status"] == "digest_mismatch"),
        "size_mismatch": sum(1 for row in verifier_rows if row["verification_status"] == "size_mismatch"),
        "missing_object": sum(1 for row in verifier_rows if row["verification_status"] == "missing_object"),
        "read_error": sum(1 for row in verifier_rows if row["verification_status"] == "read_error"),
        "skipped_too_large": sum(1 for row in verifier_rows if row["verification_status"] == "skipped_too_large"),
    }
    error_kind_counts: dict[str, int] = {}
    for row in verifier_rows:
        error_kind = row.get("error_kind")
        if isinstance(error_kind, str) and error_kind:
            error_kind_counts[error_kind] = error_kind_counts.get(error_kind, 0) + 1
    return {
        "profile": "bagit-warcio-inspired-payload-fixity-verifier-profile-v1",
        "source": "active_content_addressed_artifact_metadata_plus_storage_bytes",
        "sample_day": normalized_sample_day.isoformat(),
        "daily_sample_rate": daily_sample_rate,
        "rolling_rescan_interval_days": rolling_rescan_interval_days,
        "sample_seed_hash_prefix": hashlib.sha256(sample_seed.strip().encode("utf-8")).hexdigest()[:16],
        "digest_prefix_length": digest_prefix_length,
        "max_payload_bytes": max_payload_bytes,
        "active_payload_reference_count": len(active_entries),
        "distinct_payload_digest_count": distinct_digest_count,
        "eligible_verification_count": len(candidate_rows),
        "selected_verification_count": len(verifier_rows),
        "sample_row_limit": limit,
        "sample_row_truncated": len(candidate_rows) > limit,
        "verification_status_counts": verification_status_counts,
        "verification_error_kind_counts": error_kind_counts,
        "payload_bytes_read_total": sum(int(row["bytes_read"]) for row in verifier_rows),
        "sample_rows": verifier_rows,
        "execution_policy": {
            "metadata_only": False,
            "payload_bytes_read": True,
            "storage_inventory_read": False,
            "object_lock_verified": False,
            "repair_execution": False,
            "delete_execution": False,
        },
        "limitations": [
            "bounded_payload_byte_verification",
            "payload_bytes_read",
            "not_storage_inventory_reader",
            "not_repair_executor",
            "not_object_lock_verification",
            "not_delete_execution",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
            "sample_rows_bounded",
        ],
    }


def record_artifact_storage_payload_fixity_result_ledger(
    db: Session,
    verifier_profile: dict[str, object],
    *,
    worker_id: str | None = None,
    run_id: str | None = None,
) -> dict[str, object]:
    if not isinstance(verifier_profile, dict):
        raise ValueError("verifier_profile must be a dict")
    if verifier_profile.get("profile") != "bagit-warcio-inspired-payload-fixity-verifier-profile-v1":
        raise ValueError("verifier_profile must be bagit-warcio-inspired-payload-fixity-verifier-profile-v1")
    rows = verifier_profile.get("sample_rows")
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise ValueError("verifier_profile.sample_rows must be a list")

    normalized_worker_id = _ledger_text(worker_id, max_length=255)
    normalized_run_id = _ledger_text(run_id, max_length=96) or _payload_fixity_result_run_id(
        verifier_profile,
        worker_id=normalized_worker_id,
    )
    sample_day = _ledger_text(verifier_profile.get("sample_day"), max_length=10)
    status_counts: dict[str, int] = {}
    inserted_result_count = 0
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError("verifier_profile.sample_rows must contain dict rows")
        artifact_kind = _ledger_text(row.get("artifact_kind"), max_length=16, default="unknown")
        artifact_id = _ledger_int(row.get("artifact_id"))
        if artifact_id is None:
            raise ValueError("verifier row artifact_id must be an integer")
        verification_status = _ledger_text(row.get("verification_status"), max_length=32, default="unknown")
        bytes_read = _ledger_int(row.get("bytes_read"), default=0) or 0
        result = ArtifactStorageFixityResult(
            run_id=normalized_run_id,
            worker_id=normalized_worker_id,
            sample_day=sample_day,
            artifact_kind=artifact_kind,
            artifact_id=artifact_id,
            expected_digest_prefix=_ledger_text(row.get("expected_digest_prefix"), max_length=64),
            actual_digest_prefix=_ledger_text(row.get("actual_digest_prefix"), max_length=64),
            expected_content_length_bucket=_ledger_text(row.get("expected_content_length_bucket"), max_length=32),
            actual_content_length_bucket=_ledger_text(row.get("actual_content_length_bucket"), max_length=32),
            content_type_bucket=_ledger_text(row.get("content_type_bucket"), max_length=64),
            verification_status=verification_status,
            error_kind=_ledger_text(row.get("error_kind"), max_length=120),
            bytes_read=bytes_read,
            result_json=_compact_fixity_result_metadata(row, row_index=index),
        )
        db.add(result)
        inserted_result_count += 1
        status_counts[verification_status] = status_counts.get(verification_status, 0) + 1
    if inserted_result_count:
        db.flush()
    return {
        "profile": "artifact-storage-payload-fixity-result-ledger-write-v1",
        "source_profile": verifier_profile.get("profile"),
        "result_table": "artifact_storage_fixity_results",
        "run_id": normalized_run_id,
        "worker_id": normalized_worker_id,
        "sample_day": sample_day,
        "inserted_result_count": inserted_result_count,
        "verification_status_counts": status_counts,
        "execution_policy": {
            "result_ledger_write": True,
            "payload_bytes_stored": False,
            "raw_urls_stored": False,
            "artifact_paths_stored": False,
            "repair_execution": False,
            "delete_execution": False,
        },
        "limitations": [
            "result_ledger_only",
            "bounded_verifier_results_only",
            "not_payload_fixity_queue_consumer",
            "not_repair_executor",
            "not_delete_execution",
            "not_object_lock_verification",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_stored",
            "not_exactly_once_worker_runtime",
        ],
    }


def _payload_fixity_work_queue_run_id(profile: dict[str, object], *, worker_id: str | None) -> str:
    source = {
        "worker_id": worker_id,
        "sample_day": profile.get("sample_day"),
        "sample_seed_hash_prefix": profile.get("sample_seed_hash_prefix"),
        "eligible_sample_count": profile.get("eligible_sample_count"),
        "sample_row_count": profile.get("sample_row_count"),
    }
    digest = hashlib.sha256(json.dumps(source, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]
    return f"artifact-fixity-enqueue:{digest}"


def _payload_fixity_work_queue_key(profile: dict[str, object], row: dict[str, object]) -> str:
    source = {
        "profile": "artifact-storage-payload-fixity-work-item-v1",
        "sample_day": profile.get("sample_day"),
        "sample_seed_hash_prefix": profile.get("sample_seed_hash_prefix"),
        "artifact_kind": _ledger_text(row.get("artifact_kind"), max_length=16, default="unknown"),
        "artifact_id": _ledger_int(row.get("artifact_id")),
        "payload_digest_prefix": _ledger_text(row.get("payload_digest_prefix"), max_length=64),
    }
    digest = hashlib.sha256(json.dumps(source, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]
    return f"artifact-fixity-work:{digest}"


def _existing_fixity_work_queue_keys(db: Session, queue_keys: list[str]) -> set[str]:
    unique_queue_keys = sorted({key for key in queue_keys if isinstance(key, str) and key})
    if not unique_queue_keys:
        return set()
    rows = (
        db.query(ArtifactStorageFixityWorkItem)
        .filter(ArtifactStorageFixityWorkItem.queue_key.in_(unique_queue_keys))
        .all()
    )
    return {
        row.queue_key
        for row in rows
        if isinstance(getattr(row, "queue_key", None), str) and getattr(row, "queue_key")
    }


def _normalize_queue_due_at(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if not isinstance(value, datetime):
        raise ValueError("next_attempt_at must be a datetime")
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _compact_fixity_work_item_metadata(row: dict[str, object], *, row_index: int) -> dict[str, object]:
    sample_reasons = row.get("sample_reasons")
    if not isinstance(sample_reasons, list):
        sample_reasons = []
    return {
        "profile": "artifact-storage-payload-fixity-work-item-row-v1",
        "row_index": row_index,
        "payload_digest_prefix": _ledger_text(row.get("payload_digest_prefix"), max_length=64),
        "sample_reasons": [reason for reason in sample_reasons if isinstance(reason, str)][:8],
        "sample_score_bucket": _ledger_text(row.get("sample_score_bucket"), max_length=32),
        "fixity_status": _ledger_text(row.get("fixity_status"), max_length=64),
        "storage_backend": _ledger_text(row.get("storage_backend"), max_length=64),
    }


def _required_fixity_worker_id(value: object) -> str:
    normalized = _ledger_text(value, max_length=255)
    if normalized is None:
        raise ValueError("worker_id is required")
    return normalized


def _required_fixity_claim_token(value: object) -> str:
    normalized = _ledger_text(value, max_length=512)
    if normalized is None:
        raise ValueError("claim_token is required")
    return normalized


def _required_fixity_completion_status(value: object) -> str:
    normalized = _ledger_text(value, max_length=32)
    if normalized not in {"completed", "failed", "retry"}:
        raise ValueError("completion_status must be completed, failed, or retry")
    return normalized


def _required_fixity_worker_stage(value: object) -> str:
    normalized = _ledger_text(value, max_length=32)
    if normalized is None:
        raise ValueError("worker_stage is required")
    return normalized


def _bounded_fixity_visibility_timeout_seconds(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("visibility_timeout_seconds must be an integer")
    if not 1 <= value <= 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    return value


def _bounded_fixity_retry_delay_seconds(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("retry_delay_seconds must be an integer")
    if not 0 <= value <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    return value


def _claim_token_hash_prefix(value: object) -> str | None:
    normalized = _ledger_text(value, max_length=64)
    return normalized[:16] if normalized is not None else None


def _fixity_work_item_claim_expired(value: object, now: datetime) -> bool:
    if not isinstance(value, datetime):
        return True
    lease_expires_at = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return lease_expires_at <= now


def _fixity_work_item_completion_guard(
    row: object,
    *,
    worker_id: str,
    claim_token: str,
    now: datetime,
) -> str | None:
    if _ledger_text(getattr(row, "status", None), max_length=32) != "claimed":
        return "not_completable"
    if _ledger_text(getattr(row, "claimed_by", None), max_length=255) != worker_id:
        return "worker_mismatch"
    if _fixity_work_item_claim_expired(getattr(row, "lease_expires_at", None), now):
        return "claim_expired"
    expected_claim_token_hash = _ledger_text(getattr(row, "claim_token_hash", None), max_length=64)
    submitted_claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    if expected_claim_token_hash is None or not secrets.compare_digest(
        submitted_claim_token_hash,
        expected_claim_token_hash,
    ):
        return "claim_token_mismatch"
    return None


def _fixity_work_item_metadata_with_event(
    metadata: object,
    *,
    event_name: str,
    event_metadata: dict[str, object],
) -> dict[str, object]:
    base = dict(metadata) if isinstance(metadata, dict) else {}
    base[event_name] = event_metadata
    return base


def _serialize_fixity_work_item(row: object | None, *, status: str | None = None) -> dict[str, object] | None:
    if row is None:
        return None
    next_attempt_at = getattr(row, "next_attempt_at", None)
    lease_expires_at = getattr(row, "lease_expires_at", None)
    return {
        "work_item_id": _ledger_int(getattr(row, "id", None)),
        "queue_key": _ledger_text(getattr(row, "queue_key", None), max_length=96),
        "status": status or _ledger_text(getattr(row, "status", None), max_length=32),
        "sample_day": _ledger_text(getattr(row, "sample_day", None), max_length=10),
        "artifact_kind": _ledger_text(getattr(row, "artifact_kind", None), max_length=16),
        "artifact_id": _ledger_int(getattr(row, "artifact_id", None)),
        "expected_digest_prefix": _ledger_text(getattr(row, "expected_digest_prefix", None), max_length=64),
        "expected_content_length_bucket": _ledger_text(
            getattr(row, "expected_content_length_bucket", None),
            max_length=32,
        ),
        "content_type_bucket": _ledger_text(getattr(row, "content_type_bucket", None), max_length=64),
        "sample_score_bucket": _ledger_text(getattr(row, "sample_score_bucket", None), max_length=32),
        "attempt_count": _ledger_int(getattr(row, "attempt_count", None), default=0) or 0,
        "max_attempts": _ledger_int(getattr(row, "max_attempts", None), default=0) or 0,
        "next_attempt_at": next_attempt_at.isoformat() if isinstance(next_attempt_at, datetime) else None,
        "claimed_by": _ledger_text(getattr(row, "claimed_by", None), max_length=255),
        "lease_expires_at": lease_expires_at.isoformat() if isinstance(lease_expires_at, datetime) else None,
        "claim_token_hash_prefix": _claim_token_hash_prefix(getattr(row, "claim_token_hash", None)),
        "last_result_status": _ledger_text(getattr(row, "last_result_status", None), max_length=32),
        "last_error_kind": _ledger_text(getattr(row, "last_error_kind", None), max_length=120),
    }


def _fixity_work_item_claim_next_response(
    *,
    row: object | None,
    claim_next_result: str,
    worker_id: str,
    visibility_timeout_seconds: int,
    claim_token: str | None,
    claim_token_hash_prefix: str | None,
    claimed_at: datetime,
    lease_expires_at: datetime,
) -> dict[str, object]:
    return {
        "profile": "artifact-storage-payload-fixity-work-item-claim-next-v1",
        "source": "artifact_storage_fixity_work_items",
        "claim_next_result": claim_next_result,
        "work_item_id": _ledger_int(getattr(row, "id", None)) if row is not None else None,
        "worker_id": worker_id,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "claimed_at": claimed_at.isoformat(),
        "lease_expires_at": lease_expires_at.isoformat(),
        "claim_token": claim_token,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "work_item": _serialize_fixity_work_item(row, status="claimed" if row is not None else None),
        "execution_policy": {
            "claim_next_only": True,
            "payload_bytes_read": False,
            "repair_execution": False,
            "delete_execution": False,
        },
        "limitations": [
            "claim_next_only",
            "bounded_pending_scan",
            "not_payload_byte_verifier_runtime",
            "not_storage_inventory_reader",
            "not_repair_executor",
            "not_delete_execution",
            "not_object_lock_verification",
            "claim_token_returned_once",
            "claim_token_hash_only_persisted",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_read",
            "not_exactly_once_worker_runtime",
        ],
    }


def _fixity_work_item_completion_response(
    *,
    row: object | None,
    completion_result: str,
    worker_id: str,
    completion_status: str | None,
    completed_at: datetime,
    claim_token_hash_prefix: str | None,
) -> dict[str, object]:
    return {
        "profile": "artifact-storage-payload-fixity-work-item-completion-v1",
        "source": "artifact_storage_fixity_work_items",
        "completion_result": completion_result,
        "work_item_id": _ledger_int(getattr(row, "id", None)) if row is not None else None,
        "worker_id": worker_id,
        "completion_status": completion_status,
        "completed_at": completed_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "work_item": _serialize_fixity_work_item(row),
        "execution_policy": {
            "completion_only": True,
            "payload_bytes_read": False,
            "repair_execution": False,
            "delete_execution": False,
        },
        "limitations": [
            "completion_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "not_payload_byte_verifier_runtime",
            "not_storage_inventory_reader",
            "not_repair_executor",
            "not_delete_execution",
            "not_object_lock_verification",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_read",
            "not_exactly_once_worker_runtime",
        ],
    }


def _fixity_work_item_renewal_response(
    *,
    row: object | None,
    renewal_result: str,
    worker_id: str,
    visibility_timeout_seconds: int,
    renewed_at: datetime,
    lease_expires_at: object,
    claim_token_hash_prefix: str | None,
) -> dict[str, object]:
    return {
        "profile": "artifact-storage-payload-fixity-work-item-claim-renewal-v1",
        "source": "artifact_storage_fixity_work_items",
        "renewal_result": renewal_result,
        "work_item_id": _ledger_int(getattr(row, "id", None)) if row is not None else None,
        "worker_id": worker_id,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "renewed_at": renewed_at.isoformat(),
        "lease_expires_at": lease_expires_at.isoformat() if isinstance(lease_expires_at, datetime) else None,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "work_item": _serialize_fixity_work_item(row),
        "execution_policy": {
            "renewal_only": True,
            "claim_token_required": True,
            "payload_bytes_read": False,
            "result_ledger_write": False,
            "repair_execution": False,
            "delete_execution": False,
        },
        "limitations": [
            "renewal_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "not_payload_byte_verifier_runtime",
            "not_background_heartbeat_loop",
            "not_worker_liveness_probe",
            "not_repair_executor",
            "not_delete_execution",
            "not_object_lock_verification",
            "not_exactly_once_worker_runtime",
        ],
    }


def _fixity_work_item_heartbeat_response(
    *,
    row: object | None,
    heartbeat_result: str,
    worker_id: str,
    worker_stage: str,
    heartbeat_at: datetime,
    progress_summary: dict[str, object],
    claim_token_hash_prefix: str | None,
) -> dict[str, object]:
    return {
        "profile": "artifact-storage-payload-fixity-work-item-heartbeat-v1",
        "source": "artifact_storage_fixity_work_items",
        "heartbeat_result": heartbeat_result,
        "work_item_id": _ledger_int(getattr(row, "id", None)) if row is not None else None,
        "worker_id": worker_id,
        "worker_stage": worker_stage,
        "heartbeat_at": heartbeat_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "progress_summary": progress_summary,
        "work_item": _serialize_fixity_work_item(row),
        "execution_policy": {
            "heartbeat_only": True,
            "claim_token_required": True,
            "payload_bytes_read": False,
            "lease_renewal": False,
            "result_ledger_write": False,
            "repair_execution": False,
            "delete_execution": False,
        },
        "limitations": [
            "heartbeat_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "compact_progress_only",
            "not_payload_byte_verifier_runtime",
            "not_background_heartbeat_loop",
            "not_claim_renewal",
            "not_worker_process_probe",
            "not_repair_executor",
            "not_delete_execution",
            "not_object_lock_verification",
            "not_exactly_once_worker_runtime",
        ],
    }


def _fixity_work_item_verifier_execution_policy(result_ledger_writer_fn) -> dict[str, object]:
    return {
        "queue_consumer": True,
        "claim_next": True,
        "worker_heartbeat_write": True,
        "payload_bytes_read": True,
        "result_ledger_write": result_ledger_writer_fn is not None,
        "repair_execution": False,
        "delete_execution": False,
        "storage_inventory_read": False,
        "object_lock_verified": False,
    }


def _fixity_work_item_verifier_limitations() -> list[str]:
    return [
        "single_work_item_queue_consumer",
        "bounded_payload_byte_verification",
        "inline_claim_heartbeat_only",
        "payload_bytes_read",
        "not_storage_inventory_reader",
        "not_background_heartbeat_loop",
        "not_repair_executor",
        "not_delete_execution",
        "not_object_lock_verification",
        "raw_urls_not_returned",
        "artifact_paths_not_returned",
        "not_exactly_once_worker_runtime",
    ]


def _fixity_without_claim_token(payload: dict[str, object]) -> dict[str, object]:
    public_payload = dict(payload)
    if "claim_token" in public_payload:
        public_payload["claim_token"] = None
    return public_payload


def _verify_fixity_work_item_payload(
    db: Session,
    *,
    storage: ArtifactStorage,
    work_item: dict[str, object],
    max_payload_bytes: int,
    digest_prefix_length: int,
) -> dict[str, object]:
    artifact_kind = _ledger_text(work_item.get("artifact_kind"), max_length=16, default="unknown")
    artifact_id = _ledger_int(work_item.get("artifact_id"))
    base_row = {
        "artifact_kind": artifact_kind,
        "artifact_id": artifact_id if artifact_id is not None else 0,
        "payload_digest_prefix": _ledger_text(work_item.get("expected_digest_prefix"), max_length=64),
        "expected_content_length_bucket": _ledger_text(
            work_item.get("expected_content_length_bucket"),
            max_length=32,
        ),
        "actual_content_length_bucket": "unknown",
        "content_type_bucket": _ledger_text(work_item.get("content_type_bucket"), max_length=64),
        "sample_reasons": ["fixity_work_queue"],
        "sample_score_bucket": _ledger_text(work_item.get("sample_score_bucket"), max_length=32),
        "bytes_read": 0,
        "expected_digest_prefix": _ledger_text(work_item.get("expected_digest_prefix"), max_length=64),
        "actual_digest_prefix": None,
    }
    entry = _content_addressed_payload_verification_entry_for_work_item(db, artifact_kind, artifact_id)
    if entry is None:
        return {
            **base_row,
            "verification_status": "artifact_reference_missing",
            "error_kind": "ArtifactReferenceMissing",
        }
    expected_size = entry.get("size_bytes")
    if isinstance(expected_size, int) and expected_size > max_payload_bytes:
        return {
            **base_row,
            "payload_digest_prefix": str(entry["payload_digest"])[:digest_prefix_length],
            "expected_digest_prefix": str(entry["payload_digest"])[:digest_prefix_length],
            "expected_content_length_bucket": _byte_size_bucket(expected_size),
            "content_type_bucket": entry["content_type_bucket"],
            "verification_status": "skipped_too_large",
            "error_kind": None,
        }
    actual_size: int | None = None
    actual_digest: str | None = None
    try:
        payload = storage.get_bytes(str(entry["storage_key"]))
    except FileNotFoundError:
        verification_status = "missing_object"
        error_kind = "FileNotFoundError"
    except Exception as exc:
        verification_status = "read_error"
        error_kind = type(exc).__name__
    else:
        actual_size = len(payload)
        actual_digest = hashlib.sha256(payload).hexdigest()
        expected_size_matches = expected_size is None or expected_size == actual_size
        if actual_digest == entry["payload_digest"] and expected_size_matches:
            verification_status = "verified"
        elif actual_digest != entry["payload_digest"]:
            verification_status = "digest_mismatch"
        else:
            verification_status = "size_mismatch"
        error_kind = None
    return {
        **base_row,
        "payload_digest_prefix": str(entry["payload_digest"])[:digest_prefix_length],
        "expected_digest_prefix": str(entry["payload_digest"])[:digest_prefix_length],
        "actual_digest_prefix": actual_digest[:digest_prefix_length] if actual_digest is not None else None,
        "expected_content_length_bucket": _byte_size_bucket(expected_size),
        "actual_content_length_bucket": _byte_size_bucket(actual_size),
        "content_type_bucket": entry["content_type_bucket"],
        "verification_status": verification_status,
        "error_kind": error_kind,
        "bytes_read": actual_size if isinstance(actual_size, int) else 0,
    }


def _content_addressed_payload_verification_entry_for_work_item(
    db: Session,
    artifact_kind: str | None,
    artifact_id: int | None,
) -> dict[str, object] | None:
    if artifact_id is None or artifact_kind not in {"get", "post"}:
        return None
    model = GetArtifact if artifact_kind == "get" else PostArtifact
    row = db.query(model).filter(model.id == artifact_id).one_or_none()
    if row is None or getattr(row, "is_deleted", False) is True:
        return None
    content_hash = _normalized_sha256_hex(getattr(row, "content_hash", None))
    storage_path = getattr(row, "storage_path", None)
    if content_hash is None or not isinstance(storage_path, str) or not storage_path.strip():
        return None
    return {
        "artifact_kind": artifact_kind,
        "artifact_id": artifact_id,
        "storage_key": storage_path.strip(),
        "payload_digest": content_hash,
        "size_bytes": _positive_int_or_none(getattr(row, "size_bytes", None)),
        "content_type_bucket": _content_type_code_bucket(getattr(row, "content_type_code", None)),
    }


def _fixity_work_item_verifier_profile(
    *,
    claim: dict[str, object],
    verifier_row: dict[str, object],
    digest_prefix_length: int,
    max_payload_bytes: int,
) -> dict[str, object]:
    sample_day = None
    work_item = claim.get("work_item")
    if isinstance(work_item, dict):
        sample_day = _ledger_text(work_item.get("sample_day"), max_length=10)
    return {
        "profile": "bagit-warcio-inspired-payload-fixity-verifier-profile-v1",
        "source": "artifact_storage_fixity_work_item_queue_plus_storage_bytes",
        "sample_day": sample_day,
        "daily_sample_rate": None,
        "rolling_rescan_interval_days": None,
        "sample_seed_hash_prefix": "artifact-fixity-work-queue",
        "digest_prefix_length": digest_prefix_length,
        "max_payload_bytes": max_payload_bytes,
        "active_payload_reference_count": 1,
        "distinct_payload_digest_count": 1,
        "eligible_verification_count": 1,
        "selected_verification_count": 1,
        "sample_row_limit": 1,
        "sample_row_truncated": False,
        "verification_status_counts": {str(verifier_row["verification_status"]): 1},
        "verification_error_kind_counts": (
            {str(verifier_row["error_kind"]): 1}
            if isinstance(verifier_row.get("error_kind"), str) and verifier_row.get("error_kind")
            else {}
        ),
        "payload_bytes_read_total": _ledger_int(verifier_row.get("bytes_read"), default=0) or 0,
        "sample_rows": [verifier_row],
        "execution_policy": {
            "metadata_only": False,
            "queue_consumer": True,
            "payload_bytes_read": True,
            "storage_inventory_read": False,
            "object_lock_verified": False,
            "repair_execution": False,
            "delete_execution": False,
        },
        "limitations": _fixity_work_item_verifier_limitations(),
    }


def _fixity_work_item_completion_status_for_verification(status: object) -> str:
    if status == "read_error":
        return "retry"
    if status == "artifact_reference_missing":
        return "failed"
    return "completed"


def _payload_fixity_result_run_id(profile: dict[str, object], *, worker_id: str | None) -> str:
    now = datetime.now(timezone.utc).isoformat()
    source = {
        "worker_id": worker_id,
        "sample_day": profile.get("sample_day"),
        "sample_seed_hash_prefix": profile.get("sample_seed_hash_prefix"),
        "eligible_verification_count": profile.get("eligible_verification_count"),
        "selected_verification_count": profile.get("selected_verification_count"),
        "created_at": now,
    }
    digest = hashlib.sha256(json.dumps(source, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]
    return f"artifact-fixity-run:{digest}"


def _ledger_text(value: object, *, max_length: int, default: str | None = None) -> str | None:
    if not isinstance(value, str):
        return default
    normalized = value.strip()
    if not normalized:
        return default
    return normalized[:max_length]


def _ledger_int(value: object, *, default: int | None = None) -> int | None:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    return default


def _required_inventory_manifest_key(value: object) -> str:
    normalized = _ledger_text(value, max_length=1024)
    if normalized is None:
        raise ValueError("manifest_key is required")
    return normalized


def _required_inventory_manifest_format(value: object) -> str:
    normalized = _ledger_text(value, max_length=16)
    if normalized not in {"jsonl", "csv"}:
        raise ValueError("manifest_format must be jsonl or csv")
    return normalized


def _inventory_manifest_run_id(profile: dict[str, object], *, worker_id: str | None) -> str:
    source = {
        "worker_id": worker_id,
        "inventory_manifest_key": profile.get("inventory_manifest_key"),
        "inventory_manifest_format": profile.get("inventory_manifest_format"),
        "prefix": profile.get("prefix"),
        "complete_manifest": profile.get("complete_manifest"),
        "manifest_row_scan_count": profile.get("manifest_row_scan_count"),
        "inventory_object_count": profile.get("inventory_object_count"),
    }
    digest = hashlib.sha256(json.dumps(source, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]
    return f"artifact-inventory-manifest:{digest}"


def _inventory_manifest_cursor(profile: dict[str, object]) -> str:
    source = {
        "inventory_manifest_key": profile.get("inventory_manifest_key"),
        "inventory_manifest_format": profile.get("inventory_manifest_format"),
        "prefix": profile.get("prefix"),
        "complete_manifest": profile.get("complete_manifest"),
    }
    digest = hashlib.sha256(json.dumps(source, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]
    return f"inventory-cursor:{digest}"


def _inventory_manifest_run_key(profile: dict[str, object], *, run_id: str, worker_id: str | None) -> str:
    source = {
        "run_id": run_id,
        "worker_id": worker_id,
        "inventory_cursor": _inventory_manifest_cursor(profile),
    }
    digest = hashlib.sha256(json.dumps(source, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]
    return f"artifact-inventory-run:{digest}"


def _inventory_manifest_ledger_summary(profile: dict[str, object]) -> dict[str, object]:
    return {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-summary-v1",
        "source_profile": profile.get("profile"),
        "storage_backend": profile.get("storage_backend"),
        "inventory_manifest_format": profile.get("inventory_manifest_format"),
        "complete_manifest": profile.get("complete_manifest"),
        "manifest_bytes_read": profile.get("manifest_bytes_read"),
        "manifest_row_scan_count": profile.get("manifest_row_scan_count"),
        "manifest_row_truncated": profile.get("manifest_row_truncated"),
        "malformed_inventory_row_count": profile.get("malformed_inventory_row_count"),
        "inventory_object_count": profile.get("inventory_object_count"),
        "active_reference_count": profile.get("active_reference_count"),
        "distinct_referenced_storage_key_count": profile.get("distinct_referenced_storage_key_count"),
        "referenced_inventory_key_count": profile.get("referenced_inventory_key_count"),
        "orphan_candidate_key_count": profile.get("orphan_candidate_key_count"),
        "orphan_candidate_key_truncated": profile.get("orphan_candidate_key_truncated"),
        "missing_reference_key_count": profile.get("missing_reference_key_count"),
        "missing_reference_key_truncated": profile.get("missing_reference_key_truncated"),
        "inventory_object_size_bytes_total": profile.get("inventory_object_size_bytes_total"),
        "raw_inventory_keys_stored": False,
        "raw_urls_stored": False,
        "payload_bytes_stored": False,
    }


def _parse_inventory_manifest_rows(
    payload: bytes,
    *,
    manifest_format: str,
    prefix: str | None,
    max_inventory_rows: int,
) -> dict[str, object]:
    text = payload.decode("utf-8")
    entries: list[dict[str, object]] = []
    malformed_row_count = 0
    row_scan_count = 0
    if manifest_format == "jsonl":
        row_iter = _iter_inventory_jsonl_rows(text)
    else:
        row_iter = _iter_inventory_csv_rows(text)
    for row in row_iter:
        row_scan_count += 1
        if row_scan_count > max_inventory_rows:
            break
        entry = _inventory_entry_from_row(row, prefix=prefix)
        if entry is None:
            malformed_row_count += 1
            continue
        entries.append(entry)
    return {
        "entries": entries,
        "row_scan_count": min(row_scan_count, max_inventory_rows),
        "row_truncated": row_scan_count > max_inventory_rows,
        "malformed_row_count": malformed_row_count,
    }


def _iter_inventory_jsonl_rows(text: str):
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            yield None
            continue
        yield row


def _iter_inventory_csv_rows(text: str):
    reader = csv.DictReader(io.StringIO(text))
    yield from reader


def _inventory_entry_from_row(row: object, *, prefix: str | None) -> dict[str, object] | None:
    if not isinstance(row, dict):
        return None
    storage_key = _ledger_text(
        row.get("key") or row.get("Key") or row.get("storage_key") or row.get("StorageKey"),
        max_length=2048,
    )
    if storage_key is None:
        return None
    if prefix is not None and not storage_key.startswith(prefix):
        return None
    entry: dict[str, object] = {"storage_key": storage_key}
    size_bytes = _inventory_size_bytes(row.get("size") or row.get("Size") or row.get("size_bytes"))
    if size_bytes is not None:
        entry["size_bytes"] = size_bytes
    etag = _ledger_text(row.get("etag") or row.get("ETag") or row.get("checksum"), max_length=128)
    if etag is not None:
        entry["etag_or_checksum_prefix"] = etag[:32]
    storage_class = _ledger_text(row.get("storage_class") or row.get("StorageClass"), max_length=64)
    if storage_class is not None:
        entry["storage_class"] = storage_class
    return entry


def _inventory_size_bytes(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _compact_fixity_progress_summary(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    compact: dict[str, object] = {}
    for key, item in value.items():
        compact_key = _ledger_text(key, max_length=48)
        if compact_key is None:
            continue
        if any(marker in compact_key.lower() for marker in ("token", "secret", "password", "url", "path")):
            continue
        if isinstance(item, bool):
            compact[compact_key] = item
        elif isinstance(item, int):
            compact[compact_key] = item
        elif isinstance(item, float):
            compact[compact_key] = round(item, 6)
        elif isinstance(item, str):
            text = _ledger_text(item, max_length=80)
            if text is not None and not any(marker in text.lower() for marker in ("://", "token", "secret", "password")):
                compact[compact_key] = text
        if len(compact) >= 8:
            break
    return compact


def _fixity_work_item_last_heartbeat_metadata(row: object) -> dict[str, object] | None:
    metadata = getattr(row, "work_item_json", None)
    if not isinstance(metadata, dict):
        return None
    heartbeat = metadata.get("last_heartbeat")
    if not isinstance(heartbeat, dict):
        return None
    heartbeat_at = _parse_fixity_iso_datetime(heartbeat.get("heartbeat_at"))
    if heartbeat_at is None:
        return None
    return {
        "heartbeat_at": heartbeat_at,
        "worker_stage": _ledger_text(heartbeat.get("worker_stage"), max_length=32),
    }


def _parse_fixity_iso_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _seconds_age_bucket(value: int | None) -> str:
    if value is None:
        return "unknown"
    if value < 60:
        return "lt_1m"
    if value < 300:
        return "lt_5m"
    if value < 900:
        return "lt_15m"
    if value < 3600:
        return "lt_1h"
    return "gte_1h"


def _compact_fixity_result_metadata(row: dict[str, object], *, row_index: int) -> dict[str, object]:
    sample_reasons = row.get("sample_reasons")
    if not isinstance(sample_reasons, list):
        sample_reasons = []
    return {
        "profile": "artifact-storage-payload-fixity-result-ledger-row-v1",
        "row_index": row_index,
        "payload_digest_prefix": _ledger_text(row.get("payload_digest_prefix"), max_length=64),
        "sample_reasons": [reason for reason in sample_reasons if isinstance(reason, str)][:8],
        "sample_score_bucket": _ledger_text(row.get("sample_score_bucket"), max_length=32),
        "verification_status": _ledger_text(row.get("verification_status"), max_length=32, default="unknown"),
        "error_kind": _ledger_text(row.get("error_kind"), max_length=120),
    }


def artifact_storage_deletion_plan(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
    limit: int = 100,
    min_age_seconds: int = 0,
    now: datetime | None = None,
) -> dict[str, object]:
    if min_age_seconds < 0:
        raise ValueError("min_age_seconds must be non-negative")
    storage = storage or _build_storage()
    referenced_keys = _referenced_artifact_storage_keys(db)
    stored_keys = _stored_artifact_keys(storage, prefix=prefix)
    orphan_keys = [key for key in stored_keys if key not in referenced_keys]
    retention_blocked_keys: list[str] = []
    if min_age_seconds > 0:
        created_at_by_key = _artifact_created_at_by_storage_key(db)
        eligible_orphan_keys, retention_blocked_keys = _filter_orphans_by_min_age(
            orphan_keys,
            created_at_by_key=created_at_by_key,
            min_age_seconds=min_age_seconds,
            now=now or datetime.now(timezone.utc),
        )
    else:
        eligible_orphan_keys = orphan_keys
    candidate_delete_keys = _apply_limit(eligible_orphan_keys, limit)
    blocked_referenced_keys = [key for key in stored_keys if key in referenced_keys]
    bounded_blocked_referenced_keys = _apply_limit(blocked_referenced_keys, limit)
    result: dict[str, object] = {
        "profile": "content-addressed-artifact-deletion-plan-v1",
        "mode": "dry_run",
        "storage_backend": type(storage).__name__,
        "prefix": prefix,
        "referenced_count": len(referenced_keys),
        "stored_count": len(stored_keys),
        "orphan_count": len(orphan_keys),
        "candidate_delete_count": len(candidate_delete_keys),
        "candidate_delete_key_limit": limit,
        "candidate_delete_key_count": len(candidate_delete_keys),
        "candidate_delete_key_truncated": len(candidate_delete_keys) < len(eligible_orphan_keys),
        "candidate_delete_keys": candidate_delete_keys,
        "blocked_referenced_count": len(blocked_referenced_keys),
        "blocked_referenced_key_limit": limit,
        "blocked_referenced_key_count": len(bounded_blocked_referenced_keys),
        "blocked_referenced_key_truncated": len(bounded_blocked_referenced_keys) < len(blocked_referenced_keys),
        "blocked_referenced_keys": bounded_blocked_referenced_keys,
        "truncated": len(candidate_delete_keys) < len(eligible_orphan_keys),
        "limitations": [
            "metadata_only",
            "payload_bytes_not_read",
            "dry_run_only",
            "not_retention_policy",
            "not_object_lock_verification",
        ],
    }
    if min_age_seconds > 0:
        bounded_retention_blocked_keys = _apply_limit(retention_blocked_keys, limit)
        result["minimum_age_seconds"] = min_age_seconds
        result["retention_evidence"] = "artifact_created_at"
        result["blocked_retention_count"] = len(retention_blocked_keys)
        result["blocked_retention_key_limit"] = limit
        result["blocked_retention_key_count"] = len(bounded_retention_blocked_keys)
        result["blocked_retention_key_truncated"] = len(bounded_retention_blocked_keys) < len(retention_blocked_keys)
        result["blocked_retention_keys"] = bounded_retention_blocked_keys
    result.update(
        _deletion_plan_identity(
            prefix=prefix,
            limit=limit,
            min_age_seconds=min_age_seconds,
            candidate_delete_keys=candidate_delete_keys,
            blocked_referenced_keys=_apply_limit(blocked_referenced_keys, limit),
            blocked_retention_keys=_apply_limit(retention_blocked_keys, limit),
            truncated=bool(result["truncated"]),
        )
    )
    return result


def artifact_storage_deletion_plan_page(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
    limit: int = 100,
    cursor: str | None = None,
    min_age_seconds: int = 0,
    now: datetime | None = None,
) -> dict[str, object]:
    if limit <= 0:
        raise ValueError("limit must be positive")
    if min_age_seconds < 0:
        raise ValueError("min_age_seconds must be non-negative")
    storage = storage or _build_storage()
    page = _stored_artifact_key_page(storage, prefix=prefix, limit=limit, cursor=cursor)
    stored_keys = list(page["keys"])
    referenced_keys = _referenced_artifact_storage_keys_for_candidates(db, stored_keys)
    orphan_keys = [key for key in stored_keys if key not in referenced_keys]
    retention_blocked_keys: list[str] = []
    if min_age_seconds > 0:
        created_at_by_key = _artifact_created_at_by_storage_key_for_candidates(db, orphan_keys)
        eligible_orphan_keys, retention_blocked_keys = _filter_orphans_by_min_age(
            orphan_keys,
            created_at_by_key=created_at_by_key,
            min_age_seconds=min_age_seconds,
            now=now or datetime.now(timezone.utc),
        )
    else:
        eligible_orphan_keys = orphan_keys
    candidate_delete_keys = list(eligible_orphan_keys)
    blocked_referenced_keys = [key for key in stored_keys if key in referenced_keys]
    result: dict[str, object] = {
        "profile": "content-addressed-artifact-deletion-plan-page-v1",
        "mode": "dry_run_page",
        "storage_backend": type(storage).__name__,
        "prefix": prefix,
        "page_cursor": cursor,
        "page_limit": limit,
        "next_cursor": page["next_cursor"],
        "has_more": page["has_more"],
        "referenced_count": len(referenced_keys),
        "stored_count": len(stored_keys),
        "orphan_count": len(orphan_keys),
        "candidate_delete_count": len(candidate_delete_keys),
        "candidate_delete_key_limit": limit,
        "candidate_delete_key_count": len(candidate_delete_keys),
        "candidate_delete_key_truncated": False,
        "candidate_delete_keys": candidate_delete_keys,
        "blocked_referenced_count": len(blocked_referenced_keys),
        "blocked_referenced_key_limit": limit,
        "blocked_referenced_key_count": len(blocked_referenced_keys),
        "blocked_referenced_key_truncated": False,
        "blocked_referenced_keys": blocked_referenced_keys,
        "truncated": bool(page["has_more"]),
        "limitations": [
            "metadata_only",
            "payload_bytes_not_read",
            "dry_run_only",
            "page_scope_only",
            "not_retention_policy",
            "not_object_lock_verification",
        ],
    }
    if min_age_seconds > 0:
        result["minimum_age_seconds"] = min_age_seconds
        result["retention_evidence"] = "artifact_created_at"
        result["blocked_retention_count"] = len(retention_blocked_keys)
        result["blocked_retention_key_limit"] = limit
        result["blocked_retention_key_count"] = len(retention_blocked_keys)
        result["blocked_retention_key_truncated"] = False
        result["blocked_retention_keys"] = retention_blocked_keys
    result.update(
        _deletion_plan_identity(
            prefix=prefix,
            limit=limit,
            min_age_seconds=min_age_seconds,
            candidate_delete_keys=candidate_delete_keys,
            blocked_referenced_keys=blocked_referenced_keys,
            blocked_retention_keys=retention_blocked_keys,
            truncated=bool(result["truncated"]),
            profile="content-addressed-artifact-deletion-plan-page-v1",
            page_cursor=cursor,
            next_cursor=page["next_cursor"],
        )
    )
    return result


def cleanup_orphan_artifacts(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
    limit: int | None = 100,
    min_age_seconds: int = 0,
    now: datetime | None = None,
    required_approved_plan_id: str | None = None,
) -> dict[str, object]:
    if min_age_seconds < 0:
        raise ValueError("min_age_seconds must be non-negative")
    approval_gate = None
    approval = None
    if required_approved_plan_id is not None:
        approval = _find_latest_artifact_storage_deletion_plan_decision(db, required_approved_plan_id)
        if approval is None:
            raise ValueError("approved deletion plan not found")
        if getattr(approval, "decision", None) != "approved":
            raise ValueError("latest deletion plan decision is not approved")
    storage = storage or _build_storage()
    referenced_keys = _referenced_artifact_storage_keys(db)
    stored_keys = _stored_artifact_keys(storage, prefix=prefix)
    orphan_keys = [key for key in stored_keys if key not in referenced_keys]
    retention_blocked_keys: list[str] = []
    if min_age_seconds > 0:
        created_at_by_key = _artifact_created_at_by_storage_key(db)
        eligible_orphan_keys, retention_blocked_keys = _filter_orphans_by_min_age(
            orphan_keys,
            created_at_by_key=created_at_by_key,
            min_age_seconds=min_age_seconds,
            now=now or datetime.now(timezone.utc),
        )
    else:
        eligible_orphan_keys = orphan_keys
    keys_to_delete = _apply_limit(eligible_orphan_keys, limit)
    blocked_referenced_keys = [key for key in stored_keys if key in referenced_keys]
    current_plan_identity = None
    if approval is not None:
        current_plan_identity = _deletion_plan_identity(
            prefix=prefix,
            limit=limit,
            min_age_seconds=min_age_seconds,
            candidate_delete_keys=keys_to_delete,
            blocked_referenced_keys=_apply_limit(blocked_referenced_keys, limit),
            blocked_retention_keys=_apply_limit(retention_blocked_keys, limit),
            truncated=len(keys_to_delete) < len(eligible_orphan_keys),
        )
        if current_plan_identity["plan_id"] != approval.plan_id or current_plan_identity["plan_digest"] != approval.plan_digest:
            raise ValueError("approved deletion plan digest does not match current deletion plan")
        approval_gate = {
            "status": "approved",
            "plan_id": approval.plan_id,
            "plan_digest": approval.plan_digest,
            "approved_by": approval.approved_by,
            "candidate_set_match": True,
        }
    for key in keys_to_delete:
        storage.delete_key(key)
    audit = _build_audit_report(
        storage=storage,
        prefix=prefix,
        referenced_keys=referenced_keys,
        stored_keys=stored_keys,
        orphan_keys=eligible_orphan_keys,
        limit=limit,
        mode="delete",
    )
    result = audit.as_dict()
    result["orphan_count"] = len(orphan_keys)
    result["deleted_count"] = len(keys_to_delete)
    result["deleted_key_limit"] = limit
    result["deleted_key_count"] = len(keys_to_delete)
    result["deleted_key_truncated"] = len(keys_to_delete) < len(eligible_orphan_keys)
    result["deleted_keys"] = keys_to_delete
    if required_approved_plan_id is not None:
        result["required_approved_plan_id"] = required_approved_plan_id
        result["approval_gate"] = approval_gate
        if current_plan_identity is not None:
            result["current_deletion_plan_id"] = current_plan_identity["plan_id"]
            result["current_deletion_plan_digest"] = current_plan_identity["plan_digest"]
    if min_age_seconds > 0:
        bounded_retention_blocked_keys = _apply_limit(retention_blocked_keys, limit)
        result["minimum_age_seconds"] = min_age_seconds
        result["retention_evidence"] = "artifact_created_at"
        result["blocked_retention_count"] = len(retention_blocked_keys)
        result["blocked_retention_key_limit"] = limit
        result["blocked_retention_key_count"] = len(bounded_retention_blocked_keys)
        result["blocked_retention_key_truncated"] = len(bounded_retention_blocked_keys) < len(retention_blocked_keys)
        result["blocked_retention_keys"] = bounded_retention_blocked_keys
    return result


def cleanup_orphan_artifacts_for_deletion_plan_page(
    db: Session,
    plan: dict[str, object],
    *,
    storage: ArtifactStorage | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    if plan.get("profile") != "content-addressed-artifact-deletion-plan-page-v1":
        raise ValueError("plan must be content-addressed-artifact-deletion-plan-page-v1")
    plan_id = _required_plan_text(plan, "plan_id")
    plan_digest = _required_plan_text(plan, "plan_digest")
    approval = _find_latest_artifact_storage_deletion_plan_decision(db, plan_id)
    if approval is None:
        raise ValueError("approved deletion plan not found")
    if getattr(approval, "decision", None) != "approved":
        raise ValueError("latest deletion plan decision is not approved")
    if getattr(approval, "plan_digest", None) != plan_digest:
        raise ValueError("approved deletion plan digest does not match provided deletion plan page")
    current_plan = artifact_storage_deletion_plan_page(
        db,
        storage=storage,
        prefix=_optional_plan_text(plan, "prefix"),
        limit=_int_plan_value(plan, "page_limit"),
        cursor=_optional_plan_text(plan, "page_cursor"),
        min_age_seconds=_int_plan_value(plan, "minimum_age_seconds", default=0),
        now=now,
    )
    if current_plan["plan_id"] != plan_id or current_plan["plan_digest"] != plan_digest:
        raise ValueError("approved deletion plan digest does not match current deletion plan page")
    storage = storage or _build_storage()
    keys_to_delete = list(current_plan["candidate_delete_keys"])
    for key in keys_to_delete:
        storage.delete_key(str(key))
    return {
        "profile": "content-addressed-artifact-deletion-plan-page-delete-v1",
        "mode": "delete_page",
        "storage_backend": current_plan["storage_backend"],
        "prefix": current_plan["prefix"],
        "page_cursor": current_plan["page_cursor"],
        "page_limit": current_plan["page_limit"],
        "next_cursor": current_plan["next_cursor"],
        "has_more": current_plan["has_more"],
        "orphan_count": current_plan["orphan_count"],
        "deleted_count": len(keys_to_delete),
        "deleted_key_limit": current_plan["page_limit"],
        "deleted_key_count": len(keys_to_delete),
        "deleted_key_truncated": False,
        "deleted_keys": keys_to_delete,
        "blocked_referenced_count": current_plan["blocked_referenced_count"],
        "blocked_referenced_keys": current_plan["blocked_referenced_keys"],
        "current_deletion_plan_id": current_plan["plan_id"],
        "current_deletion_plan_digest": current_plan["plan_digest"],
        "required_approved_plan_id": plan_id,
        "approval_gate": {
            "status": "approved",
            "plan_id": plan_id,
            "plan_digest": plan_digest,
            "approved_by": getattr(approval, "approved_by", None),
            "candidate_set_match": True,
        },
        "limitations": [
            "page_scope_only",
            "metadata_only",
            "payload_bytes_not_read",
            "not_cross_page_snapshot",
            "not_object_lock_verification",
        ],
    }


def approve_artifact_storage_deletion_plan(
    db: Session,
    plan: dict[str, object],
    *,
    approved_by: str,
    approval_note: str | None = None,
    decision: str = "approved",
) -> dict[str, object]:
    reviewer = approved_by.strip()
    if not reviewer:
        raise ValueError("approved_by is required")
    normalized_decision = decision.strip().lower()
    if normalized_decision not in {"approved", "rejected"}:
        raise ValueError("decision must be approved or rejected")
    plan_id = _required_plan_text(plan, "plan_id")
    plan_digest = _required_plan_text(plan, "plan_digest")
    fingerprint = plan.get("plan_fingerprint")
    if not isinstance(fingerprint, dict):
        raise ValueError("plan_fingerprint is required")
    if _is_sqlalchemy_session(db):
        return {
            "profile": "content-addressed-artifact-deletion-approval-v1",
            "plan_id": plan_id,
            "plan_digest": plan_digest,
            "decision": normalized_decision,
            "approved_by": reviewer,
            "candidate_delete_count": _int_plan_value(plan, "candidate_delete_count"),
            "blocked_referenced_count": _int_plan_value(plan, "blocked_referenced_count"),
            "blocked_retention_count": _int_plan_value(plan, "blocked_retention_count", default=0),
            "minimum_age_seconds": _int_plan_value(plan, "minimum_age_seconds", default=0),
            "approval_status": "not_persisted_removed_ledger",
            "ledger_table": None,
            "removed_table": "artifact_storage_deletion_approvals",
            "removed_ledger_table_query": False,
            "execution_policy": {
                "metadata_only": True,
                "approval_ledger_write": False,
                "removed_ledger_table_query": False,
                "not_storage_delete_execution": True,
                "candidate_keys_persisted": False,
            },
            "limitations": [
                "artifact_storage_deletion_approval_ledger_removed",
                "no_persisted_deletion_approval_rows",
                "approval_metadata_only",
                "not_storage_delete_execution",
                "candidate_keys_not_persisted",
            ],
        }
    approval = ArtifactStorageDeletionApproval(
        plan_id=plan_id,
        plan_digest=plan_digest,
        decision=normalized_decision,
        approved_by=reviewer,
        approval_note=approval_note.strip() if isinstance(approval_note, str) and approval_note.strip() else None,
        candidate_delete_count=_int_plan_value(plan, "candidate_delete_count"),
        blocked_referenced_count=_int_plan_value(plan, "blocked_referenced_count"),
        blocked_retention_count=_int_plan_value(plan, "blocked_retention_count", default=0),
        minimum_age_seconds=_int_plan_value(plan, "minimum_age_seconds", default=0),
        plan_fingerprint_json=dict(fingerprint),
    )
    db.add(approval)
    db.commit()
    db.refresh(approval)
    return {
        "profile": "content-addressed-artifact-deletion-approval-v1",
        "plan_id": approval.plan_id,
        "plan_digest": approval.plan_digest,
        "decision": approval.decision,
        "approved_by": approval.approved_by,
        "candidate_delete_count": approval.candidate_delete_count,
        "blocked_referenced_count": approval.blocked_referenced_count,
        "blocked_retention_count": approval.blocked_retention_count,
        "minimum_age_seconds": approval.minimum_age_seconds,
        "limitations": [
            "approval_metadata_only",
            "not_storage_delete_execution",
            "candidate_keys_not_persisted",
        ],
    }


def artifact_storage_deletion_approval_status(
    db: Session,
    *,
    plan_id: str,
    current_plan: dict[str, object] | None = None,
) -> dict[str, object]:
    normalized_plan_id = plan_id.strip()
    if not normalized_plan_id:
        raise ValueError("plan_id is required")
    if _is_sqlalchemy_session(db):
        payload: dict[str, object] = {
            "profile": "content-addressed-artifact-deletion-approval-status-v1",
            "plan_id": normalized_plan_id,
            "decision_count": 0,
            "latest_decision": None,
            "deletion_gate_open": False,
            "approval_status": "skipped_removed_ledger",
            "ledger_table": None,
            "removed_table": "artifact_storage_deletion_approvals",
            "removed_ledger_table_query": False,
            "execution_policy": {
                "metadata_only": True,
                "approval_ledger_query": False,
                "removed_ledger_table_query": False,
                "not_storage_delete_execution": True,
                "payload_bytes_read": False,
            },
            "limitations": [
                "artifact_storage_deletion_approval_ledger_removed",
                "no_persisted_deletion_approval_rows",
                "approval_metadata_only",
                "candidate_keys_not_persisted",
                "not_storage_delete_execution",
                "payload_bytes_not_read",
            ],
        }
        if current_plan is not None:
            current_plan_id = _required_plan_text(current_plan, "plan_id")
            current_plan_digest = _required_plan_text(current_plan, "plan_digest")
            payload["current_plan_id"] = current_plan_id
            payload["current_plan_digest"] = current_plan_digest
            payload["current_plan_id_matches_requested"] = current_plan_id == normalized_plan_id
            payload["current_plan_digest_matches_latest"] = False
            payload["current_plan_ready_for_delete_gate"] = False
        return payload
    decisions = _artifact_storage_deletion_plan_decisions(db, normalized_plan_id)
    latest = (
        max(enumerate(decisions), key=lambda item: _approval_decision_order_key(item[0], item[1]))[1]
        if decisions
        else None
    )
    payload: dict[str, object] = {
        "profile": "content-addressed-artifact-deletion-approval-status-v1",
        "plan_id": normalized_plan_id,
        "decision_count": len(decisions),
        "latest_decision": getattr(latest, "decision", None) if latest is not None else None,
        "deletion_gate_open": bool(latest is not None and getattr(latest, "decision", None) == "approved"),
        "limitations": [
            "approval_metadata_only",
            "candidate_keys_not_persisted",
            "not_storage_delete_execution",
            "payload_bytes_not_read",
        ],
    }
    if latest is not None:
        payload.update(
            {
                "latest_plan_digest": getattr(latest, "plan_digest", None),
                "latest_approved_by": getattr(latest, "approved_by", None),
                "latest_decision_at": _approval_decision_at(latest),
                "candidate_delete_count": getattr(latest, "candidate_delete_count", 0),
                "blocked_referenced_count": getattr(latest, "blocked_referenced_count", 0),
                "blocked_retention_count": getattr(latest, "blocked_retention_count", 0),
                "minimum_age_seconds": getattr(latest, "minimum_age_seconds", 0),
            }
        )
    if current_plan is not None:
        current_plan_id = _required_plan_text(current_plan, "plan_id")
        current_plan_digest = _required_plan_text(current_plan, "plan_digest")
        payload["current_plan_id"] = current_plan_id
        payload["current_plan_digest"] = current_plan_digest
        current_plan_id_matches_requested = current_plan_id == normalized_plan_id
        current_plan_digest_matches_latest = bool(
            latest is not None and current_plan_digest == getattr(latest, "plan_digest", None)
        )
        payload["current_plan_id_matches_requested"] = current_plan_id_matches_requested
        payload["current_plan_digest_matches_latest"] = current_plan_digest_matches_latest
        payload["current_plan_ready_for_delete_gate"] = bool(
            payload["deletion_gate_open"]
            and current_plan_id_matches_requested
            and current_plan_digest_matches_latest
        )
    return payload


def artifact_storage_reference_profile(db: Session, *, limit: int = 100) -> dict[str, object]:
    if limit < 0:
        raise ValueError("limit must be non-negative")
    clusters: dict[str, dict[str, int | set[int]]] = {}
    active_reference_count = 0
    active_reference_bytes = 0
    unknown_size_reference_count = 0
    for kind, model in (("get", GetArtifact), ("post", PostArtifact)):
        for row in _active_artifact_rows(db, model):
            if getattr(row, "is_deleted", False) is True:
                continue
            storage_path = getattr(row, "storage_path", None)
            if not isinstance(storage_path, str) or not storage_path.strip():
                continue
            key = storage_path.strip()
            size_bytes = _positive_int_or_none(getattr(row, "size_bytes", None))
            cluster = clusters.setdefault(key, _empty_reference_cluster())
            cluster[kind] = int(cluster[kind]) + 1
            if size_bytes is None:
                cluster["unknown_size"] = int(cluster["unknown_size"]) + 1
                unknown_size_reference_count += 1
            else:
                cluster[f"{kind}_bytes"] = int(cluster[f"{kind}_bytes"]) + size_bytes
                cluster["active_bytes"] = int(cluster["active_bytes"]) + size_bytes
                active_reference_bytes += size_bytes
                sizes = cluster["distinct_sizes"]
                if isinstance(sizes, set):
                    sizes.add(size_bytes)
            active_reference_count += 1
    pending_response_reference_count = 0
    for row in _pending_response_body_rows(db):
        storage_path = getattr(row, "body_storage_path", None)
        if not isinstance(storage_path, str) or not storage_path.strip():
            continue
        key = storage_path.strip()
        size_bytes = _positive_int_or_none(getattr(row, "body_compressed_size", None))
        cluster = clusters.setdefault(key, _empty_reference_cluster())
        cluster["pending_response"] = int(cluster["pending_response"]) + 1
        if size_bytes is None:
            cluster["unknown_size"] = int(cluster["unknown_size"]) + 1
            unknown_size_reference_count += 1
        else:
            cluster["pending_response_bytes"] = int(cluster["pending_response_bytes"]) + size_bytes
            cluster["active_bytes"] = int(cluster["active_bytes"]) + size_bytes
            active_reference_bytes += size_bytes
            sizes = cluster["distinct_sizes"]
            if isinstance(sizes, set):
                sizes.add(size_bytes)
        pending_response_reference_count += 1
        active_reference_count += 1
    top_referenced_keys = [
        {
            "storage_key": key,
            "active_reference_count": int(counts["get"]) + int(counts["post"]) + int(counts["pending_response"]),
            "get_reference_count": counts["get"],
            "post_reference_count": counts["post"],
            "pending_response_reference_count": counts["pending_response"],
            "active_reference_bytes": counts["active_bytes"],
            "referenced_storage_bytes": _distinct_storage_bytes(counts),
            "get_reference_bytes": counts["get_bytes"],
            "post_reference_bytes": counts["post_bytes"],
            "pending_response_reference_bytes": counts["pending_response_bytes"],
            "unknown_size_reference_count": counts["unknown_size"],
        }
        for key, counts in clusters.items()
    ]
    top_referenced_keys.sort(
        key=lambda item: (-int(item["active_reference_count"]), str(item["storage_key"]))
    )
    bounded_top_referenced_keys = top_referenced_keys[:limit]
    return {
        "profile": "content-addressed-artifact-reference-profile-v1",
        "active_reference_count": active_reference_count,
        "pending_response_reference_count": pending_response_reference_count,
        "active_reference_bytes": active_reference_bytes,
        "distinct_referenced_storage_bytes": sum(_distinct_storage_bytes(counts) for counts in clusters.values()),
        "unknown_size_reference_count": unknown_size_reference_count,
        "distinct_storage_key_count": len(clusters),
        "multi_reference_key_count": sum(
            1
            for counts in clusters.values()
            if int(counts["get"]) + int(counts["post"]) + int(counts["pending_response"]) > 1
        ),
        "top_referenced_key_limit": limit,
        "top_referenced_key_count": len(bounded_top_referenced_keys),
        "top_referenced_key_truncated": len(top_referenced_keys) > limit,
        "top_referenced_keys": bounded_top_referenced_keys,
        "limitations": [
            "metadata_only",
            "payload_bytes_not_read",
            "not_reference_count_gc",
            "soft_deleted_rows_excluded_from_active_references",
            "top_referenced_keys_bounded",
        ],
    }


def artifact_storage_cost_observation_profile(
    db: Session,
    *,
    limit: int = 100,
    storage_price_usd_per_gib_month: float | None = None,
    request_price_usd_per_million_operations: float | None = None,
    inventory_scan_price_usd_per_million_objects: float | None = None,
    fixity_read_price_usd_per_gib: float | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 0:
        raise ValueError("limit must be non-negative")
    storage_price_usd_per_gib_month = _optional_non_negative_float(
        storage_price_usd_per_gib_month,
        field_name="storage_price_usd_per_gib_month",
    )
    request_price_usd_per_million_operations = _optional_non_negative_float(
        request_price_usd_per_million_operations,
        field_name="request_price_usd_per_million_operations",
    )
    inventory_scan_price_usd_per_million_objects = _optional_non_negative_float(
        inventory_scan_price_usd_per_million_objects,
        field_name="inventory_scan_price_usd_per_million_objects",
    )
    fixity_read_price_usd_per_gib = _optional_non_negative_float(
        fixity_read_price_usd_per_gib,
        field_name="fixity_read_price_usd_per_gib",
    )

    reference_profile = artifact_storage_reference_profile(db, limit=0)
    generated_payload_rows = _generated_site_crawler_payload_rows(db)
    removed_cost_observation_ledgers: list[str] = []
    if _is_sqlalchemy_session(db):
        fixity_work_rows = []
        fixity_result_rows = []
        inventory_run_rows = []
        removed_cost_observation_ledgers = [
            "artifact_storage_fixity_work_items",
            "artifact_storage_fixity_results",
            "artifact_storage_inventory_manifest_runs",
        ]
    else:
        fixity_work_rows = db.query(ArtifactStorageFixityWorkItem).all()
        fixity_result_rows = db.query(ArtifactStorageFixityResult).all()
        inventory_run_rows = db.query(ArtifactStorageInventoryManifestRun).all()

    generated_decision_counts: dict[str, int] = {}
    generated_stored_key_count = 0
    generated_stored_bytes = 0
    generated_avoided_bytes = 0
    generated_unknown_size_count = 0
    generated_distinct_storage_keys: set[str] = set()
    for row in generated_payload_rows:
        decision = _ledger_text(getattr(row, "storage_decision", None), max_length=32, default="unknown") or "unknown"
        _increment_count(generated_decision_counts, decision)
        size_bytes = _positive_int_or_none(getattr(row, "payload_size_bytes", None))
        storage_key = getattr(row, "payload_storage_key", None)
        has_storage_key = isinstance(storage_key, str) and bool(storage_key.strip())
        if decision == "stored" and has_storage_key:
            generated_stored_key_count += 1
            generated_distinct_storage_keys.add(storage_key.strip())
            if size_bytes is None:
                generated_unknown_size_count += 1
            else:
                generated_stored_bytes += size_bytes
        elif decision in {"skipped", "rejected"}:
            if size_bytes is not None:
                generated_avoided_bytes += size_bytes
            else:
                generated_unknown_size_count += 1

    fixity_work_status_counts: dict[str, int] = {}
    fixity_work_attempt_count_total = 0
    for row in fixity_work_rows:
        status = _ledger_text(getattr(row, "status", None), max_length=32, default="unknown") or "unknown"
        _increment_count(fixity_work_status_counts, status)
        fixity_work_attempt_count_total += _ledger_int(getattr(row, "attempt_count", None), default=0) or 0

    fixity_result_status_counts: dict[str, int] = {}
    fixity_result_error_kind_counts: dict[str, int] = {}
    fixity_payload_bytes_read_total = 0
    for row in fixity_result_rows:
        status = _ledger_text(getattr(row, "verification_status", None), max_length=32, default="unknown") or "unknown"
        _increment_count(fixity_result_status_counts, status)
        error_kind = _ledger_text(getattr(row, "error_kind", None), max_length=80)
        if error_kind is not None:
            _increment_count(fixity_result_error_kind_counts, error_kind)
        fixity_payload_bytes_read_total += _ledger_int(getattr(row, "bytes_read", None), default=0) or 0

    inventory_ingest_status_counts: dict[str, int] = {}
    inventory_manifest_bytes_read_total = 0
    inventory_row_scan_count_total = 0
    inventory_object_count_total = 0
    inventory_object_size_bytes_total = 0
    for row in inventory_run_rows:
        status = _ledger_text(getattr(row, "ingest_status", None), max_length=32, default="unknown") or "unknown"
        _increment_count(inventory_ingest_status_counts, status)
        inventory_manifest_bytes_read_total += _ledger_int(getattr(row, "manifest_bytes_read", None), default=0) or 0
        inventory_row_scan_count_total += _ledger_int(getattr(row, "manifest_row_scan_count", None), default=0) or 0
        inventory_object_count_total += _ledger_int(getattr(row, "inventory_object_count", None), default=0) or 0
        summary = getattr(row, "manifest_summary_json", None)
        if isinstance(summary, dict):
            inventory_object_size_bytes_total += (
                _ledger_int(summary.get("inventory_object_size_bytes_total"), default=0) or 0
            )

    active_artifact_bytes = _ledger_int(reference_profile.get("distinct_referenced_storage_bytes"), default=0) or 0
    observed_storage_bytes_total = active_artifact_bytes + generated_stored_bytes
    observed_object_count_total = (
        (_ledger_int(reference_profile.get("distinct_storage_key_count"), default=0) or 0)
        + len(generated_distinct_storage_keys)
    )
    price_estimate_summary = _artifact_storage_price_estimate_summary(
        observed_storage_bytes_total=observed_storage_bytes_total,
        observed_object_count_total=observed_object_count_total,
        fixity_work_attempt_count_total=fixity_work_attempt_count_total,
        fixity_result_count=len(fixity_result_rows),
        fixity_payload_bytes_read_total=fixity_payload_bytes_read_total,
        inventory_row_scan_count_total=inventory_row_scan_count_total,
        inventory_object_count_total=inventory_object_count_total,
        storage_price_usd_per_gib_month=storage_price_usd_per_gib_month,
        request_price_usd_per_million_operations=request_price_usd_per_million_operations,
        inventory_scan_price_usd_per_million_objects=inventory_scan_price_usd_per_million_objects,
        fixity_read_price_usd_per_gib=fixity_read_price_usd_per_gib,
    )
    return {
        "profile": "artifact-storage-cost-observation-profile-v1",
        "source": "artifact_payload_metadata_generated_payload_ledger_fixity_and_inventory_ledgers",
        "limit": limit,
        "storage_observation_summary": {
            "active_artifact_reference_count": reference_profile.get("active_reference_count", 0),
            "active_artifact_reference_bytes": reference_profile.get("active_reference_bytes", 0),
            "distinct_artifact_storage_key_count": reference_profile.get("distinct_storage_key_count", 0),
            "distinct_artifact_storage_bytes": active_artifact_bytes,
            "generated_payload_row_count": len(generated_payload_rows),
            "generated_payload_stored_row_count": generated_stored_key_count,
            "generated_payload_distinct_storage_key_count": len(generated_distinct_storage_keys),
            "generated_payload_stored_bytes": generated_stored_bytes,
            "generated_payload_avoided_bytes": generated_avoided_bytes,
            "generated_payload_unknown_size_count": generated_unknown_size_count,
            "observed_storage_object_count_total": observed_object_count_total,
            "observed_storage_bytes_total": observed_storage_bytes_total,
            "observed_storage_size_bucket": _byte_size_bucket(observed_storage_bytes_total),
        },
        "generated_payload_storage_decision_counts": dict(sorted(generated_decision_counts.items())),
        "fixity_observation_summary": {
            "fixity_work_item_count": len(fixity_work_rows),
            "fixity_work_attempt_count_total": fixity_work_attempt_count_total,
            "fixity_result_count": len(fixity_result_rows),
            "fixity_payload_bytes_read_total": fixity_payload_bytes_read_total,
            "fixity_payload_bytes_read_bucket": _byte_size_bucket(fixity_payload_bytes_read_total),
        },
        "fixity_work_item_status_counts": dict(sorted(fixity_work_status_counts.items())),
        "fixity_result_status_counts": dict(sorted(fixity_result_status_counts.items())),
        "fixity_result_error_kind_counts": dict(sorted(fixity_result_error_kind_counts.items())),
        "inventory_observation_summary": {
            "inventory_manifest_run_count": len(inventory_run_rows),
            "inventory_manifest_bytes_read_total": inventory_manifest_bytes_read_total,
            "inventory_row_scan_count_total": inventory_row_scan_count_total,
            "inventory_object_count_total": inventory_object_count_total,
            "inventory_object_size_bytes_total": inventory_object_size_bytes_total,
            "inventory_object_size_bucket": _byte_size_bucket(inventory_object_size_bytes_total),
        },
        "inventory_ingest_status_counts": dict(sorted(inventory_ingest_status_counts.items())),
        "price_estimate_summary": price_estimate_summary,
        "execution_policy": {
            "metadata_only": True,
            "payload_bytes_read": False,
            "storage_listing_read": False,
            "inventory_manifest_read": False,
            "fixity_result_ledger_query": not bool(removed_cost_observation_ledgers),
            "inventory_manifest_ledger_query": not bool(removed_cost_observation_ledgers),
            "removed_ledger_table_query": False if removed_cost_observation_ledgers else None,
            "delete_execution": False,
            "repair_execution": False,
            "object_lock_verified": False,
            "raw_storage_keys_returned": False,
        },
        "limitations": [
            "metadata_only_storage_cost_observation_profile",
            "uses_existing_metadata_and_compact_ledgers",
            *(
                [
                    "artifact_storage_fixity_work_item_ledger_removed",
                    "artifact_storage_fixity_result_ledger_removed",
                    "artifact_storage_inventory_manifest_run_ledger_removed",
                    "fixity_and_inventory_cost_observation_ledgers_skipped",
                ]
                if removed_cost_observation_ledgers
                else []
            ),
            "not_authoritative_cloud_billing",
            "not_storage_provider_invoice",
            "not_live_storage_listing",
            "not_inventory_manifest_reader",
            "payload_bytes_not_read",
            "raw_storage_keys_not_returned",
            "artifact_paths_not_returned",
            "not_delete_execution",
            "not_repair_execution",
        ],
        **(
            {
                "removed_ledger_tables": removed_cost_observation_ledgers,
                "removed_ledger_status": "skipped_removed_ledgers",
                "removed_ledger_table_query": False,
            }
            if removed_cost_observation_ledgers
            else {}
        ),
    }


def record_artifact_storage_price_version(
    db: Session,
    *,
    provider: str,
    storage_backend: str,
    storage_class: str,
    price_version: str,
    storage_price_usd_per_gib_month: float,
    request_price_usd_per_million_operations: float,
    inventory_scan_price_usd_per_million_objects: float,
    fixity_read_price_usd_per_gib: float,
    currency: str = "USD",
    region: str | None = None,
    effective_from: datetime | str | None = None,
    effective_to: datetime | str | None = None,
    source: str | None = None,
    status: str = "active",
) -> dict[str, object]:
    provider_value = _required_compact_text(provider, field_name="provider", max_length=64).lower()
    backend_value = _required_compact_text(storage_backend, field_name="storage_backend", max_length=64).lower()
    storage_class_value = _required_compact_text(storage_class, field_name="storage_class", max_length=64).lower()
    price_version_value = _required_compact_text(price_version, field_name="price_version", max_length=64)
    currency_value = _required_compact_text(currency, field_name="currency", max_length=8).upper()
    region_value = _optional_compact_text(region, max_length=64)
    status_value = _required_compact_text(status, field_name="status", max_length=32).lower()
    source_value = _optional_compact_text(source, max_length=120)
    effective_from_value = _optional_iso_datetime(effective_from, field_name="effective_from")
    effective_to_value = _optional_iso_datetime(effective_to, field_name="effective_to")
    if effective_from_value is not None and effective_to_value is not None and effective_to_value <= effective_from_value:
        raise ValueError("effective_to must be after effective_from")
    storage_price = _required_non_negative_float(
        storage_price_usd_per_gib_month,
        field_name="storage_price_usd_per_gib_month",
    )
    request_price = _required_non_negative_float(
        request_price_usd_per_million_operations,
        field_name="request_price_usd_per_million_operations",
    )
    inventory_price = _required_non_negative_float(
        inventory_scan_price_usd_per_million_objects,
        field_name="inventory_scan_price_usd_per_million_objects",
    )
    fixity_read_price = _required_non_negative_float(
        fixity_read_price_usd_per_gib,
        field_name="fixity_read_price_usd_per_gib",
    )
    price_version_key = _artifact_storage_price_version_key(
        provider=provider_value,
        storage_backend=backend_value,
        storage_class=storage_class_value,
        region=region_value,
        price_version=price_version_value,
        currency=currency_value,
        storage_price_usd_per_gib_month=storage_price,
        request_price_usd_per_million_operations=request_price,
        inventory_scan_price_usd_per_million_objects=inventory_price,
        fixity_read_price_usd_per_gib=fixity_read_price,
        effective_from=effective_from_value,
        effective_to=effective_to_value,
    )
    if _is_sqlalchemy_session(db):
        row = ArtifactStoragePriceVersion(
            price_version_key=price_version_key,
            provider=provider_value,
            storage_backend=backend_value,
            storage_class=storage_class_value,
            region=region_value,
            price_version=price_version_value,
            currency=currency_value,
            storage_price_usd_per_gib_month=storage_price,
            request_price_usd_per_million_operations=request_price,
            inventory_scan_price_usd_per_million_objects=inventory_price,
            fixity_read_price_usd_per_gib=fixity_read_price,
            effective_from=effective_from_value,
            effective_to=effective_to_value,
            status=status_value,
            source=source_value,
            price_json={
                "profile": "artifact-storage-price-version-entry-v1",
                "operator_recorded": True,
                "provider_billing_reconciled": False,
                "provider_invoice_line_item_ingest": False,
                "raw_storage_keys_returned": False,
            },
        )
        return {
            "profile": "artifact-storage-price-version-record-v1",
            "record_status": "not_persisted_removed_ledger",
            "price_version": _serialize_artifact_storage_price_version(row),
            "ledger_table": None,
            "removed_table": "artifact_storage_price_versions",
            "removed_ledger_table_query": False,
            "raw_storage_keys_returned": False,
            "provider_invoice_line_items_returned": False,
            "execution_policy": {
                "metadata_only": True,
                "price_version_ledger_write": False,
                "removed_ledger_table_query": False,
                "provider_invoice_line_items_returned": False,
                "raw_storage_keys_returned": False,
            },
            "limitations": [
                "artifact_storage_price_version_table_removed",
                "no_persisted_price_version_rows",
                "operator_recorded_storage_price_versions",
                "not_automatic_provider_price_sync",
                "not_provider_billing_reconciliation",
                "not_cost_allocation_ledger",
            ],
        }
    existing = (
        db.query(ArtifactStoragePriceVersion)
        .filter(ArtifactStoragePriceVersion.price_version_key == price_version_key)
        .one_or_none()
    )
    if existing is not None:
        return {
            "profile": "artifact-storage-price-version-record-v1",
            "record_status": "existing",
            "price_version": _serialize_artifact_storage_price_version(existing),
            "raw_storage_keys_returned": False,
            "provider_invoice_line_items_returned": False,
        }
    row = ArtifactStoragePriceVersion(
        price_version_key=price_version_key,
        provider=provider_value,
        storage_backend=backend_value,
        storage_class=storage_class_value,
        region=region_value,
        price_version=price_version_value,
        currency=currency_value,
        storage_price_usd_per_gib_month=storage_price,
        request_price_usd_per_million_operations=request_price,
        inventory_scan_price_usd_per_million_objects=inventory_price,
        fixity_read_price_usd_per_gib=fixity_read_price,
        effective_from=effective_from_value,
        effective_to=effective_to_value,
        status=status_value,
        source=source_value,
        price_json={
            "profile": "artifact-storage-price-version-entry-v1",
            "operator_recorded": True,
            "provider_billing_reconciled": False,
            "provider_invoice_line_item_ingest": False,
            "raw_storage_keys_returned": False,
        },
    )
    db.add(row)
    db.commit()
    return {
        "profile": "artifact-storage-price-version-record-v1",
        "record_status": "inserted",
        "price_version": _serialize_artifact_storage_price_version(row),
        "raw_storage_keys_returned": False,
        "provider_invoice_line_items_returned": False,
    }


def artifact_storage_price_table_profile(
    db: Session,
    *,
    limit: int = 100,
    provider: str | None = None,
    storage_backend: str | None = None,
    storage_class: str | None = None,
    region: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    provider_value = _optional_compact_text(provider, max_length=64)
    backend_value = _optional_compact_text(storage_backend, max_length=64)
    storage_class_value = _optional_compact_text(storage_class, max_length=64)
    region_value = _optional_compact_text(region, max_length=64)
    if _is_sqlalchemy_session(db):
        return {
            "profile": "artifact-storage-price-table-profile-v1",
            "price_source": "operator_supplied_price_inputs",
            "ledger_table": None,
            "removed_table": "artifact_storage_price_versions",
            "ledger_status": "skipped_removed_ledger",
            "removed_ledger_table_query": False,
            "authoritative_price_table": False,
            "provider_filter": provider_value.lower() if provider_value is not None else None,
            "storage_backend_filter": backend_value.lower() if backend_value is not None else None,
            "storage_class_filter": storage_class_value.lower() if storage_class_value is not None else None,
            "region_filter": region_value,
            "price_version_count": 0,
            "active_price_version_count": 0,
            "price_version_limit": limit,
            "price_version_total_count_in_sample": 0,
            "price_version_truncated": False,
            "price_versions": [],
            "raw_storage_keys_returned": False,
            "provider_invoice_line_items_returned": False,
            "execution_policy": {
                "metadata_only": True,
                "price_version_ledger_query": False,
                "removed_ledger_table_query": False,
                "provider_invoice_line_items_returned": False,
                "raw_storage_keys_returned": False,
            },
            "limitations": [
                "artifact_storage_price_version_table_removed",
                "no_persisted_price_version_rows",
                "operator_recorded_storage_price_versions",
                "not_automatic_provider_price_sync",
                "not_provider_billing_reconciliation",
                "not_cost_allocation_ledger",
                "bounded_price_version_sample",
            ],
        }
    query = db.query(ArtifactStoragePriceVersion)
    if provider_value is not None:
        query = query.filter(ArtifactStoragePriceVersion.provider == provider_value.lower())
    if backend_value is not None:
        query = query.filter(ArtifactStoragePriceVersion.storage_backend == backend_value.lower())
    if storage_class_value is not None:
        query = query.filter(ArtifactStoragePriceVersion.storage_class == storage_class_value.lower())
    if region_value is not None:
        query = query.filter(ArtifactStoragePriceVersion.region == region_value)
    rows = query.order_by(ArtifactStoragePriceVersion.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    return {
        "profile": "artifact-storage-price-table-profile-v1",
        "price_source": "artifact_storage_price_versions",
        "authoritative_price_table": True,
        "provider_filter": provider_value.lower() if provider_value is not None else None,
        "storage_backend_filter": backend_value.lower() if backend_value is not None else None,
        "storage_class_filter": storage_class_value.lower() if storage_class_value is not None else None,
        "region_filter": region_value,
        "price_version_count": len(rows),
        "active_price_version_count": sum(1 for row in rows if getattr(row, "status", None) == "active"),
        "price_version_limit": limit,
        "price_version_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "price_version_truncated": truncated,
        "price_versions": [_serialize_artifact_storage_price_version(row) for row in rows],
        "raw_storage_keys_returned": False,
        "provider_invoice_line_items_returned": False,
        "limitations": [
            "operator_recorded_storage_price_versions",
            "not_automatic_provider_price_sync",
            "not_provider_billing_reconciliation",
            "not_cost_allocation_ledger",
            "bounded_price_version_sample",
        ],
    }


def record_artifact_storage_billing_reconciliation(
    db: Session,
    *,
    provider: str,
    storage_backend: str,
    storage_class: str,
    billing_period_start: datetime | str,
    billing_period_end: datetime | str,
    provider_billed_cost: float | None = None,
    currency: str = "USD",
    region: str | None = None,
    source: str | None = None,
    limit: int = 100,
    use_invoice_line_summaries: bool = False,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    provider_value = _required_compact_text(provider, field_name="provider", max_length=64).lower()
    backend_value = _required_compact_text(storage_backend, field_name="storage_backend", max_length=64).lower()
    storage_class_value = _required_compact_text(storage_class, field_name="storage_class", max_length=64).lower()
    currency_value = _required_compact_text(currency, field_name="currency", max_length=8).upper()
    region_value = _optional_compact_text(region, max_length=64)
    source_value = _optional_compact_text(source, max_length=120)
    period_start = _required_iso_datetime(billing_period_start, field_name="billing_period_start")
    period_end = _required_iso_datetime(billing_period_end, field_name="billing_period_end")
    if period_end <= period_start:
        raise ValueError("billing_period_end must be after billing_period_start")
    if _is_sqlalchemy_session(db):
        billed_cost = None
        billed_cost_source = "artifact_storage_invoice_line_summaries"
        if not use_invoice_line_summaries:
            billed_cost = _required_non_negative_float(provider_billed_cost, field_name="provider_billed_cost")
            billed_cost_source = "operator_provider_billed_cost"
        reconciliation_key = _artifact_storage_billing_reconciliation_key(
            provider=provider_value,
            storage_backend=backend_value,
            storage_class=storage_class_value,
            region=region_value,
            currency=currency_value,
            billing_period_start=period_start,
            billing_period_end=period_end,
            provider_billed_cost=billed_cost or 0.0,
            ledger_estimated_cost=0.0,
            price_version_counts={},
            observed_storage_bytes_total=0,
            observed_request_operation_count=0,
            observed_inventory_scan_object_count=0,
            observed_fixity_read_bytes_total=0,
        )
        reconciliation = {
            "reconciliation_key_hash_prefix": hashlib.sha256(reconciliation_key.encode("utf-8")).hexdigest()[:16],
            "provider": provider_value,
            "storage_backend": backend_value,
            "storage_class": storage_class_value,
            "region": region_value,
            "currency": currency_value,
            "billing_period_start": period_start.isoformat(),
            "billing_period_end": period_end.isoformat(),
            "provider_billed_cost": billed_cost,
            "ledger_estimated_cost": None,
            "cost_delta": None,
            "cost_delta_ratio": None,
            "price_version_count": 0,
            "missing_price_count": 1,
            "observed_storage_bytes_total": 0,
            "observed_request_operation_count": 0,
            "observed_inventory_scan_object_count": 0,
            "observed_fixity_read_bytes_total": 0,
            "reconciliation_status": "skipped_removed_ledger",
            "source": source_value,
            "price_version_counts": {},
            "provider_billed_cost_source": billed_cost_source,
            "invoice_line_summary_count": 0,
            "invoice_line_summary_billed_cost_total": 0.0,
            "provider_invoice_line_items_returned": False,
            "raw_storage_keys_returned": False,
        }
        return {
            "profile": "artifact-storage-billing-reconciliation-record-v1",
            "record_status": "not_persisted_removed_ledger",
            "reconciliation": reconciliation,
            "ledger_table": None,
            "removed_table": "artifact_storage_billing_reconciliations",
            "removed_ledger_table_query": False,
            "removed_price_table": "artifact_storage_price_versions",
            "removed_invoice_line_summary_table": "artifact_storage_invoice_line_summaries",
            "provider_invoice_line_items_returned": False,
            "raw_storage_keys_returned": False,
            "execution_policy": {
                "metadata_only": True,
                "billing_reconciliation_ledger_write": False,
                "removed_ledger_table_query": False,
                "removed_price_table_query": False,
                "removed_invoice_line_summary_table_query": False,
                "cost_observation_query": False,
                "cost_allocation_ledger_write": False,
                "provider_invoice_line_items_returned": False,
                "raw_storage_keys_returned": False,
            },
            "limitations": [
                "artifact_storage_billing_reconciliation_ledger_removed",
                "artifact_storage_price_version_table_removed",
                "artifact_storage_invoice_line_summary_table_removed",
                "no_persisted_billing_reconciliation_rows",
                "provider_billing_summary_only",
                "metadata_observation_cost_estimate_skipped_removed_ledgers",
                "not_cost_allocation_ledger",
                "raw_storage_keys_not_returned",
            ],
        }
    invoice_summary = None
    if use_invoice_line_summaries:
        invoice_summary = _artifact_storage_invoice_line_summary_totals(
            db,
            provider=provider_value,
            storage_backend=backend_value,
            storage_class=storage_class_value,
            region=region_value,
            period_start=period_start,
            period_end=period_end,
            limit=limit,
        )
        if invoice_summary["invoice_line_summary_count"] < 1:
            raise ValueError("no matching artifact storage invoice line summaries found")
        billed_cost = float(invoice_summary["billed_cost_total"])
        billed_cost_source = "artifact_storage_invoice_line_summaries"
    else:
        billed_cost = _required_non_negative_float(provider_billed_cost, field_name="provider_billed_cost")
        billed_cost_source = "operator_provider_billed_cost"

    price_rows = _artifact_storage_price_rows_for_reconciliation(
        db,
        provider=provider_value,
        storage_backend=backend_value,
        storage_class=storage_class_value,
        region=region_value,
        period_start=period_start,
        limit=limit,
    )
    selected_price = price_rows[0] if price_rows else None
    observation = artifact_storage_cost_observation_profile(
        db,
        limit=0,
        storage_price_usd_per_gib_month=(
            float(selected_price.storage_price_usd_per_gib_month) if selected_price is not None else None
        ),
        request_price_usd_per_million_operations=(
            float(selected_price.request_price_usd_per_million_operations) if selected_price is not None else None
        ),
        inventory_scan_price_usd_per_million_objects=(
            float(selected_price.inventory_scan_price_usd_per_million_objects) if selected_price is not None else None
        ),
        fixity_read_price_usd_per_gib=(
            float(selected_price.fixity_read_price_usd_per_gib) if selected_price is not None else None
        ),
    )
    price_estimate = observation.get("price_estimate_summary") if isinstance(observation, dict) else {}
    if not isinstance(price_estimate, dict):
        price_estimate = {}
    storage_summary = observation.get("storage_observation_summary") if isinstance(observation, dict) else {}
    fixity_summary = observation.get("fixity_observation_summary") if isinstance(observation, dict) else {}
    inventory_summary = observation.get("inventory_observation_summary") if isinstance(observation, dict) else {}
    if not isinstance(storage_summary, dict):
        storage_summary = {}
    if not isinstance(fixity_summary, dict):
        fixity_summary = {}
    if not isinstance(inventory_summary, dict):
        inventory_summary = {}
    estimated_cost = float(price_estimate.get("estimated_total_cost_usd") or 0.0)
    cost_delta = _round_cost(billed_cost - estimated_cost)
    cost_delta_ratio = _round_cost(cost_delta / billed_cost) if billed_cost > 0 else None
    missing_price_count = 0 if selected_price is not None else 1
    reconciliation_status = "missing_price" if missing_price_count else ("matched" if abs(cost_delta) < 0.000001 else "delta_observed")
    observed_storage_bytes = _ledger_int(storage_summary.get("observed_storage_bytes_total"), default=0) or 0
    observed_request_operations = int(price_estimate.get("estimated_request_operation_count") or 0)
    observed_inventory_objects = _ledger_int(inventory_summary.get("inventory_object_count_total"), default=0) or 0
    observed_fixity_read_bytes = _ledger_int(fixity_summary.get("fixity_payload_bytes_read_total"), default=0) or 0
    price_version_counts: dict[str, int] = {}
    for row in price_rows:
        version = _ledger_text(getattr(row, "price_version", None), max_length=64, default="unknown") or "unknown"
        _increment_count(price_version_counts, version)
    reconciliation_key = _artifact_storage_billing_reconciliation_key(
        provider=provider_value,
        storage_backend=backend_value,
        storage_class=storage_class_value,
        region=region_value,
        currency=currency_value,
        billing_period_start=period_start,
        billing_period_end=period_end,
        provider_billed_cost=billed_cost,
        ledger_estimated_cost=estimated_cost,
        price_version_counts=price_version_counts,
        observed_storage_bytes_total=observed_storage_bytes,
        observed_request_operation_count=observed_request_operations,
        observed_inventory_scan_object_count=observed_inventory_objects,
        observed_fixity_read_bytes_total=observed_fixity_read_bytes,
    )
    compact_reconciliation = {
        "profile": "artifact-storage-billing-reconciliation-compact-v1",
        "price_source": "artifact_storage_price_versions",
        "observation_source": observation.get("source") if isinstance(observation, dict) else None,
        "price_version_counts": dict(sorted(price_version_counts.items())),
        "price_version_hash_prefix": (
            _serialize_artifact_storage_price_version(selected_price).get("price_version_key_hash_prefix")
            if selected_price is not None
            else None
        ),
        "provider_billing_summary_only": True,
        "provider_billed_cost_source": billed_cost_source,
        "invoice_line_summary_count": (
            invoice_summary["invoice_line_summary_count"] if isinstance(invoice_summary, dict) else 0
        ),
        "invoice_line_summary_billed_cost_total": (
            invoice_summary["billed_cost_total"] if isinstance(invoice_summary, dict) else 0.0
        ),
        "provider_invoice_line_summary_ingest": bool(use_invoice_line_summaries),
        "provider_invoice_line_item_ingest": bool(use_invoice_line_summaries),
        "raw_provider_invoice_archive": False,
        "raw_storage_keys_returned": False,
        "cost_allocation_ledger_write": False,
    }
    existing = (
        db.query(ArtifactStorageBillingReconciliation)
        .filter(ArtifactStorageBillingReconciliation.reconciliation_key == reconciliation_key)
        .one_or_none()
    )
    if existing is not None:
        return {
            "profile": "artifact-storage-billing-reconciliation-record-v1",
            "record_status": "existing",
            "reconciliation": _serialize_artifact_storage_billing_reconciliation(existing),
            "provider_invoice_line_items_returned": False,
            "raw_storage_keys_returned": False,
        }
    row = ArtifactStorageBillingReconciliation(
        reconciliation_key=reconciliation_key,
        provider=provider_value,
        storage_backend=backend_value,
        storage_class=storage_class_value,
        region=region_value,
        currency=currency_value,
        billing_period_start=period_start,
        billing_period_end=period_end,
        provider_billed_cost=billed_cost,
        ledger_estimated_cost=estimated_cost,
        cost_delta=cost_delta,
        cost_delta_ratio=cost_delta_ratio,
        price_version_count=len(price_rows),
        missing_price_count=missing_price_count,
        observed_storage_bytes_total=observed_storage_bytes,
        observed_request_operation_count=observed_request_operations,
        observed_inventory_scan_object_count=observed_inventory_objects,
        observed_fixity_read_bytes_total=observed_fixity_read_bytes,
        reconciliation_status=reconciliation_status,
        source=source_value,
        reconciliation_json=compact_reconciliation,
    )
    db.add(row)
    db.commit()
    return {
        "profile": "artifact-storage-billing-reconciliation-record-v1",
        "record_status": "inserted",
        "reconciliation": _serialize_artifact_storage_billing_reconciliation(row),
        "provider_invoice_line_items_returned": False,
        "raw_storage_keys_returned": False,
    }


def artifact_storage_billing_reconciliation_profile(
    db: Session,
    *,
    limit: int = 100,
    provider: str | None = None,
    status: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    provider_value = _optional_compact_text(provider, max_length=64)
    status_value = _optional_compact_text(status, max_length=32)
    if _is_sqlalchemy_session(db):
        return {
            "profile": "artifact-storage-billing-reconciliation-profile-v1",
            "reconciliation_source": "artifact_storage_cost_observation_profile",
            "ledger_table": None,
            "removed_table": "artifact_storage_billing_reconciliations",
            "ledger_status": "skipped_removed_ledger",
            "removed_ledger_table_query": False,
            "provider_filter": provider_value.lower() if provider_value is not None else None,
            "status_filter": status_value.lower() if status_value is not None else None,
            "reconciliation_count": 0,
            "reconciliation_limit": limit,
            "reconciliation_total_count_in_sample": 0,
            "reconciliation_truncated": False,
            "reconciliation_status_counts": {"skipped_removed_ledger": 1},
            "provider_counts": {},
            "reconciliations": [],
            "provider_invoice_line_items_returned": False,
            "raw_storage_keys_returned": False,
            "execution_policy": {
                "metadata_only": True,
                "billing_reconciliation_ledger_query": False,
                "removed_ledger_table_query": False,
                "provider_invoice_line_items_returned": False,
                "raw_storage_keys_returned": False,
            },
            "limitations": [
                "artifact_storage_billing_reconciliation_ledger_removed",
                "no_persisted_billing_reconciliation_rows",
                "provider_billing_summary_only",
                "metadata_observation_cost_estimate_only",
                "not_cost_allocation_ledger",
                "bounded_reconciliation_sample",
            ],
        }
    query = db.query(ArtifactStorageBillingReconciliation)
    if provider_value is not None:
        query = query.filter(ArtifactStorageBillingReconciliation.provider == provider_value.lower())
    if status_value is not None:
        query = query.filter(ArtifactStorageBillingReconciliation.reconciliation_status == status_value.lower())
    rows = query.order_by(ArtifactStorageBillingReconciliation.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    status_counts: dict[str, int] = {}
    provider_counts: dict[str, int] = {}
    for row in rows:
        _increment_count(status_counts, getattr(row, "reconciliation_status", "unknown") or "unknown")
        _increment_count(provider_counts, getattr(row, "provider", "unknown") or "unknown")
    return {
        "profile": "artifact-storage-billing-reconciliation-profile-v1",
        "reconciliation_source": "artifact_storage_billing_reconciliations",
        "provider_filter": provider_value.lower() if provider_value is not None else None,
        "status_filter": status_value.lower() if status_value is not None else None,
        "reconciliation_count": len(rows),
        "reconciliation_limit": limit,
        "reconciliation_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "reconciliation_truncated": truncated,
        "reconciliation_status_counts": dict(sorted(status_counts.items())),
        "provider_counts": dict(sorted(provider_counts.items())),
        "reconciliations": [_serialize_artifact_storage_billing_reconciliation(row) for row in rows],
        "provider_invoice_line_items_returned": False,
        "raw_storage_keys_returned": False,
        "limitations": [
            "provider_billing_summary_only",
            "not_provider_invoice_line_item_ingest",
            "metadata_observation_cost_estimate_only",
            "not_cost_allocation_ledger",
            "bounded_reconciliation_sample",
        ],
    }


def record_artifact_storage_invoice_line_summary(
    db: Session,
    *,
    provider: str,
    storage_backend: str,
    storage_class: str,
    billing_period_start: datetime | str,
    billing_period_end: datetime | str,
    invoice_line_kind: str,
    usage_unit: str,
    usage_quantity: float,
    billed_cost: float,
    currency: str = "USD",
    region: str | None = None,
    invoice_source_identifier: str | None = None,
    invoice_line_identifier: str | None = None,
    source: str | None = None,
    line_status: str = "recorded",
) -> dict[str, object]:
    provider_value = _required_compact_text(provider, field_name="provider", max_length=64).lower()
    backend_value = _required_compact_text(storage_backend, field_name="storage_backend", max_length=64).lower()
    storage_class_value = _required_compact_text(storage_class, field_name="storage_class", max_length=64).lower()
    currency_value = _required_compact_text(currency, field_name="currency", max_length=8).upper()
    line_kind_value = _required_compact_text(invoice_line_kind, field_name="invoice_line_kind", max_length=64).lower()
    usage_unit_value = _required_compact_text(usage_unit, field_name="usage_unit", max_length=64).lower()
    line_status_value = _required_compact_text(line_status, field_name="line_status", max_length=32).lower()
    region_value = _optional_compact_text(region, max_length=64)
    source_value = _optional_compact_text(source, max_length=120)
    period_start = _required_iso_datetime(billing_period_start, field_name="billing_period_start")
    period_end = _required_iso_datetime(billing_period_end, field_name="billing_period_end")
    if period_end <= period_start:
        raise ValueError("billing_period_end must be after billing_period_start")
    quantity_value = _required_non_negative_float(usage_quantity, field_name="usage_quantity")
    billed_cost_value = _required_non_negative_float(billed_cost, field_name="billed_cost")
    invoice_source_hash_prefix = _optional_hash_prefix(invoice_source_identifier)
    invoice_line_identifier_hash_prefix = _optional_hash_prefix(invoice_line_identifier)
    invoice_line_key = _artifact_storage_invoice_line_summary_key(
        provider=provider_value,
        storage_backend=backend_value,
        storage_class=storage_class_value,
        region=region_value,
        currency=currency_value,
        billing_period_start=period_start,
        billing_period_end=period_end,
        invoice_line_kind=line_kind_value,
        usage_unit=usage_unit_value,
        usage_quantity=quantity_value,
        billed_cost=billed_cost_value,
        invoice_source_hash_prefix=invoice_source_hash_prefix,
        invoice_line_identifier_hash_prefix=invoice_line_identifier_hash_prefix,
    )
    if _is_sqlalchemy_session(db):
        row = ArtifactStorageInvoiceLineSummary(
            invoice_line_key=invoice_line_key,
            invoice_source_hash_prefix=invoice_source_hash_prefix,
            invoice_line_identifier_hash_prefix=invoice_line_identifier_hash_prefix,
            provider=provider_value,
            storage_backend=backend_value,
            storage_class=storage_class_value,
            region=region_value,
            currency=currency_value,
            billing_period_start=period_start,
            billing_period_end=period_end,
            invoice_line_kind=line_kind_value,
            usage_unit=usage_unit_value,
            usage_quantity=quantity_value,
            billed_cost=billed_cost_value,
            line_status=line_status_value,
            source=source_value,
            invoice_line_json={
                "profile": "artifact-storage-invoice-line-summary-compact-v1",
                "invoice_source_hash_prefix": invoice_source_hash_prefix,
                "invoice_line_identifier_hash_prefix": invoice_line_identifier_hash_prefix,
                "invoice_line_summary_only": True,
                "raw_invoice_line_identifier_returned": False,
                "raw_invoice_source_identifier_returned": False,
                "provider_sku_returned": False,
                "raw_storage_keys_returned": False,
                "artifact_paths_returned": False,
                "raw_urls_returned": False,
            },
        )
        return {
            "profile": "artifact-storage-invoice-line-summary-record-v1",
            "record_status": "not_persisted_removed_ledger",
            "invoice_line_summary": _serialize_artifact_storage_invoice_line_summary(row),
            "ledger_table": None,
            "removed_table": "artifact_storage_invoice_line_summaries",
            "removed_ledger_table_query": False,
            "raw_invoice_line_identifier_returned": False,
            "raw_invoice_source_identifier_returned": False,
            "raw_storage_keys_returned": False,
            "raw_urls_returned": False,
            "execution_policy": {
                "metadata_only": True,
                "invoice_line_summary_ledger_write": False,
                "removed_ledger_table_query": False,
                "raw_invoice_line_identifier_returned": False,
                "raw_invoice_source_identifier_returned": False,
                "raw_storage_keys_returned": False,
                "raw_urls_returned": False,
            },
            "limitations": [
                "artifact_storage_invoice_line_summary_table_removed",
                "no_persisted_invoice_line_summary_rows",
                "invoice_line_identifier_hash_only",
                "invoice_source_identifier_hash_only",
                "provider_sku_not_returned",
                "not_raw_provider_invoice_archive",
                "not_authoritative_cloud_billing",
            ],
        }
    existing = (
        db.query(ArtifactStorageInvoiceLineSummary)
        .filter(ArtifactStorageInvoiceLineSummary.invoice_line_key == invoice_line_key)
        .one_or_none()
    )
    if existing is not None:
        return {
            "profile": "artifact-storage-invoice-line-summary-record-v1",
            "record_status": "existing",
            "invoice_line_summary": _serialize_artifact_storage_invoice_line_summary(existing),
            "raw_invoice_line_identifier_returned": False,
            "raw_invoice_source_identifier_returned": False,
            "raw_storage_keys_returned": False,
            "raw_urls_returned": False,
        }
    row = ArtifactStorageInvoiceLineSummary(
        invoice_line_key=invoice_line_key,
        invoice_source_hash_prefix=invoice_source_hash_prefix,
        invoice_line_identifier_hash_prefix=invoice_line_identifier_hash_prefix,
        provider=provider_value,
        storage_backend=backend_value,
        storage_class=storage_class_value,
        region=region_value,
        currency=currency_value,
        billing_period_start=period_start,
        billing_period_end=period_end,
        invoice_line_kind=line_kind_value,
        usage_unit=usage_unit_value,
        usage_quantity=quantity_value,
        billed_cost=billed_cost_value,
        line_status=line_status_value,
        source=source_value,
        invoice_line_json={
            "profile": "artifact-storage-invoice-line-summary-compact-v1",
            "invoice_source_hash_prefix": invoice_source_hash_prefix,
            "invoice_line_identifier_hash_prefix": invoice_line_identifier_hash_prefix,
            "invoice_line_summary_only": True,
            "raw_invoice_line_identifier_returned": False,
            "raw_invoice_source_identifier_returned": False,
            "provider_sku_returned": False,
            "raw_storage_keys_returned": False,
            "artifact_paths_returned": False,
            "raw_urls_returned": False,
        },
    )
    db.add(row)
    db.commit()
    return {
        "profile": "artifact-storage-invoice-line-summary-record-v1",
        "record_status": "inserted",
        "invoice_line_summary": _serialize_artifact_storage_invoice_line_summary(row),
        "raw_invoice_line_identifier_returned": False,
        "raw_invoice_source_identifier_returned": False,
        "raw_storage_keys_returned": False,
        "raw_urls_returned": False,
    }


def artifact_storage_invoice_line_summary_profile(
    db: Session,
    *,
    limit: int = 100,
    provider: str | None = None,
    invoice_line_kind: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    provider_value = _optional_compact_text(provider, max_length=64)
    line_kind_value = _optional_compact_text(invoice_line_kind, max_length=64)
    if _is_sqlalchemy_session(db):
        return {
            "profile": "artifact-storage-invoice-line-summary-profile-v1",
            "invoice_line_summary_source": "provider_invoice_summary_inputs",
            "ledger_table": None,
            "removed_table": "artifact_storage_invoice_line_summaries",
            "ledger_status": "skipped_removed_ledger",
            "removed_ledger_table_query": False,
            "provider_filter": provider_value.lower() if provider_value is not None else None,
            "invoice_line_kind_filter": line_kind_value.lower() if line_kind_value is not None else None,
            "invoice_line_summary_count": 0,
            "invoice_line_summary_limit": limit,
            "invoice_line_summary_total_count_in_sample": 0,
            "invoice_line_summary_truncated": False,
            "billed_cost_total": 0.0,
            "usage_quantity_total": 0.0,
            "provider_counts": {},
            "invoice_line_kind_counts": {},
            "usage_unit_counts": {},
            "invoice_line_summaries": [],
            "raw_invoice_line_identifiers_returned": False,
            "raw_invoice_source_identifiers_returned": False,
            "provider_skus_returned": False,
            "raw_storage_keys_returned": False,
            "raw_urls_returned": False,
            "execution_policy": {
                "metadata_only": True,
                "invoice_line_summary_ledger_query": False,
                "removed_ledger_table_query": False,
                "raw_invoice_line_identifiers_returned": False,
                "raw_invoice_source_identifiers_returned": False,
                "raw_storage_keys_returned": False,
                "raw_urls_returned": False,
            },
            "limitations": [
                "artifact_storage_invoice_line_summary_table_removed",
                "no_persisted_invoice_line_summary_rows",
                "invoice_line_identifier_hash_only",
                "invoice_source_identifier_hash_only",
                "provider_sku_not_returned",
                "not_raw_provider_invoice_archive",
                "not_authoritative_cloud_billing",
                "bounded_invoice_line_summary_sample",
            ],
        }
    query = db.query(ArtifactStorageInvoiceLineSummary)
    if provider_value is not None:
        query = query.filter(ArtifactStorageInvoiceLineSummary.provider == provider_value.lower())
    if line_kind_value is not None:
        query = query.filter(ArtifactStorageInvoiceLineSummary.invoice_line_kind == line_kind_value.lower())
    rows = query.order_by(ArtifactStorageInvoiceLineSummary.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    provider_counts: dict[str, int] = {}
    line_kind_counts: dict[str, int] = {}
    usage_unit_counts: dict[str, int] = {}
    billed_cost_total = 0.0
    usage_quantity_total = 0.0
    for row in rows:
        _increment_count(provider_counts, getattr(row, "provider", "unknown") or "unknown")
        _increment_count(line_kind_counts, getattr(row, "invoice_line_kind", "unknown") or "unknown")
        _increment_count(usage_unit_counts, getattr(row, "usage_unit", "unknown") or "unknown")
        billed_cost_total += float(getattr(row, "billed_cost", 0.0) or 0.0)
        usage_quantity_total += float(getattr(row, "usage_quantity", 0.0) or 0.0)
    return {
        "profile": "artifact-storage-invoice-line-summary-profile-v1",
        "invoice_line_summary_source": "artifact_storage_invoice_line_summaries",
        "provider_filter": provider_value.lower() if provider_value is not None else None,
        "invoice_line_kind_filter": line_kind_value.lower() if line_kind_value is not None else None,
        "invoice_line_summary_count": len(rows),
        "invoice_line_summary_limit": limit,
        "invoice_line_summary_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "invoice_line_summary_truncated": truncated,
        "billed_cost_total": _round_cost(billed_cost_total),
        "usage_quantity_total": round(usage_quantity_total, 6),
        "provider_counts": dict(sorted(provider_counts.items())),
        "invoice_line_kind_counts": dict(sorted(line_kind_counts.items())),
        "usage_unit_counts": dict(sorted(usage_unit_counts.items())),
        "invoice_line_summaries": [_serialize_artifact_storage_invoice_line_summary(row) for row in rows],
        "raw_invoice_line_identifiers_returned": False,
        "raw_invoice_source_identifiers_returned": False,
        "provider_skus_returned": False,
        "raw_storage_keys_returned": False,
        "raw_urls_returned": False,
        "limitations": [
            "compact_invoice_line_summary_ledger",
            "invoice_line_identifier_hash_only",
            "invoice_source_identifier_hash_only",
            "provider_sku_not_returned",
            "not_raw_provider_invoice_archive",
            "not_authoritative_cloud_billing",
            "bounded_invoice_line_summary_sample",
        ],
    }


def _artifact_storage_invoice_line_summary_totals(
    db: Session,
    *,
    provider: str,
    storage_backend: str,
    storage_class: str,
    region: str | None,
    period_start: datetime,
    period_end: datetime,
    limit: int,
) -> dict[str, object]:
    query = db.query(ArtifactStorageInvoiceLineSummary).filter(
        ArtifactStorageInvoiceLineSummary.provider == provider,
        ArtifactStorageInvoiceLineSummary.storage_backend == storage_backend,
        ArtifactStorageInvoiceLineSummary.storage_class == storage_class,
        ArtifactStorageInvoiceLineSummary.billing_period_start == period_start,
        ArtifactStorageInvoiceLineSummary.billing_period_end == period_end,
    )
    if region is not None:
        query = query.filter(ArtifactStorageInvoiceLineSummary.region == region)
    rows = query.order_by(ArtifactStorageInvoiceLineSummary.created_at.desc()).limit(limit + 1).all()
    selected_rows = []
    for row in rows:
        if getattr(row, "provider", None) != provider:
            continue
        if getattr(row, "storage_backend", None) != storage_backend:
            continue
        if getattr(row, "storage_class", None) != storage_class:
            continue
        if region is not None and getattr(row, "region", None) != region:
            continue
        row_period_start = getattr(row, "billing_period_start", None)
        row_period_end = getattr(row, "billing_period_end", None)
        if not isinstance(row_period_start, datetime) or not isinstance(row_period_end, datetime):
            continue
        if _normalize_datetime(row_period_start) != period_start or _normalize_datetime(row_period_end) != period_end:
            continue
        selected_rows.append(row)
    truncated = len(selected_rows) > limit
    selected_rows = selected_rows[:limit]
    line_kind_counts: dict[str, int] = {}
    billed_cost_total = 0.0
    usage_quantity_total = 0.0
    for row in selected_rows:
        _increment_count(line_kind_counts, getattr(row, "invoice_line_kind", "unknown") or "unknown")
        billed_cost_total += float(getattr(row, "billed_cost", 0.0) or 0.0)
        usage_quantity_total += float(getattr(row, "usage_quantity", 0.0) or 0.0)
    return {
        "invoice_line_summary_count": len(selected_rows),
        "invoice_line_summary_truncated": truncated,
        "billed_cost_total": _round_cost(billed_cost_total),
        "usage_quantity_total": round(usage_quantity_total, 6),
        "invoice_line_kind_counts": dict(sorted(line_kind_counts.items())),
    }


def record_artifact_storage_cost_allocation_rule(
    db: Session,
    *,
    cost_scope_kind: str,
    cost_scope_identifier: str,
    allocation_ratio: float,
    allocation_basis: str = "operator_supplied_ratio",
    provider: str | None = None,
    effective_from: datetime | str | None = None,
    effective_to: datetime | str | None = None,
    source: str | None = None,
    rule_status: str = "active",
) -> dict[str, object]:
    scope_kind_value = _required_compact_text(cost_scope_kind, field_name="cost_scope_kind", max_length=64).lower()
    scope_identifier_value = _required_compact_text(
        cost_scope_identifier,
        field_name="cost_scope_identifier",
        max_length=255,
    )
    provider_value = _optional_compact_text(provider, max_length=64)
    provider_value = provider_value.lower() if provider_value is not None else None
    basis_value = _required_compact_text(allocation_basis, field_name="allocation_basis", max_length=64).lower()
    status_value = _required_compact_text(rule_status, field_name="rule_status", max_length=32).lower()
    source_value = _optional_compact_text(source, max_length=120)
    ratio = _required_non_negative_float(allocation_ratio, field_name="allocation_ratio")
    if ratio > 1:
        raise ValueError("allocation_ratio must be between 0 and 1")
    effective_from_value = _optional_iso_datetime(effective_from, field_name="effective_from")
    effective_to_value = _optional_iso_datetime(effective_to, field_name="effective_to")
    if effective_from_value is not None and effective_to_value is not None and effective_to_value <= effective_from_value:
        raise ValueError("effective_to must be after effective_from")
    scope_hash_prefix = hashlib.sha256(scope_identifier_value.encode("utf-8")).hexdigest()[:16]
    rule_key = _artifact_storage_cost_allocation_rule_key(
        provider=provider_value,
        cost_scope_kind=scope_kind_value,
        cost_scope_hash_prefix=scope_hash_prefix,
        allocation_basis=basis_value,
        allocation_ratio=ratio,
        effective_from=effective_from_value,
        effective_to=effective_to_value,
    )
    if _is_sqlalchemy_session(db):
        row = ArtifactStorageCostAllocationRule(
            rule_key=rule_key,
            provider=provider_value,
            cost_scope_kind=scope_kind_value,
            cost_scope_hash_prefix=scope_hash_prefix,
            allocation_basis=basis_value,
            allocation_ratio=ratio,
            effective_from=effective_from_value,
            effective_to=effective_to_value,
            rule_status=status_value,
            source=source_value,
            rule_json={
                "profile": "artifact-storage-cost-allocation-rule-compact-v1",
                "cost_scope_identifier_hash_prefix": scope_hash_prefix,
                "raw_cost_scope_identifier_returned": False,
                "raw_storage_keys_returned": False,
                "provider_invoice_line_items_returned": False,
            },
        )
        return {
            "profile": "artifact-storage-cost-allocation-rule-record-v1",
            "record_status": "not_persisted_removed_ledger",
            "allocation_rule": _serialize_artifact_storage_cost_allocation_rule(row),
            "ledger_table": None,
            "removed_table": "artifact_storage_cost_allocation_rules",
            "removed_ledger_table_query": False,
            "raw_cost_scope_identifier_returned": False,
            "raw_storage_keys_returned": False,
            "execution_policy": {
                "metadata_only": True,
                "allocation_rule_ledger_write": False,
                "removed_ledger_table_query": False,
                "raw_cost_scope_identifier_returned": False,
                "raw_storage_keys_returned": False,
            },
            "limitations": [
                "artifact_storage_cost_allocation_rule_ledger_removed",
                "no_persisted_cost_allocation_rule_rows",
                "operator_supplied_allocation_ratio",
                "raw_cost_scope_identifiers_not_returned",
                "not_chargeback_enforcement",
            ],
        }
    existing = (
        db.query(ArtifactStorageCostAllocationRule)
        .filter(ArtifactStorageCostAllocationRule.rule_key == rule_key)
        .one_or_none()
    )
    if existing is not None:
        return {
            "profile": "artifact-storage-cost-allocation-rule-record-v1",
            "record_status": "existing",
            "allocation_rule": _serialize_artifact_storage_cost_allocation_rule(existing),
            "raw_cost_scope_identifier_returned": False,
            "raw_storage_keys_returned": False,
        }
    row = ArtifactStorageCostAllocationRule(
        rule_key=rule_key,
        provider=provider_value,
        cost_scope_kind=scope_kind_value,
        cost_scope_hash_prefix=scope_hash_prefix,
        allocation_basis=basis_value,
        allocation_ratio=ratio,
        effective_from=effective_from_value,
        effective_to=effective_to_value,
        rule_status=status_value,
        source=source_value,
        rule_json={
            "profile": "artifact-storage-cost-allocation-rule-compact-v1",
            "cost_scope_identifier_hash_prefix": scope_hash_prefix,
            "raw_cost_scope_identifier_returned": False,
            "raw_storage_keys_returned": False,
            "provider_invoice_line_items_returned": False,
        },
    )
    db.add(row)
    db.commit()
    return {
        "profile": "artifact-storage-cost-allocation-rule-record-v1",
        "record_status": "inserted",
        "allocation_rule": _serialize_artifact_storage_cost_allocation_rule(row),
        "raw_cost_scope_identifier_returned": False,
        "raw_storage_keys_returned": False,
    }


def artifact_storage_cost_allocation_rule_profile(
    db: Session,
    *,
    limit: int = 100,
    cost_scope_kind: str | None = None,
    provider: str | None = None,
    status: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    scope_kind_value = _optional_compact_text(cost_scope_kind, max_length=64)
    provider_value = _optional_compact_text(provider, max_length=64)
    status_value = _optional_compact_text(status, max_length=32)
    if _is_sqlalchemy_session(db):
        return {
            "profile": "artifact-storage-cost-allocation-rule-profile-v1",
            "allocation_rule_source": "operator_supplied_allocation_ratio",
            "ledger_table": None,
            "removed_table": "artifact_storage_cost_allocation_rules",
            "ledger_status": "skipped_removed_ledger",
            "removed_ledger_table_query": False,
            "cost_scope_kind_filter": scope_kind_value.lower() if scope_kind_value is not None else None,
            "provider_filter": provider_value.lower() if provider_value is not None else None,
            "status_filter": status_value.lower() if status_value is not None else None,
            "allocation_rule_count": 0,
            "allocation_rule_limit": limit,
            "allocation_rule_total_count_in_sample": 0,
            "allocation_rule_truncated": False,
            "rule_status_counts": {"skipped_removed_ledger": 1},
            "cost_scope_kind_counts": {},
            "allocation_rules": [],
            "raw_cost_scope_identifiers_returned": False,
            "raw_storage_keys_returned": False,
            "execution_policy": {
                "metadata_only": True,
                "allocation_rule_ledger_query": False,
                "removed_ledger_table_query": False,
                "raw_cost_scope_identifiers_returned": False,
                "raw_storage_keys_returned": False,
            },
            "limitations": [
                "artifact_storage_cost_allocation_rule_ledger_removed",
                "no_persisted_cost_allocation_rule_rows",
                "operator_supplied_allocation_ratio",
                "raw_cost_scope_identifiers_not_returned",
                "not_chargeback_enforcement",
                "bounded_allocation_rule_sample",
            ],
        }
    query = db.query(ArtifactStorageCostAllocationRule)
    if scope_kind_value is not None:
        query = query.filter(ArtifactStorageCostAllocationRule.cost_scope_kind == scope_kind_value.lower())
    if provider_value is not None:
        query = query.filter(ArtifactStorageCostAllocationRule.provider == provider_value.lower())
    if status_value is not None:
        query = query.filter(ArtifactStorageCostAllocationRule.rule_status == status_value.lower())
    rows = query.order_by(ArtifactStorageCostAllocationRule.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    status_counts: dict[str, int] = {}
    scope_kind_counts: dict[str, int] = {}
    for row in rows:
        _increment_count(status_counts, getattr(row, "rule_status", "unknown") or "unknown")
        _increment_count(scope_kind_counts, getattr(row, "cost_scope_kind", "unknown") or "unknown")
    return {
        "profile": "artifact-storage-cost-allocation-rule-profile-v1",
        "allocation_rule_source": "artifact_storage_cost_allocation_rules",
        "cost_scope_kind_filter": scope_kind_value.lower() if scope_kind_value is not None else None,
        "provider_filter": provider_value.lower() if provider_value is not None else None,
        "status_filter": status_value.lower() if status_value is not None else None,
        "allocation_rule_count": len(rows),
        "allocation_rule_limit": limit,
        "allocation_rule_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "allocation_rule_truncated": truncated,
        "rule_status_counts": dict(sorted(status_counts.items())),
        "cost_scope_kind_counts": dict(sorted(scope_kind_counts.items())),
        "allocation_rules": [_serialize_artifact_storage_cost_allocation_rule(row) for row in rows],
        "raw_cost_scope_identifiers_returned": False,
        "raw_storage_keys_returned": False,
        "limitations": [
            "compact_allocation_rule_ledger",
            "operator_supplied_allocation_ratio",
            "raw_cost_scope_identifiers_not_returned",
            "not_chargeback_enforcement",
            "bounded_allocation_rule_sample",
        ],
    }


def apply_artifact_storage_cost_allocation_rules(
    db: Session,
    *,
    reconciliation_key_hash_prefix: str | None = None,
    provider: str | None = None,
    limit: int = 100,
    source: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    source_value = _optional_compact_text(source, max_length=120) or "allocation-rule-apply"
    if _is_sqlalchemy_session(db):
        provider_value = _optional_compact_text(provider, max_length=64)
        return {
            "profile": "artifact-storage-cost-allocation-rule-apply-v1",
            "allocation_rule_source": "operator_supplied_allocation_ratio",
            "ledger_table": None,
            "removed_table": "artifact_storage_cost_allocation_rules",
            "removed_allocation_table": "artifact_storage_cost_allocations",
            "removed_reconciliation_table": "artifact_storage_billing_reconciliations",
            "removed_ledger_table_query": False,
            "apply_status": "skipped_removed_ledger",
            "reconciliation_key_hash_prefix": _optional_compact_text(reconciliation_key_hash_prefix, max_length=16),
            "provider": provider_value.lower() if provider_value is not None else None,
            "rule_count": 0,
            "allocation_count": 0,
            "allocated_cost_total": 0.0,
            "source_cost": None,
            "allocations": [],
            "raw_cost_scope_identifiers_returned": False,
            "raw_storage_keys_returned": False,
            "execution_policy": {
                "metadata_only": True,
                "allocation_rule_ledger_query": False,
                "billing_reconciliation_ledger_query": False,
                "cost_allocation_ledger_write": False,
                "removed_ledger_table_query": False,
                "raw_cost_scope_identifiers_returned": False,
                "raw_storage_keys_returned": False,
            },
            "limitations": [
                "artifact_storage_cost_allocation_rule_ledger_removed",
                "artifact_storage_cost_allocation_ledger_removed",
                "artifact_storage_billing_reconciliation_ledger_removed",
                "no_persisted_cost_allocation_rule_rows",
                "no_persisted_cost_allocation_rows",
                "operator_supplied_allocation_rules",
                "not_chargeback_enforcement",
                "not_authoritative_cloud_billing",
                "bounded_rule_apply",
            ],
        }
    reconciliation = _select_artifact_storage_reconciliation_for_allocation(
        db,
        reconciliation_key_hash_prefix=reconciliation_key_hash_prefix,
        provider=provider,
    )
    if reconciliation is None:
        raise ValueError("matching artifact storage billing reconciliation not found")
    period_start = _normalize_datetime(reconciliation.billing_period_start)
    period_end = _normalize_datetime(reconciliation.billing_period_end)
    reconciliation_hash_prefix = hashlib.sha256(str(reconciliation.reconciliation_key).encode("utf-8")).hexdigest()[:16]
    rules = _artifact_storage_cost_allocation_rules_for_reconciliation(
        db,
        provider=reconciliation.provider,
        period_start=period_start,
        limit=limit,
    )
    allocation_results: list[dict[str, object]] = []
    allocated_cost_total = 0.0
    for rule in rules:
        source_cost_value = float(reconciliation.provider_billed_cost)
        ratio = float(getattr(rule, "allocation_ratio", 0.0) or 0.0)
        allocated_cost = _round_cost(source_cost_value * ratio)
        allocation_key = _artifact_storage_cost_allocation_key(
            reconciliation_key_hash_prefix=reconciliation_hash_prefix,
            provider=reconciliation.provider,
            cost_scope_kind=rule.cost_scope_kind,
            cost_scope_hash_prefix=rule.cost_scope_hash_prefix,
            allocation_basis=rule.allocation_basis,
            allocation_ratio=ratio,
            billing_period_start=period_start,
            billing_period_end=period_end,
            source_cost=source_cost_value,
        )
        existing = (
            db.query(ArtifactStorageCostAllocation)
            .filter(ArtifactStorageCostAllocation.allocation_key == allocation_key)
            .one_or_none()
        )
        if existing is not None:
            allocation_results.append(_serialize_artifact_storage_cost_allocation(existing) | {"record_status": "existing"})
            allocated_cost_total += float(getattr(existing, "allocated_cost", 0.0) or 0.0)
            continue
        row = ArtifactStorageCostAllocation(
            allocation_key=allocation_key,
            reconciliation_key_hash_prefix=reconciliation_hash_prefix,
            provider=reconciliation.provider,
            storage_backend=reconciliation.storage_backend,
            storage_class=reconciliation.storage_class,
            region=reconciliation.region,
            currency=reconciliation.currency,
            billing_period_start=period_start,
            billing_period_end=period_end,
            cost_scope_kind=rule.cost_scope_kind,
            cost_scope_hash_prefix=rule.cost_scope_hash_prefix,
            allocation_basis=rule.allocation_basis,
            allocation_ratio=ratio,
            allocated_cost=allocated_cost,
            source_cost=source_cost_value,
            allocation_status="allocated",
            source=source_value,
            allocation_json={
                "profile": "artifact-storage-cost-allocation-rule-apply-compact-v1",
                "rule_key_hash_prefix": _serialize_artifact_storage_cost_allocation_rule(rule)["rule_key_hash_prefix"],
                "reconciliation_key_hash_prefix": reconciliation_hash_prefix,
                "raw_cost_scope_identifier_returned": False,
                "provider_invoice_line_items_returned": False,
                "raw_storage_keys_returned": False,
            },
        )
        db.add(row)
        allocation_results.append(_serialize_artifact_storage_cost_allocation(row) | {"record_status": "inserted"})
        allocated_cost_total += allocated_cost
    if allocation_results:
        db.commit()
    return {
        "profile": "artifact-storage-cost-allocation-rule-apply-v1",
        "allocation_rule_source": "artifact_storage_cost_allocation_rules",
        "reconciliation_key_hash_prefix": reconciliation_hash_prefix,
        "provider": reconciliation.provider,
        "billing_period_start": period_start.isoformat(),
        "billing_period_end": period_end.isoformat(),
        "rule_count": len(rules),
        "allocation_count": len(allocation_results),
        "allocated_cost_total": _round_cost(allocated_cost_total),
        "source_cost": float(reconciliation.provider_billed_cost),
        "allocations": allocation_results,
        "raw_cost_scope_identifiers_returned": False,
        "raw_storage_keys_returned": False,
        "limitations": [
            "operator_supplied_allocation_rules",
            "compact_allocation_rule_apply",
            "not_chargeback_enforcement",
            "not_authoritative_cloud_billing",
            "bounded_rule_apply",
        ],
    }


def record_artifact_storage_cost_allocation(
    db: Session,
    *,
    cost_scope_kind: str,
    cost_scope_identifier: str,
    allocation_ratio: float,
    allocation_basis: str = "operator_supplied_ratio",
    reconciliation_key_hash_prefix: str | None = None,
    provider: str | None = None,
    billing_period_start: datetime | str | None = None,
    billing_period_end: datetime | str | None = None,
    source_cost: float | None = None,
    source: str | None = None,
) -> dict[str, object]:
    scope_kind_value = _required_compact_text(cost_scope_kind, field_name="cost_scope_kind", max_length=64).lower()
    scope_identifier_value = _required_compact_text(
        cost_scope_identifier,
        field_name="cost_scope_identifier",
        max_length=255,
    )
    basis_value = _required_compact_text(allocation_basis, field_name="allocation_basis", max_length=64).lower()
    source_value = _optional_compact_text(source, max_length=120)
    ratio = _required_non_negative_float(allocation_ratio, field_name="allocation_ratio")
    if ratio > 1:
        raise ValueError("allocation_ratio must be between 0 and 1")

    if _is_sqlalchemy_session(db):
        period_start = _required_iso_datetime(billing_period_start, field_name="billing_period_start")
        period_end = _required_iso_datetime(billing_period_end, field_name="billing_period_end")
        if period_end <= period_start:
            raise ValueError("billing_period_end must be after billing_period_start")
        provider_value = _optional_compact_text(provider, max_length=64) or "unknown"
        source_cost_value = _required_non_negative_float(source_cost, field_name="source_cost")
        if source_cost_value < 0 or not math.isfinite(source_cost_value):
            raise ValueError("source_cost must be a non-negative finite number")
        allocated_cost = _round_cost(source_cost_value * ratio)
        scope_hash_prefix = hashlib.sha256(scope_identifier_value.encode("utf-8")).hexdigest()[:16]
        reconciliation_hash_prefix = _optional_compact_text(reconciliation_key_hash_prefix, max_length=16)
        allocation_key = _artifact_storage_cost_allocation_key(
            reconciliation_key_hash_prefix=reconciliation_hash_prefix,
            provider=provider_value,
            cost_scope_kind=scope_kind_value,
            cost_scope_hash_prefix=scope_hash_prefix,
            allocation_basis=basis_value,
            allocation_ratio=ratio,
            billing_period_start=period_start,
            billing_period_end=period_end,
            source_cost=source_cost_value,
        )
        row = ArtifactStorageCostAllocation(
            allocation_key=allocation_key,
            reconciliation_key_hash_prefix=reconciliation_hash_prefix,
            provider=provider_value,
            storage_backend="unknown",
            storage_class="unknown",
            region=None,
            currency="USD",
            billing_period_start=period_start,
            billing_period_end=period_end,
            cost_scope_kind=scope_kind_value,
            cost_scope_hash_prefix=scope_hash_prefix,
            allocation_basis=basis_value,
            allocation_ratio=ratio,
            allocated_cost=allocated_cost,
            source_cost=source_cost_value,
            allocation_status="allocated",
            source=source_value,
            allocation_json={
                "profile": "artifact-storage-cost-allocation-compact-v1",
                "allocation_basis": basis_value,
                "cost_scope_identifier_hash_prefix": scope_hash_prefix,
                "reconciliation_key_hash_prefix": reconciliation_hash_prefix,
                "raw_cost_scope_identifier_returned": False,
                "provider_invoice_line_items_returned": False,
                "raw_storage_keys_returned": False,
            },
        )
        return {
            "profile": "artifact-storage-cost-allocation-record-v1",
            "record_status": "not_persisted_removed_ledger",
            "allocation": _serialize_artifact_storage_cost_allocation(row),
            "ledger_table": None,
            "removed_table": "artifact_storage_cost_allocations",
            "removed_reconciliation_table": "artifact_storage_billing_reconciliations",
            "removed_ledger_table_query": False,
            "raw_cost_scope_identifier_returned": False,
            "provider_invoice_line_items_returned": False,
            "raw_storage_keys_returned": False,
            "execution_policy": {
                "metadata_only": True,
                "cost_allocation_ledger_write": False,
                "billing_reconciliation_ledger_query": False,
                "removed_ledger_table_query": False,
                "raw_cost_scope_identifier_returned": False,
                "raw_storage_keys_returned": False,
            },
            "limitations": [
                "artifact_storage_cost_allocation_ledger_removed",
                "artifact_storage_billing_reconciliation_ledger_removed",
                "no_persisted_cost_allocation_rows",
                "operator_supplied_allocation_ratio",
                "raw_cost_scope_identifiers_not_returned",
                "not_provider_invoice_line_item_ingest",
                "not_authoritative_cloud_billing",
            ],
        }

    reconciliation = _select_artifact_storage_reconciliation_for_allocation(
        db,
        reconciliation_key_hash_prefix=reconciliation_key_hash_prefix,
        provider=provider,
    )
    if reconciliation is not None:
        period_start = _normalize_datetime(reconciliation.billing_period_start)
        period_end = _normalize_datetime(reconciliation.billing_period_end)
        provider_value = reconciliation.provider
        backend_value = reconciliation.storage_backend
        storage_class_value = reconciliation.storage_class
        region_value = reconciliation.region
        currency_value = reconciliation.currency
        source_cost_value = float(source_cost) if source_cost is not None else float(reconciliation.provider_billed_cost)
        reconciliation_hash_prefix = hashlib.sha256(str(reconciliation.reconciliation_key).encode("utf-8")).hexdigest()[:16]
    else:
        period_start = _required_iso_datetime(billing_period_start, field_name="billing_period_start")
        period_end = _required_iso_datetime(billing_period_end, field_name="billing_period_end")
        if period_end <= period_start:
            raise ValueError("billing_period_end must be after billing_period_start")
        provider_value = _optional_compact_text(provider, max_length=64) or "unknown"
        backend_value = "unknown"
        storage_class_value = "unknown"
        region_value = None
        currency_value = "USD"
        source_cost_value = _required_non_negative_float(source_cost, field_name="source_cost")
        reconciliation_hash_prefix = _optional_compact_text(reconciliation_key_hash_prefix, max_length=16)
    if source_cost_value < 0 or not math.isfinite(source_cost_value):
        raise ValueError("source_cost must be a non-negative finite number")
    allocated_cost = _round_cost(source_cost_value * ratio)
    scope_hash_prefix = hashlib.sha256(scope_identifier_value.encode("utf-8")).hexdigest()[:16]
    allocation_key = _artifact_storage_cost_allocation_key(
        reconciliation_key_hash_prefix=reconciliation_hash_prefix,
        provider=provider_value,
        cost_scope_kind=scope_kind_value,
        cost_scope_hash_prefix=scope_hash_prefix,
        allocation_basis=basis_value,
        allocation_ratio=ratio,
        billing_period_start=period_start,
        billing_period_end=period_end,
        source_cost=source_cost_value,
    )
    existing = (
        db.query(ArtifactStorageCostAllocation)
        .filter(ArtifactStorageCostAllocation.allocation_key == allocation_key)
        .one_or_none()
    )
    if existing is not None:
        return {
            "profile": "artifact-storage-cost-allocation-record-v1",
            "record_status": "existing",
            "allocation": _serialize_artifact_storage_cost_allocation(existing),
            "raw_cost_scope_identifier_returned": False,
            "provider_invoice_line_items_returned": False,
            "raw_storage_keys_returned": False,
        }
    row = ArtifactStorageCostAllocation(
        allocation_key=allocation_key,
        reconciliation_key_hash_prefix=reconciliation_hash_prefix,
        provider=provider_value,
        storage_backend=backend_value,
        storage_class=storage_class_value,
        region=region_value,
        currency=currency_value,
        billing_period_start=period_start,
        billing_period_end=period_end,
        cost_scope_kind=scope_kind_value,
        cost_scope_hash_prefix=scope_hash_prefix,
        allocation_basis=basis_value,
        allocation_ratio=ratio,
        allocated_cost=allocated_cost,
        source_cost=source_cost_value,
        allocation_status="allocated",
        source=source_value,
        allocation_json={
            "profile": "artifact-storage-cost-allocation-compact-v1",
            "allocation_basis": basis_value,
            "cost_scope_identifier_hash_prefix": scope_hash_prefix,
            "reconciliation_key_hash_prefix": reconciliation_hash_prefix,
            "raw_cost_scope_identifier_returned": False,
            "provider_invoice_line_items_returned": False,
            "raw_storage_keys_returned": False,
        },
    )
    db.add(row)
    db.commit()
    return {
        "profile": "artifact-storage-cost-allocation-record-v1",
        "record_status": "inserted",
        "allocation": _serialize_artifact_storage_cost_allocation(row),
        "raw_cost_scope_identifier_returned": False,
        "provider_invoice_line_items_returned": False,
        "raw_storage_keys_returned": False,
    }


def artifact_storage_cost_allocation_profile(
    db: Session,
    *,
    limit: int = 100,
    cost_scope_kind: str | None = None,
    provider: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    scope_kind_value = _optional_compact_text(cost_scope_kind, max_length=64)
    provider_value = _optional_compact_text(provider, max_length=64)
    if _is_sqlalchemy_session(db):
        return {
            "profile": "artifact-storage-cost-allocation-profile-v1",
            "allocation_source": "operator_supplied_allocation_ratio",
            "ledger_table": None,
            "removed_table": "artifact_storage_cost_allocations",
            "ledger_status": "skipped_removed_ledger",
            "removed_ledger_table_query": False,
            "cost_scope_kind_filter": scope_kind_value.lower() if scope_kind_value is not None else None,
            "provider_filter": provider_value.lower() if provider_value is not None else None,
            "allocation_count": 0,
            "allocation_limit": limit,
            "allocation_total_count_in_sample": 0,
            "allocation_truncated": False,
            "allocated_cost_total": 0.0,
            "cost_scope_kind_counts": {},
            "allocation_status_counts": {"skipped_removed_ledger": 1},
            "allocations": [],
            "raw_cost_scope_identifiers_returned": False,
            "provider_invoice_line_items_returned": False,
            "raw_storage_keys_returned": False,
            "execution_policy": {
                "metadata_only": True,
                "cost_allocation_ledger_query": False,
                "removed_ledger_table_query": False,
                "raw_cost_scope_identifiers_returned": False,
                "raw_storage_keys_returned": False,
            },
            "limitations": [
                "artifact_storage_cost_allocation_ledger_removed",
                "no_persisted_cost_allocation_rows",
                "operator_supplied_allocation_ratio",
                "raw_cost_scope_identifiers_not_returned",
                "not_provider_invoice_line_item_ingest",
                "not_authoritative_cloud_billing",
                "bounded_allocation_sample",
            ],
        }
    query = db.query(ArtifactStorageCostAllocation)
    if scope_kind_value is not None:
        query = query.filter(ArtifactStorageCostAllocation.cost_scope_kind == scope_kind_value.lower())
    if provider_value is not None:
        query = query.filter(ArtifactStorageCostAllocation.provider == provider_value.lower())
    rows = query.order_by(ArtifactStorageCostAllocation.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    scope_kind_counts: dict[str, int] = {}
    status_counts: dict[str, int] = {}
    allocated_cost_total = 0.0
    for row in rows:
        _increment_count(scope_kind_counts, getattr(row, "cost_scope_kind", "unknown") or "unknown")
        _increment_count(status_counts, getattr(row, "allocation_status", "unknown") or "unknown")
        allocated_cost_total += float(getattr(row, "allocated_cost", 0.0) or 0.0)
    return {
        "profile": "artifact-storage-cost-allocation-profile-v1",
        "allocation_source": "artifact_storage_cost_allocations",
        "cost_scope_kind_filter": scope_kind_value.lower() if scope_kind_value is not None else None,
        "provider_filter": provider_value.lower() if provider_value is not None else None,
        "allocation_count": len(rows),
        "allocation_limit": limit,
        "allocation_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "allocation_truncated": truncated,
        "allocated_cost_total": _round_cost(allocated_cost_total),
        "cost_scope_kind_counts": dict(sorted(scope_kind_counts.items())),
        "allocation_status_counts": dict(sorted(status_counts.items())),
        "allocations": [_serialize_artifact_storage_cost_allocation(row) for row in rows],
        "raw_cost_scope_identifiers_returned": False,
        "provider_invoice_line_items_returned": False,
        "raw_storage_keys_returned": False,
        "limitations": [
            "operator_supplied_allocation_ratio",
            "compact_cost_allocation_ledger",
            "raw_cost_scope_identifiers_not_returned",
            "not_provider_invoice_line_item_ingest",
            "not_authoritative_cloud_billing",
            "bounded_allocation_sample",
        ],
    }


def artifact_payload_contract_profile(db: Session, *, limit: int = 100) -> dict[str, object]:
    if limit < 0:
        raise ValueError("limit must be non-negative")
    row_profiles: list[dict[str, object]] = []
    source_counts: dict[str, int] = {}
    payload_kind_counts: dict[str, int] = {}
    payload_role_counts: dict[str, int] = {}
    backend_counts: dict[str, int] = {}
    hash_algorithm_counts: dict[str, int] = {}
    finding_counts: dict[str, int] = {}
    sampled_reference_count = 0

    for source, model, expected in (
        (
            "get_artifacts",
            GetArtifact,
            {
                "payload_kind": "raw_response_body",
                "payload_role": "primary",
                "payload_storage_backend": "artifact_storage",
                "payload_hash_algorithm": "sha256",
            },
        ),
        (
            "post_artifacts",
            PostArtifact,
            {
                "payload_kind": "raw_request_body",
                "payload_role": "request_evidence",
                "payload_storage_backend": "artifact_storage",
                "payload_hash_algorithm": "sha256",
            },
        ),
    ):
        for row in _active_artifact_rows(db, model):
            sampled_reference_count += 1
            findings = _payload_contract_findings(row, expected=expected)
            _record_payload_contract_counts(
                source_counts=source_counts,
                payload_kind_counts=payload_kind_counts,
                payload_role_counts=payload_role_counts,
                backend_counts=backend_counts,
                hash_algorithm_counts=hash_algorithm_counts,
                finding_counts=finding_counts,
                source=source,
                row=row,
                findings=findings,
            )
            if len(row_profiles) < limit:
                row_profiles.append(_artifact_payload_contract_row_profile(source, row, findings))

    for row in _generated_site_crawler_payload_rows(db):
        sampled_reference_count += 1
        expected = {
            "payload_role": "primary",
            "payload_storage_backend": "artifact_storage",
            "payload_hash_algorithm": "sha256",
        }
        findings = _payload_contract_findings(row, expected=expected)
        if getattr(row, "storage_decision", None) == "stored" and not getattr(row, "payload_storage_key", None):
            findings.append("stored_payload_missing_storage_key")
        if getattr(row, "storage_decision", None) != "stored" and getattr(row, "payload_storage_key", None):
            findings.append("non_stored_payload_has_storage_key")
        _record_payload_contract_counts(
            source_counts=source_counts,
            payload_kind_counts=payload_kind_counts,
            payload_role_counts=payload_role_counts,
            backend_counts=backend_counts,
            hash_algorithm_counts=hash_algorithm_counts,
            finding_counts=finding_counts,
            source="generated_site_crawler_payloads",
            row=row,
            findings=findings,
        )
        if len(row_profiles) < limit:
            row_profiles.append(_generated_payload_contract_row_profile(row, findings))

    return {
        "profile": "webarchiver-unified-payload-contract-profile-v1",
        "source": "get_artifacts_post_artifacts_generated_site_crawler_payloads",
        "limit": limit,
        "sampled_payload_reference_count": sampled_reference_count,
        "row_profile_count": len(row_profiles),
        "row_profiles_truncated": sampled_reference_count > len(row_profiles),
        "contract_status": "contract_gaps_observed" if finding_counts else "contract_metadata_consistent",
        "source_counts": dict(sorted(source_counts.items())),
        "payload_kind_counts": dict(sorted(payload_kind_counts.items())),
        "payload_role_counts": dict(sorted(payload_role_counts.items())),
        "payload_storage_backend_counts": dict(sorted(backend_counts.items())),
        "payload_hash_algorithm_counts": dict(sorted(hash_algorithm_counts.items())),
        "finding_counts": dict(sorted(finding_counts.items())),
        "ungated_payload_type_gaps": [
            "screenshot_artifacts_not_in_unified_writer_gate",
            "warc_wacz_exports_not_in_unified_writer_gate",
            "browser_trace_artifacts_not_in_unified_writer_gate",
        ],
        "contract_policy": {
            "single_primary_payload_goal": True,
            "db_inline_primary_payload_allowed": False,
            "metadata_only_audit": True,
            "payload_bytes_read": False,
            "storage_key_returned": False,
            "storage_key_hash_prefix_only": True,
            "enforces_storage_policy": False,
        },
        "row_profiles": row_profiles,
        "limitations": [
            "metadata_only_payload_contract_profile",
            "bounded_row_profiles_only",
            "not_unified_payload_writer_gate",
            "not_storage_policy_enforcement",
            "not_payload_delete_decision",
            "not_payload_body_reader",
            "payload_storage_key_not_returned",
            "screenshot_warc_wacz_trace_gaps_only",
        ],
    }


def artifact_storage_missing_reference_profile(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
    limit: int = 100,
) -> dict[str, object]:
    if limit < 0:
        raise ValueError("limit must be non-negative")
    storage = storage or _build_storage()
    stored_keys = set(_stored_artifact_keys(storage, prefix=prefix))
    references = _active_storage_reference_entries(db, prefix=prefix)
    clusters: dict[str, dict[str, int]] = {}
    for reference in references:
        storage_key = str(reference["storage_key"])
        if storage_key in stored_keys:
            continue
        cluster = clusters.setdefault(
            storage_key,
            {
                "get": 0,
                "post": 0,
                "pending_response": 0,
                "reference_count": 0,
                "referenced_bytes": 0,
                "unknown_size": 0,
            },
        )
        kind = str(reference["kind"])
        if kind in {"get", "post", "pending_response"}:
            cluster[kind] += 1
        cluster["reference_count"] += 1
        size_bytes = reference.get("size_bytes")
        if isinstance(size_bytes, int):
            cluster["referenced_bytes"] += size_bytes
        else:
            cluster["unknown_size"] += 1

    missing_references = [
        {
            "storage_key": storage_key,
            "active_reference_count": counts["reference_count"],
            "get_reference_count": counts["get"],
            "post_reference_count": counts["post"],
            "pending_response_reference_count": counts["pending_response"],
            "referenced_bytes": counts["referenced_bytes"],
            "unknown_size_reference_count": counts["unknown_size"],
        }
        for storage_key, counts in clusters.items()
    ]
    missing_references.sort(key=lambda item: (-int(item["active_reference_count"]), str(item["storage_key"])))
    bounded_missing_references = missing_references[:limit]
    kind_counts = {
        "get": sum(counts["get"] for counts in clusters.values()),
        "post": sum(counts["post"] for counts in clusters.values()),
        "pending_response": sum(counts["pending_response"] for counts in clusters.values()),
    }
    return {
        "profile": "s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1",
        "source": "storage_listing_joined_to_active_artifact_references",
        "storage_backend": type(storage).__name__,
        "prefix": prefix,
        "stored_key_count": len(stored_keys),
        "active_reference_count": len(references),
        "distinct_referenced_storage_key_count": len({str(reference["storage_key"]) for reference in references}),
        "missing_reference_count": sum(kind_counts.values()),
        "missing_storage_key_count": len(clusters),
        "missing_reference_kind_counts": kind_counts,
        "missing_reference_key_limit": limit,
        "missing_reference_key_count": len(bounded_missing_references),
        "missing_reference_key_truncated": len(missing_references) > limit,
        "missing_references": bounded_missing_references,
        "inventory_policy": {
            "reference": "s3_inventory_object_key_join_and_ozone_namespace_recon",
            "join_direction": "active_db_references_left_join_storage_inventory",
            "payload_bytes_read": False,
            "raw_urls_returned": False,
        },
        "limitations": [
            "metadata_only",
            "payload_bytes_not_read",
            "live_listing_required",
            "not_inventory_manifest_reader",
            "not_cross_page_consistent_snapshot",
            "not_payload_fixity_verification",
            "not_repair_execution",
            "raw_urls_not_returned",
        ],
    }


def artifact_storage_inventory_manifest_profile(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    manifest_key: str,
    manifest_format: str = "jsonl",
    prefix: str | None = None,
    limit: int = 100,
    max_manifest_bytes: int = 10 * 1024 * 1024,
    max_inventory_rows: int = 100_000,
    complete_manifest: bool = False,
) -> dict[str, object]:
    normalized_manifest_key = _required_inventory_manifest_key(manifest_key)
    normalized_format = _required_inventory_manifest_format(manifest_format)
    if isinstance(limit, bool) or limit < 0:
        raise ValueError("limit must be non-negative")
    if isinstance(max_manifest_bytes, bool) or max_manifest_bytes < 1:
        raise ValueError("max_manifest_bytes must be positive")
    if isinstance(max_inventory_rows, bool) or max_inventory_rows < 1 or max_inventory_rows > 1_000_000:
        raise ValueError("max_inventory_rows must be between 1 and 1000000")
    storage = storage or _build_storage()
    manifest_bytes = storage.get_bytes(normalized_manifest_key)
    if len(manifest_bytes) > max_manifest_bytes:
        raise ValueError("inventory manifest exceeds max_manifest_bytes")
    parsed = _parse_inventory_manifest_rows(
        manifest_bytes,
        manifest_format=normalized_format,
        prefix=prefix,
        max_inventory_rows=max_inventory_rows,
    )
    inventory_entries = parsed["entries"]
    inventory_keys = {str(entry["storage_key"]) for entry in inventory_entries}
    references = _active_storage_reference_entries(db, prefix=prefix)
    referenced_keys = {str(reference["storage_key"]) for reference in references}
    referenced_inventory_keys = sorted(inventory_keys & referenced_keys)
    orphan_candidate_keys = sorted(inventory_keys - referenced_keys)
    missing_reference_keys = sorted(referenced_keys - inventory_keys) if complete_manifest else []
    bounded_orphans = orphan_candidate_keys[:limit]
    bounded_missing = missing_reference_keys[:limit]
    return {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-manifest-profile-v1",
        "source": "storage_inventory_manifest_joined_to_active_artifact_references",
        "storage_backend": type(storage).__name__,
        "inventory_manifest_key": normalized_manifest_key,
        "inventory_manifest_format": normalized_format,
        "prefix": prefix,
        "complete_manifest": bool(complete_manifest),
        "manifest_bytes_read": len(manifest_bytes),
        "manifest_row_scan_count": parsed["row_scan_count"],
        "manifest_row_truncated": parsed["row_truncated"],
        "malformed_inventory_row_count": parsed["malformed_row_count"],
        "inventory_object_count": len(inventory_entries),
        "active_reference_count": len(references),
        "distinct_referenced_storage_key_count": len(referenced_keys),
        "referenced_inventory_key_count": len(referenced_inventory_keys),
        "orphan_candidate_key_count": len(orphan_candidate_keys),
        "orphan_candidate_key_limit": limit,
        "orphan_candidate_key_truncated": len(orphan_candidate_keys) > limit,
        "orphan_candidate_keys": bounded_orphans,
        "missing_reference_key_count": len(missing_reference_keys) if complete_manifest else None,
        "missing_reference_key_limit": limit if complete_manifest else None,
        "missing_reference_key_truncated": len(missing_reference_keys) > limit if complete_manifest else None,
        "missing_reference_keys": bounded_missing if complete_manifest else [],
        "inventory_object_size_bytes_total": sum(
            size for size in (entry.get("size_bytes") for entry in inventory_entries) if isinstance(size, int)
        ),
        "inventory_policy": {
            "reference": "s3_inventory_manifest_object_key_join",
            "join_direction": "inventory_manifest_keys_left_join_active_db_references",
            "complete_manifest_required_for_missing_reference_detection": True,
            "payload_bytes_read": False,
            "raw_urls_returned": False,
            "direct_delete_from_inventory": False,
        },
        "execution_policy": {
            "inventory_manifest_read": True,
            "live_storage_listing_read": False,
            "payload_bytes_read": False,
            "delete_execution": False,
            "repair_execution": False,
            "object_lock_verified": False,
        },
        "limitations": [
            "bounded_inventory_manifest_reader",
            "single_manifest_object_only",
            "jsonl_or_csv_manifest_only",
            "metadata_only",
            "payload_bytes_not_read",
            "not_cross_manifest_consistent_snapshot",
            "not_delete_execution",
            "not_repair_execution",
            "not_object_lock_verification",
            "raw_urls_not_returned",
        ],
    }


def record_artifact_storage_inventory_manifest_run(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    manifest_key: str,
    manifest_format: str = "jsonl",
    prefix: str | None = None,
    limit: int = 100,
    max_manifest_bytes: int = 10 * 1024 * 1024,
    max_inventory_rows: int = 100_000,
    complete_manifest: bool = False,
    worker_id: str | None = None,
    run_id: str | None = None,
) -> dict[str, object]:
    normalized_manifest_key = _required_inventory_manifest_key(manifest_key)
    normalized_format = _required_inventory_manifest_format(manifest_format)
    normalized_worker_id = _ledger_text(worker_id, max_length=255)
    normalized_run_id = _ledger_text(run_id, max_length=96)
    if _is_sqlalchemy_session(db):
        return {
            "profile": "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-record-v1",
            "source": "removed_artifact_storage_inventory_manifest_run_ledger",
            "ledger_id": None,
            "ledger_status": "not_persisted_removed_ledger",
            "ledger_table": None,
            "removed_table": "artifact_storage_inventory_manifest_runs",
            "removed_ledger_table_query": False,
            "manifest_run_key": None,
            "run_id": normalized_run_id,
            "worker_id": normalized_worker_id,
            "inventory_cursor": None,
            "manifest_key_hash_prefix": hashlib.sha256(normalized_manifest_key.encode("utf-8")).hexdigest()[:16],
            "prefix_hash_prefix": hashlib.sha256(prefix.encode("utf-8")).hexdigest()[:16]
            if isinstance(prefix, str)
            else None,
            "manifest_format": normalized_format,
            "complete_manifest": bool(complete_manifest),
            "ingest_status": "skipped_removed_ledger",
            "manifest_bytes_read": 0,
            "manifest_row_scan_count": 0,
            "inventory_object_count": 0,
            "active_reference_count": 0,
            "referenced_inventory_key_count": 0,
            "orphan_candidate_key_count": 0,
            "missing_reference_key_count": None,
            "manifest_row_truncated": False,
            "orphan_candidate_key_truncated": False,
            "missing_reference_key_truncated": None,
            "ledger_write_policy": {
                "manifest_key_stored_as_hash": True,
                "prefix_stored_as_hash": isinstance(prefix, str),
                "raw_inventory_keys_stored": False,
                "raw_urls_stored": False,
                "payload_bytes_stored": False,
                "cursor_persisted": False,
                "cross_manifest_consistent_snapshot": False,
            },
            "execution_policy": {
                "inventory_manifest_read": False,
                "inventory_manifest_ledger_write": False,
                "removed_ledger_table_query": False,
                "live_storage_listing_read": False,
                "payload_bytes_read": False,
                "delete_execution": False,
                "repair_execution": False,
                "object_lock_verified": False,
            },
            "limitations": [
                "artifact_storage_inventory_manifest_run_ledger_removed",
                "inventory_manifest_run_not_persisted",
                "inventory_manifest_not_read_for_removed_ledger",
                "not_inventory_ledger_reconciler",
                "not_delete_execution",
                "not_repair_execution",
                "not_object_lock_verification",
                "payload_bytes_not_read",
                "raw_inventory_keys_not_stored",
                "raw_urls_not_returned",
                "artifact_paths_not_returned",
            ],
        }
    profile = artifact_storage_inventory_manifest_profile(
        db,
        storage=storage,
        manifest_key=normalized_manifest_key,
        manifest_format=normalized_format,
        prefix=prefix,
        limit=limit,
        max_manifest_bytes=max_manifest_bytes,
        max_inventory_rows=max_inventory_rows,
        complete_manifest=complete_manifest,
    )
    manifest_key_text = str(profile["inventory_manifest_key"])
    manifest_hash = hashlib.sha256(manifest_key_text.encode("utf-8")).hexdigest()
    prefix_hash_prefix = hashlib.sha256(prefix.encode("utf-8")).hexdigest()[:16] if isinstance(prefix, str) else None
    if normalized_run_id is None:
        normalized_run_id = _inventory_manifest_run_id(profile, worker_id=normalized_worker_id)
    inventory_cursor = _inventory_manifest_cursor(profile)
    manifest_run_key = _inventory_manifest_run_key(profile, run_id=normalized_run_id, worker_id=normalized_worker_id)
    summary_json = _inventory_manifest_ledger_summary(profile)
    ledger = ArtifactStorageInventoryManifestRun(
        manifest_run_key=manifest_run_key,
        run_id=normalized_run_id,
        worker_id=normalized_worker_id,
        inventory_cursor=inventory_cursor,
        manifest_key_hash=manifest_hash,
        manifest_key_hash_prefix=manifest_hash[:16],
        manifest_format=str(profile["inventory_manifest_format"]),
        prefix_hash_prefix=prefix_hash_prefix,
        complete_manifest=bool(profile["complete_manifest"]),
        ingest_status="recorded",
        manifest_bytes_read=int(profile["manifest_bytes_read"]),
        manifest_row_scan_count=int(profile["manifest_row_scan_count"]),
        inventory_object_count=int(profile["inventory_object_count"]),
        active_reference_count=int(profile["active_reference_count"]),
        referenced_inventory_key_count=int(profile["referenced_inventory_key_count"]),
        orphan_candidate_key_count=int(profile["orphan_candidate_key_count"]),
        missing_reference_key_count=_ledger_int(profile.get("missing_reference_key_count")),
        manifest_summary_json=summary_json,
    )
    db.add(ledger)
    db.commit()
    db.refresh(ledger)
    return {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-record-v1",
        "source": "artifact_storage_inventory_manifest_profile_compact_ledger",
        "ledger_id": getattr(ledger, "id", None),
        "manifest_run_key": manifest_run_key,
        "run_id": normalized_run_id,
        "worker_id": normalized_worker_id,
        "inventory_cursor": inventory_cursor,
        "manifest_key_hash_prefix": manifest_hash[:16],
        "prefix_hash_prefix": prefix_hash_prefix,
        "manifest_format": profile["inventory_manifest_format"],
        "complete_manifest": bool(profile["complete_manifest"]),
        "ingest_status": "recorded",
        "manifest_bytes_read": int(profile["manifest_bytes_read"]),
        "manifest_row_scan_count": int(profile["manifest_row_scan_count"]),
        "inventory_object_count": int(profile["inventory_object_count"]),
        "active_reference_count": int(profile["active_reference_count"]),
        "referenced_inventory_key_count": int(profile["referenced_inventory_key_count"]),
        "orphan_candidate_key_count": int(profile["orphan_candidate_key_count"]),
        "missing_reference_key_count": _ledger_int(profile.get("missing_reference_key_count")),
        "manifest_row_truncated": bool(profile["manifest_row_truncated"]),
        "orphan_candidate_key_truncated": bool(profile["orphan_candidate_key_truncated"]),
        "missing_reference_key_truncated": profile.get("missing_reference_key_truncated"),
        "ledger_write_policy": {
            "manifest_key_stored_as_hash": True,
            "prefix_stored_as_hash": prefix_hash_prefix is not None,
            "raw_inventory_keys_stored": False,
            "raw_urls_stored": False,
            "payload_bytes_stored": False,
            "cursor_persisted": True,
            "cross_manifest_consistent_snapshot": False,
        },
        "execution_policy": {
            "inventory_manifest_read": True,
            "inventory_manifest_ledger_write": True,
            "live_storage_listing_read": False,
            "payload_bytes_read": False,
            "delete_execution": False,
            "repair_execution": False,
            "object_lock_verified": False,
        },
        "limitations": [
            "single_manifest_ledger_record",
            "bounded_inventory_manifest_reader",
            "cursor_persisted_for_manifest_sequence_only",
            "not_cross_manifest_consistent_snapshot",
            "not_inventory_ledger_reconciler",
            "not_delete_execution",
            "not_repair_execution",
            "not_object_lock_verification",
            "payload_bytes_not_read",
            "raw_inventory_keys_not_stored",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
            "not_exactly_once_worker_runtime",
        ],
    }


def _inventory_manifest_run_created_at(row: object) -> str | None:
    created_at = getattr(row, "created_at", None)
    if isinstance(created_at, datetime):
        return created_at.isoformat()
    return None


def _inventory_manifest_ledger_row(row: object, *, row_index: int) -> dict[str, object]:
    cursor = _ledger_text(getattr(row, "inventory_cursor", None), max_length=255)
    manifest_key_hash = _ledger_text(getattr(row, "manifest_key_hash", None), max_length=128)
    prefix_hash_prefix = _ledger_text(getattr(row, "prefix_hash_prefix", None), max_length=32)
    return {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-row-v1",
        "row_index": row_index,
        "ledger_id": getattr(row, "id", None),
        "run_id": _ledger_text(getattr(row, "run_id", None), max_length=96),
        "worker_id": _ledger_text(getattr(row, "worker_id", None), max_length=255),
        "inventory_cursor_hash_prefix": (
            hashlib.sha256(cursor.encode("utf-8")).hexdigest()[:16] if cursor is not None else None
        ),
        "manifest_key_hash_prefix": _ledger_text(
            getattr(row, "manifest_key_hash_prefix", None), max_length=32
        )
        or (manifest_key_hash[:16] if manifest_key_hash is not None else None),
        "prefix_hash_prefix": prefix_hash_prefix,
        "manifest_format": _ledger_text(getattr(row, "manifest_format", None), max_length=16),
        "complete_manifest": bool(getattr(row, "complete_manifest", False)),
        "ingest_status": _ledger_text(getattr(row, "ingest_status", None), max_length=32, default="unknown"),
        "manifest_bytes_read": _ledger_int(getattr(row, "manifest_bytes_read", None), default=0) or 0,
        "manifest_row_scan_count": _ledger_int(getattr(row, "manifest_row_scan_count", None), default=0) or 0,
        "inventory_object_count": _ledger_int(getattr(row, "inventory_object_count", None), default=0) or 0,
        "active_reference_count": _ledger_int(getattr(row, "active_reference_count", None), default=0) or 0,
        "referenced_inventory_key_count": _ledger_int(
            getattr(row, "referenced_inventory_key_count", None), default=0
        )
        or 0,
        "orphan_candidate_key_count": _ledger_int(getattr(row, "orphan_candidate_key_count", None), default=0) or 0,
        "missing_reference_key_count": _ledger_int(getattr(row, "missing_reference_key_count", None), default=0)
        or 0,
        "created_at": _inventory_manifest_run_created_at(row),
    }


def artifact_storage_inventory_manifest_ledger_reconciliation_profile(
    db: Session,
    *,
    limit: int = 100,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 0 or limit > 10_000:
        raise ValueError("limit must be between 0 and 10000")
    if _is_sqlalchemy_session(db):
        return {
            "profile": "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-reconciliation-profile-v1",
            "source": "removed_artifact_storage_inventory_manifest_run_ledger",
            "ledger_table": None,
            "removed_table": "artifact_storage_inventory_manifest_runs",
            "ledger_status": "skipped_removed_ledger",
            "removed_ledger_table_query": False,
            "ledger_row_scan_limit": limit,
            "ledger_row_scan_count": 0,
            "ledger_row_truncated": False,
            "run_count": 0,
            "complete_manifest_run_count": 0,
            "distinct_inventory_cursor_count": 0,
            "duplicate_inventory_cursor_count": 0,
            "ingest_status_counts": {},
            "manifest_bytes_read_total": 0,
            "manifest_row_scan_count_total": 0,
            "inventory_object_count_total": 0,
            "active_reference_count_total": 0,
            "referenced_inventory_key_count_total": 0,
            "orphan_candidate_key_count_total": 0,
            "missing_reference_key_count_total": 0,
            "latest_created_at": None,
            "ledger_rows": [],
            "ledger_policy": {
                "raw_manifest_keys_returned": False,
                "raw_inventory_keys_returned": False,
                "raw_urls_returned": False,
                "artifact_paths_returned": False,
                "payload_bytes_returned": False,
                "cursor_returned_as_hash_prefix": False,
            },
            "execution_policy": {
                "metadata_only": True,
                "inventory_manifest_read": False,
                "inventory_manifest_ledger_read": False,
                "removed_ledger_table_query": False,
                "live_storage_listing_read": False,
                "payload_bytes_read": False,
                "delete_execution": False,
                "repair_execution": False,
                "object_lock_verified": False,
            },
            "limitations": [
                "artifact_storage_inventory_manifest_run_ledger_removed",
                "inventory_manifest_ledger_reconciliation_skipped",
                "metadata_only_removed_ledger_evidence",
                "not_inventory_manifest_reader",
                "not_delete_execution",
                "not_repair_execution",
                "not_object_lock_verification",
                "payload_bytes_not_read",
                "raw_inventory_keys_not_returned",
                "raw_urls_not_returned",
                "artifact_paths_not_returned",
            ],
        }
    rows = (
        db.query(ArtifactStorageInventoryManifestRun)
        .order_by(
            ArtifactStorageInventoryManifestRun.created_at.desc(),
            ArtifactStorageInventoryManifestRun.id.desc(),
        )
        .limit(limit + 1)
        .all()
    )
    bounded_rows = list(rows[:limit])
    ledger_rows = [_inventory_manifest_ledger_row(row, row_index=index) for index, row in enumerate(bounded_rows)]
    cursor_counts: dict[str, int] = {}
    status_counts: dict[str, int] = {}
    complete_manifest_count = 0
    for row in bounded_rows:
        cursor = _ledger_text(getattr(row, "inventory_cursor", None), max_length=255)
        if cursor is not None:
            cursor_counts[cursor] = cursor_counts.get(cursor, 0) + 1
        status = _ledger_text(getattr(row, "ingest_status", None), max_length=32, default="unknown") or "unknown"
        status_counts[status] = status_counts.get(status, 0) + 1
        if getattr(row, "complete_manifest", False) is True:
            complete_manifest_count += 1
    latest_created_at = ledger_rows[0]["created_at"] if ledger_rows else None
    return {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-reconciliation-profile-v1",
        "source": "artifact_storage_inventory_manifest_runs_compact_ledger",
        "ledger_row_scan_limit": limit,
        "ledger_row_scan_count": len(bounded_rows),
        "ledger_row_truncated": len(rows) > limit,
        "run_count": len(bounded_rows),
        "complete_manifest_run_count": complete_manifest_count,
        "distinct_inventory_cursor_count": len(cursor_counts),
        "duplicate_inventory_cursor_count": sum(1 for count in cursor_counts.values() if count > 1),
        "ingest_status_counts": status_counts,
        "manifest_bytes_read_total": sum(int(row["manifest_bytes_read"]) for row in ledger_rows),
        "manifest_row_scan_count_total": sum(int(row["manifest_row_scan_count"]) for row in ledger_rows),
        "inventory_object_count_total": sum(int(row["inventory_object_count"]) for row in ledger_rows),
        "active_reference_count_total": sum(int(row["active_reference_count"]) for row in ledger_rows),
        "referenced_inventory_key_count_total": sum(
            int(row["referenced_inventory_key_count"]) for row in ledger_rows
        ),
        "orphan_candidate_key_count_total": sum(int(row["orphan_candidate_key_count"]) for row in ledger_rows),
        "missing_reference_key_count_total": sum(int(row["missing_reference_key_count"]) for row in ledger_rows),
        "latest_created_at": latest_created_at,
        "ledger_rows": ledger_rows,
        "ledger_policy": {
            "raw_manifest_keys_returned": False,
            "raw_inventory_keys_returned": False,
            "raw_urls_returned": False,
            "artifact_paths_returned": False,
            "payload_bytes_returned": False,
            "cursor_returned_as_hash_prefix": True,
        },
        "execution_policy": {
            "metadata_only": True,
            "inventory_manifest_read": False,
            "inventory_manifest_ledger_read": True,
            "live_storage_listing_read": False,
            "payload_bytes_read": False,
            "delete_execution": False,
            "repair_execution": False,
            "object_lock_verified": False,
        },
        "limitations": [
            "bounded_inventory_manifest_ledger_reconciliation_profile",
            "metadata_only_ledger_scan",
            "not_inventory_manifest_reader",
            "not_cross_manifest_consistent_snapshot",
            "not_delete_execution",
            "not_repair_execution",
            "not_object_lock_verification",
            "payload_bytes_not_read",
            "raw_inventory_keys_not_returned",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
            "not_exactly_once_worker_runtime",
        ],
    }


def repair_missing_artifact_storage_references(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
    limit: int = 100,
    apply_repairs: bool = False,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1 or limit > 10_000:
        raise ValueError("limit must be between 1 and 10000")
    storage = storage or _build_storage()
    stored_keys = set(_stored_artifact_keys(storage, prefix=prefix))
    active_artifacts = _active_repairable_artifact_entries(db, prefix=prefix)
    source_by_identity: dict[tuple[str, int], list[dict[str, object]]] = {}
    missing_rows: list[dict[str, object]] = []
    for entry in active_artifacts:
        storage_key = str(entry["storage_key"])
        identity = (str(entry["content_hash"]), int(entry["size_bytes"]))
        if storage_key in stored_keys:
            source_by_identity.setdefault(identity, []).append(entry)
        else:
            missing_rows.append(entry)
    repair_candidates: list[dict[str, object]] = []
    skipped_missing_rows = 0
    for missing in missing_rows:
        if len(repair_candidates) >= limit:
            break
        target_key = str(missing["storage_key"])
        identity = (str(missing["content_hash"]), int(missing["size_bytes"]))
        sources = [
            source
            for source in source_by_identity.get(identity, [])
            if str(source["storage_key"]) != target_key
        ]
        if not sources:
            skipped_missing_rows += 1
            continue
        source = sorted(sources, key=lambda item: str(item["storage_key"]))[0]
        candidate = {
            "artifact_kind": missing["artifact_kind"],
            "artifact_id": missing["artifact_id"],
            "target_storage_key": target_key,
            "source_storage_key": source["storage_key"],
            "content_hash_prefix": str(missing["content_hash"])[:16],
            "size_bytes": missing["size_bytes"],
            "repair_status": "candidate",
        }
        repair_candidates.append(candidate)

    repaired_rows: list[dict[str, object]] = []
    failed_rows: list[dict[str, object]] = []
    if apply_repairs:
        for candidate in repair_candidates:
            try:
                payload = storage.get_bytes(str(candidate["source_storage_key"]))
                actual_hash = hashlib.sha256(payload).hexdigest()
                expected_hash = _matching_full_content_hash(
                    active_artifacts,
                    artifact_id=_ledger_int(candidate.get("artifact_id")),
                    artifact_kind=_ledger_text(candidate.get("artifact_kind"), max_length=16),
                )
                if expected_hash is None or actual_hash != expected_hash:
                    raise ValueError("source payload digest mismatch")
                if len(payload) != candidate["size_bytes"]:
                    raise ValueError("source payload size mismatch")
                storage.put_bytes(str(candidate["target_storage_key"]), payload, content_type=None)
            except Exception as exc:  # noqa: BLE001 - compact operator-facing failure kind only.
                failed = dict(candidate)
                failed["repair_status"] = "failed"
                failed["error_kind"] = _repair_error_kind(exc)
                failed_rows.append(failed)
                continue
            repaired = dict(candidate)
            repaired["repair_status"] = "repaired"
            repaired_rows.append(repaired)

    return {
        "profile": "content-addressed-artifact-missing-reference-repair-executor-v1",
        "source": "active_artifact_references_with_duplicate_content_addressed_source",
        "storage_backend": type(storage).__name__,
        "prefix": prefix,
        "apply_repairs": bool(apply_repairs),
        "stored_key_count": len(stored_keys),
        "active_repairable_artifact_count": len(active_artifacts),
        "missing_repairable_artifact_count": len(missing_rows),
        "repair_candidate_limit": limit,
        "repair_candidate_count": len(repair_candidates),
        "repair_candidate_truncated": len(repair_candidates) >= limit and len(repair_candidates) < len(missing_rows),
        "skipped_missing_without_source_count": skipped_missing_rows,
        "repaired_count": len(repaired_rows),
        "failed_repair_count": len(failed_rows),
        "repair_candidates": repair_candidates,
        "repaired_rows": repaired_rows,
        "failed_rows": failed_rows,
        "execution_policy": {
            "repair_execution": bool(apply_repairs),
            "dry_run": not bool(apply_repairs),
            "payload_bytes_read": bool(apply_repairs),
            "payload_bytes_written": bool(apply_repairs),
            "db_rows_mutated": False,
            "delete_execution": False,
            "object_lock_verified": False,
        },
        "limitations": [
            "bounded_missing_reference_repair_executor",
            "repairs_only_from_existing_duplicate_payload_object",
            "source_payload_digest_verified_before_write",
            "pending_response_references_not_repaired",
            "not_general_restore_from_backup",
            "not_replica_quorum_repair",
            "not_storage_inventory_reader",
            "not_delete_execution",
            "not_object_lock_verification",
            "not_exactly_once_worker_runtime",
        ],
    }


def artifact_storage_inventory_audit_plan(
    *,
    expected_object_count: int = 1_000_000_000,
    average_key_bytes: int = 96,
    inventory_frequency: str = "daily",
    shard_count: int = 1024,
) -> dict[str, object]:
    if expected_object_count <= 0:
        raise ValueError("expected_object_count must be positive")
    if average_key_bytes <= 0:
        raise ValueError("average_key_bytes must be positive")
    if shard_count <= 0:
        raise ValueError("shard_count must be positive")
    normalized_frequency = inventory_frequency.strip().lower()
    if normalized_frequency not in {"daily", "weekly"}:
        raise ValueError("inventory_frequency must be daily or weekly")
    estimated_inventory_row_bytes = average_key_bytes + 128
    return {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-audit-plan-v1",
        "inventory_source": {
            "model": "scheduled_object_inventory_manifest",
            "frequency": normalized_frequency,
            "preferred_format": "parquet",
            "supported_formats": ["parquet", "orc", "csv"],
            "prefix_scope": "artifact-storage-prefixes",
        },
        "expected_object_count": expected_object_count,
        "average_key_bytes": average_key_bytes,
        "estimated_inventory_row_bytes": estimated_inventory_row_bytes,
        "estimated_inventory_scan_bytes": expected_object_count * estimated_inventory_row_bytes,
        "shard_count": shard_count,
        "estimated_objects_per_shard": _ceil_div(expected_object_count, shard_count),
        "required_inventory_fields": [
            "bucket",
            "key",
            "size",
            "last_modified_date",
            "etag_or_checksum",
            "storage_class",
        ],
        "offline_audit_join": {
            "left": "inventory_manifest_keys",
            "right": "active_artifact_storage_paths",
            "join_key": "storage_key",
            "outputs": [
                "orphan_candidate_keys",
                "malformed_content_addressed_keys",
                "digest_path_mismatch_candidates",
                "duplicate_storage_path_references",
            ],
        },
        "batch_operation_manifest_policy": {
            "delete_manifest_source": "approved_inventory_join_output",
            "requires_deletion_plan_digest": True,
            "requires_latest_approval": True,
            "direct_delete_from_inventory": False,
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_inventory_reader",
            "not_live_storage_listing",
            "not_cross_page_consistent_snapshot",
            "not_delete_execution",
            "not_payload_byte_compare",
        ],
    }


def artifact_storage_ocfl_lifecycle_plan(
    *,
    expected_payload_object_count: int = 1_000_000_000,
    average_payload_bytes: int = 65_536,
    inventory_segment_object_count: int = 1_000_000,
    average_inventory_entry_bytes: int = 192,
    shard_count: int = 1024,
) -> dict[str, object]:
    if expected_payload_object_count <= 0:
        raise ValueError("expected_payload_object_count must be positive")
    if average_payload_bytes <= 0:
        raise ValueError("average_payload_bytes must be positive")
    if inventory_segment_object_count <= 0:
        raise ValueError("inventory_segment_object_count must be positive")
    if average_inventory_entry_bytes <= 0:
        raise ValueError("average_inventory_entry_bytes must be positive")
    if shard_count <= 0:
        raise ValueError("shard_count must be positive")

    payload_bytes = expected_payload_object_count * average_payload_bytes
    segment_count = _ceil_div(expected_payload_object_count, inventory_segment_object_count)
    inventory_manifest_bytes = expected_payload_object_count * average_inventory_entry_bytes
    inventory_sidecar_bytes = segment_count * _OCFL_INVENTORY_DIGEST_SIDECAR_BYTES
    inventory_total_bytes = inventory_manifest_bytes + inventory_sidecar_bytes
    return {
        "profile": "ocfl-inspired-content-addressed-artifact-lifecycle-plan-v1",
        "source": "application.storage_lifecycle.artifact_storage_ocfl_lifecycle_plan",
        "lifecycle_model": "content_addressed_payload_objects_plus_sharded_ocfl_inventory_sidecars",
        "expected_payload_object_count": expected_payload_object_count,
        "average_payload_bytes": average_payload_bytes,
        "estimated_payload_bytes": payload_bytes,
        "estimated_payload_tibibytes": round(payload_bytes / (1024**4), 3),
        "inventory_segment_object_count": inventory_segment_object_count,
        "average_inventory_entry_bytes": average_inventory_entry_bytes,
        "estimated_inventory_segment_count": segment_count,
        "estimated_inventory_manifest_bytes": inventory_manifest_bytes,
        "estimated_inventory_digest_sidecar_bytes": inventory_sidecar_bytes,
        "estimated_inventory_total_bytes": inventory_total_bytes,
        "shard_count": shard_count,
        "estimated_payload_objects_per_shard": _ceil_div(expected_payload_object_count, shard_count),
        "estimated_inventory_segments_per_shard": _ceil_div(segment_count, shard_count),
        "storage_root_layout": {
            "reference": "ocfl_storage_root_and_object_inventory",
            "root_conformance_declaration": "0=ocfl_1.1",
            "payload_key_shape": [
                "get-artifacts/{sha256[0:2]}/{sha256}.{html|bin}",
                "post-artifacts/{sha256[0:2]}/{sha256}.bin",
            ],
            "inventory_segment_key_shape": "artifact-inventory/{shard_id}/{segment_id}/inventory.json",
            "inventory_digest_sidecar": "inventory.json.sha256",
            "payload_content_address_algorithm": "sha256",
            "inventory_digest_algorithm": "sha256",
        },
        "ocfl_inspired_inventory_policy": {
            "object_inventory": "sharded_inventory_segments_not_one_ocfl_object_per_payload",
            "manifest_fields": [
                "payload_digest",
                "storage_key",
                "content_length",
                "content_type_bucket",
                "active_reference_count",
                "latest_reference_at",
                "fixity_status",
            ],
            "version_policy": "immutable_payload_v1_with_capture_history_in_db_warc_wacz",
            "inventory_digest_sidecar_required": True,
            "version_directory_writes": "future_archive_package_or_inventory_segment_versions_only",
        },
        "per_payload_ocfl_object_baseline": {
            "estimated_metadata_file_count": expected_payload_object_count
            * _OCFL_PER_PAYLOAD_OBJECT_METADATA_FILE_COUNT,
            "metadata_files_per_payload_object": _OCFL_PER_PAYLOAD_OBJECT_METADATA_FILE_COUNT,
            "recommendation": "avoid_per_payload_ocfl_object_at_billion_scale",
        },
        "deletion_safety_gates": {
            "reference_profile": "content-addressed-artifact-reference-profile-v1",
            "missing_reference_profile": "s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1",
            "immutable_write_policy_audit": "content-addressed-artifact-immutable-write-policy-audit-v1",
            "deletion_plan": "content-addressed-artifact-deletion-plan-v1",
            "approval_status": "content-addressed-artifact-deletion-approval-status-v1",
            "required_before_delete": [
                "active_reference_count_zero_for_candidate_key",
                "latest_deletion_plan_decision_approved",
                "current_plan_digest_matches_latest",
                "minimum_age_or_retention_policy_satisfied",
            ],
        },
        "limitations": [
            "capacity_plan_only",
            "metadata_only",
            "not_ocfl_runtime_writer",
            "not_ocfl_validator",
            "not_per_payload_ocfl_object_layout",
            "not_storage_inventory_reader",
            "not_delete_execution",
            "payload_bytes_not_read",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def artifact_storage_wacz_fixity_inventory_plan(
    *,
    expected_capture_count: int = 1_000_000_000,
    average_archive_part_payload_bytes: int = 4_294_967_296,
    captures_per_archive_part: int = 10_000,
    average_manifest_path_bytes: int = 96,
    shard_count: int = 1024,
) -> dict[str, object]:
    if expected_capture_count <= 0:
        raise ValueError("expected_capture_count must be positive")
    if average_archive_part_payload_bytes <= 0:
        raise ValueError("average_archive_part_payload_bytes must be positive")
    if captures_per_archive_part <= 0:
        raise ValueError("captures_per_archive_part must be positive")
    if average_manifest_path_bytes <= 0:
        raise ValueError("average_manifest_path_bytes must be positive")
    if shard_count <= 0:
        raise ValueError("shard_count must be positive")

    archive_part_count = _ceil_div(expected_capture_count, captures_per_archive_part)
    archive_payload_bytes = archive_part_count * average_archive_part_payload_bytes
    fixed_tag_file_count = 4
    payload_manifest_rows = archive_part_count + fixed_tag_file_count - 1
    tag_manifest_rows = fixed_tag_file_count
    manifest_row_bytes = 64 + 2 + average_manifest_path_bytes
    return {
        "profile": "bagit-wacz-inspired-fixity-inventory-plan-v1",
        "source": "application.storage_lifecycle.artifact_storage_wacz_fixity_inventory_plan",
        "package_model": "multi_capture_wacz_archive_plus_bagit_fixity_manifests",
        "expected_capture_count": expected_capture_count,
        "captures_per_archive_part": captures_per_archive_part,
        "estimated_archive_part_count": archive_part_count,
        "average_archive_part_payload_bytes": average_archive_part_payload_bytes,
        "estimated_archive_payload_bytes": archive_payload_bytes,
        "estimated_archive_payload_tibibytes": round(archive_payload_bytes / (1024**4), 3),
        "average_manifest_path_bytes": average_manifest_path_bytes,
        "manifest_inventory": {
            "payload_manifest": "manifest-sha256.txt",
            "tag_manifest": "tagmanifest-sha256.txt",
            "checksum_algorithm": "sha256",
            "estimated_payload_manifest_rows": payload_manifest_rows,
            "estimated_tag_manifest_rows": tag_manifest_rows,
            "estimated_manifest_row_bytes": manifest_row_bytes,
            "estimated_payload_manifest_bytes": payload_manifest_rows * manifest_row_bytes,
            "estimated_tag_manifest_bytes": tag_manifest_rows * manifest_row_bytes,
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "archive_part_id_hash_or_capture_window",
            "estimated_archive_parts_per_shard": _ceil_div(archive_part_count, shard_count),
            "estimated_payload_manifest_rows_per_shard": _ceil_div(payload_manifest_rows, shard_count),
        },
        "component_inventory": {
            "archive_part_pattern": "archive/part-*.warc.gz",
            "fixed_tag_files": [
                "indexes/index.cdxj",
                "pages/pages.jsonl",
                "datapackage.json",
                "datapackage-digest.json",
            ],
            "payload_bytes_read": False,
            "artifact_paths_returned": False,
        },
        "limitations": [
            "capacity_plan_only",
            "metadata_only",
            "payload_bytes_not_read",
            "not_multi_capture_wacz_builder",
            "not_fixity_verification_runtime",
            "not_storage_inventory_reader",
            "not_zip64_validation",
            "artifact_paths_not_returned",
            "raw_urls_not_returned",
        ],
    }


def artifact_storage_immutable_write_policy_audit(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
    limit: int = 100,
) -> dict[str, object]:
    if limit < 0:
        raise ValueError("limit must be non-negative")
    storage = storage or _build_storage()
    artifact_entries = _content_addressed_artifact_entries(db, prefix=prefix)
    stored_keys = _stored_artifact_keys(storage, prefix=prefix)
    return _immutable_write_policy_audit_payload(
        storage=storage,
        prefix=prefix,
        artifact_entries=artifact_entries,
        stored_keys=stored_keys,
        limit=limit,
        profile="content-addressed-artifact-immutable-write-policy-audit-v1",
        mode="audit",
    )


def _immutable_write_policy_audit_payload(
    *,
    storage: ArtifactStorage,
    prefix: str | None,
    artifact_entries: list[dict[str, object]],
    stored_keys: list[str],
    limit: int,
    profile: str,
    mode: str,
    page_cursor: str | None = None,
    page_limit: int | None = None,
    next_cursor: object = None,
    has_more: bool | None = None,
    extra_limitations: list[str] | None = None,
) -> dict[str, object]:
    malformed_rows: list[dict[str, object]] = []
    digest_path_mismatches: list[dict[str, object]] = []
    duplicate_paths: dict[str, dict[str, object]] = {}
    content_addressed_row_count = 0
    for entry in artifact_entries:
        storage_key = str(entry["storage_key"])
        parsed = _parse_content_addressed_artifact_key(storage_key)
        if parsed is None or parsed["namespace"] != entry["namespace"]:
            malformed_rows.append(
                {
                    "artifact_kind": entry["artifact_kind"],
                    "storage_key": storage_key,
                    "reason": "malformed_content_addressed_key",
                }
            )
        else:
            content_addressed_row_count += 1
            content_hash = str(entry["content_hash"])
            path_digest = str(parsed["digest"])
            if path_digest != content_hash:
                digest_path_mismatches.append(
                    {
                        "artifact_kind": entry["artifact_kind"],
                        "storage_key": storage_key,
                        "content_hash": content_hash,
                        "path_digest": path_digest,
                        "reason": "content_hash_does_not_match_path_digest",
                    }
                )
            if parsed["shard"] != path_digest[:2]:
                malformed_rows.append(
                    {
                        "artifact_kind": entry["artifact_kind"],
                        "storage_key": storage_key,
                        "reason": "digest_shard_mismatch",
                    }
                )
        duplicate = duplicate_paths.setdefault(
            storage_key,
            {
                "storage_key": storage_key,
                "artifact_reference_count": 0,
                "artifact_kinds": set(),
                "content_hashes": set(),
            },
        )
        duplicate["artifact_reference_count"] = int(duplicate["artifact_reference_count"]) + 1
        kinds = duplicate["artifact_kinds"]
        hashes = duplicate["content_hashes"]
        if isinstance(kinds, set):
            kinds.add(entry["artifact_kind"])
        if isinstance(hashes, set):
            hashes.add(entry["content_hash"])
    duplicate_storage_path_examples = [
        {
            "storage_key": item["storage_key"],
            "artifact_reference_count": item["artifact_reference_count"],
            "artifact_kinds": sorted(item["artifact_kinds"]) if isinstance(item["artifact_kinds"], set) else [],
            "content_hashes": sorted(item["content_hashes"]) if isinstance(item["content_hashes"], set) else [],
        }
        for item in duplicate_paths.values()
        if int(item["artifact_reference_count"]) > 1
    ]
    duplicate_storage_path_examples.sort(key=lambda item: str(item["storage_key"]))

    malformed_stored_keys = [
        {
            "storage_key": key,
            "reason": "malformed_content_addressed_key",
        }
        for key in stored_keys
        if _looks_like_content_addressed_artifact_namespace(key) and _parse_content_addressed_artifact_key(key) is None
    ]
    limited_malformed_rows = malformed_rows[:limit]
    limited_digest_mismatches = digest_path_mismatches[:limit]
    limited_duplicate_paths = duplicate_storage_path_examples[:limit]
    limited_malformed_stored_keys = malformed_stored_keys[:limit]
    examples_truncated = any(
        [
            len(limited_malformed_rows) < len(malformed_rows),
            len(limited_digest_mismatches) < len(digest_path_mismatches),
            len(limited_duplicate_paths) < len(duplicate_storage_path_examples),
            len(limited_malformed_stored_keys) < len(malformed_stored_keys),
        ]
    )
    result = {
        "profile": profile,
        "mode": mode,
        "storage_backend": type(storage).__name__,
        "prefix": prefix,
        "artifact_row_count": len(artifact_entries),
        "content_addressed_row_count": content_addressed_row_count,
        "malformed_content_addressed_key_count": len(malformed_rows),
        "malformed_content_addressed_key_examples": limited_malformed_rows,
        "digest_path_mismatch_count": len(digest_path_mismatches),
        "digest_path_mismatch_examples": limited_digest_mismatches,
        "duplicate_storage_path_count": len(duplicate_storage_path_examples),
        "duplicate_storage_path_examples": limited_duplicate_paths,
        "stored_key_count": len(stored_keys),
        "malformed_stored_key_count": len(malformed_stored_keys),
        "malformed_stored_key_examples": limited_malformed_stored_keys,
        "example_limit": limit,
        "examples_truncated": examples_truncated,
        "immutable_write_policy": {
            "content_addressed_keys": "existing_key_must_not_be_overwritten",
            "local_backend": "existing_content_addressed_key_reused_without_rewrite",
            "s3_backend": "conditional_put_if_none_match_required",
        },
        "limitations": [
            "metadata_only",
            "payload_bytes_not_read",
            "no_delete_operations",
            *(extra_limitations or []),
            "not_object_lock_verification",
            "not_payload_byte_compare",
            "bounded_sample_only",
        ],
    }
    if page_limit is not None:
        result["page_cursor"] = page_cursor
        result["page_limit"] = page_limit
        result["next_cursor"] = next_cursor
        result["has_more"] = bool(has_more)
    return result


def artifact_storage_immutable_write_policy_audit_page(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
    limit: int = 100,
    cursor: str | None = None,
) -> dict[str, object]:
    if limit <= 0:
        raise ValueError("limit must be positive")
    storage = storage or _build_storage()
    page = _stored_artifact_key_page(storage, prefix=prefix, limit=limit, cursor=cursor)
    stored_keys = list(page["keys"])
    artifact_entries = _content_addressed_artifact_entries_for_candidates(db, stored_keys)
    return _immutable_write_policy_audit_payload(
        storage=storage,
        prefix=prefix,
        artifact_entries=artifact_entries,
        stored_keys=stored_keys,
        limit=limit,
        profile="content-addressed-artifact-immutable-write-policy-audit-page-v1",
        mode="audit_page",
        page_cursor=cursor,
        page_limit=limit,
        next_cursor=page["next_cursor"],
        has_more=bool(page["has_more"]),
        extra_limitations=["page_scope_only"],
    )


def _build_storage() -> ArtifactStorage:
    storage = build_artifact_storage()
    if not callable(getattr(storage, "list_keys", None)):
        raise RuntimeError(f"Artifact storage backend must implement list_keys(): {type(storage).__name__}")
    if not callable(getattr(storage, "delete_key", None)):
        raise RuntimeError(f"Artifact storage backend must implement delete_key(): {type(storage).__name__}")
    return storage


def _referenced_artifact_storage_keys(db: Session) -> set[str]:
    keys: set[str] = set()
    for model in (GetArtifact, PostArtifact):
        for row in _active_artifact_rows(db, model):
            if getattr(row, "is_deleted", False) is True:
                continue
            storage_path = getattr(row, "storage_path", None)
            if isinstance(storage_path, str) and storage_path.strip():
                keys.add(storage_path.strip())
    for row in _pending_response_body_rows(db):
        storage_path = getattr(row, "body_storage_path", None)
        if isinstance(storage_path, str) and storage_path.strip():
            keys.add(storage_path.strip())
    return keys


def _active_storage_reference_entries(db: Session, *, prefix: str | None = None) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for kind, model in (("get", GetArtifact), ("post", PostArtifact)):
        for row in _active_artifact_rows(db, model):
            if getattr(row, "is_deleted", False) is True:
                continue
            storage_path = getattr(row, "storage_path", None)
            if not isinstance(storage_path, str) or not storage_path.strip():
                continue
            storage_key = storage_path.strip()
            if prefix is not None and not storage_key.startswith(prefix):
                continue
            entries.append(
                {
                    "kind": kind,
                    "storage_key": storage_key,
                    "size_bytes": _positive_int_or_none(getattr(row, "size_bytes", None)),
                }
            )
    for row in _pending_response_body_rows(db):
        storage_path = getattr(row, "body_storage_path", None)
        if not isinstance(storage_path, str) or not storage_path.strip():
            continue
        storage_key = storage_path.strip()
        if prefix is not None and not storage_key.startswith(prefix):
            continue
        entries.append(
            {
                "kind": "pending_response",
                "storage_key": storage_key,
                "size_bytes": _positive_int_or_none(getattr(row, "body_compressed_size", None)),
            }
        )
    return entries


def _content_addressed_artifact_entries(db: Session, *, prefix: str | None) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for artifact_kind, namespace, model in (
        ("get", "get-artifacts", GetArtifact),
        ("post", "post-artifacts", PostArtifact),
    ):
        for row in _active_artifact_rows(db, model):
            if getattr(row, "is_deleted", False) is True:
                continue
            storage_path = getattr(row, "storage_path", None)
            content_hash = _normalized_sha256_hex(getattr(row, "content_hash", None))
            if not isinstance(storage_path, str) or not storage_path.strip() or content_hash is None:
                continue
            storage_key = storage_path.strip()
            if prefix is not None and not storage_key.startswith(prefix):
                continue
            entries.append(
                {
                    "artifact_kind": artifact_kind,
                    "namespace": namespace,
                    "storage_key": storage_key,
                    "content_hash": content_hash,
                }
            )
    return entries


def _active_repairable_artifact_entries(db: Session, *, prefix: str | None = None) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for artifact_kind, model in (("get", GetArtifact), ("post", PostArtifact)):
        for row in _active_artifact_rows(db, model):
            if getattr(row, "is_deleted", False) is True:
                continue
            storage_path = getattr(row, "storage_path", None)
            content_hash = _normalized_sha256_hex(getattr(row, "content_hash", None))
            size_bytes = _positive_int_or_none(getattr(row, "size_bytes", None))
            artifact_id = getattr(row, "id", None)
            if (
                not isinstance(storage_path, str)
                or not storage_path.strip()
                or content_hash is None
                or size_bytes is None
                or not isinstance(artifact_id, int)
                or isinstance(artifact_id, bool)
            ):
                continue
            storage_key = storage_path.strip()
            if prefix is not None and not storage_key.startswith(prefix):
                continue
            entries.append(
                {
                    "artifact_kind": artifact_kind,
                    "artifact_id": artifact_id,
                    "storage_key": storage_key,
                    "content_hash": content_hash,
                    "size_bytes": size_bytes,
                }
            )
    return entries


def _matching_full_content_hash(
    entries: list[dict[str, object]],
    *,
    artifact_id: int | None,
    artifact_kind: str | None,
) -> str | None:
    if artifact_id is None or artifact_kind is None:
        return None
    for entry in entries:
        if entry.get("artifact_id") == artifact_id and entry.get("artifact_kind") == artifact_kind:
            content_hash = entry.get("content_hash")
            return content_hash if isinstance(content_hash, str) else None
    return None


def _repair_error_kind(exc: Exception) -> str:
    if isinstance(exc, FileNotFoundError):
        return "source_missing"
    if isinstance(exc, ValueError):
        message = str(exc).lower()
        if "digest" in message:
            return "source_digest_mismatch"
        if "size" in message:
            return "source_size_mismatch"
    return type(exc).__name__[:80]


def _active_content_addressed_payload_entries(db: Session) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for artifact_kind, model in (("get", GetArtifact), ("post", PostArtifact)):
        for row in _active_artifact_rows(db, model):
            if getattr(row, "is_deleted", False) is True:
                continue
            content_hash = _normalized_sha256_hex(getattr(row, "content_hash", None))
            artifact_id = getattr(row, "id", None)
            if content_hash is None or not isinstance(artifact_id, int) or isinstance(artifact_id, bool):
                continue
            entries.append(
                {
                    "artifact_kind": artifact_kind,
                    "artifact_id": artifact_id,
                    "payload_digest": content_hash,
                    "size_bytes": _positive_int_or_none(getattr(row, "size_bytes", None)),
                    "content_type_bucket": _content_type_code_bucket(getattr(row, "content_type_code", None)),
                }
            )
    return entries


def _active_content_addressed_payload_verification_entries(db: Session) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for artifact_kind, model in (("get", GetArtifact), ("post", PostArtifact)):
        for row in _active_artifact_rows(db, model):
            if getattr(row, "is_deleted", False) is True:
                continue
            content_hash = _normalized_sha256_hex(getattr(row, "content_hash", None))
            storage_path = getattr(row, "storage_path", None)
            artifact_id = getattr(row, "id", None)
            if content_hash is None or not isinstance(storage_path, str) or not storage_path.strip():
                continue
            entries.append(
                {
                    "artifact_kind": artifact_kind,
                    "artifact_id": artifact_id if isinstance(artifact_id, int) and not isinstance(artifact_id, bool) else 0,
                    "storage_key": storage_path.strip(),
                    "payload_digest": content_hash,
                    "size_bytes": _positive_int_or_none(getattr(row, "size_bytes", None)),
                    "content_type_bucket": _content_type_code_bucket(getattr(row, "content_type_code", None)),
                }
            )
    return entries


def _content_addressed_artifact_entries_for_candidates(db: Session, candidate_keys: list[str]) -> list[dict[str, object]]:
    keys = {key.strip() for key in candidate_keys if isinstance(key, str) and key.strip()}
    if not keys:
        return []
    entries: list[dict[str, object]] = []
    for artifact_kind, namespace, model in (
        ("get", "get-artifacts", GetArtifact),
        ("post", "post-artifacts", PostArtifact),
    ):
        for row in db.query(model).filter(model.storage_path.in_(keys), model.is_deleted.is_(False)).all():
            storage_path = getattr(row, "storage_path", None)
            content_hash = _normalized_sha256_hex(getattr(row, "content_hash", None))
            if not isinstance(storage_path, str) or not storage_path.strip() or content_hash is None:
                continue
            entries.append(
                {
                    "artifact_kind": artifact_kind,
                    "namespace": namespace,
                    "storage_key": storage_path.strip(),
                    "content_hash": content_hash,
                }
            )
    return entries


def _parse_content_addressed_artifact_key(key: str) -> dict[str, str] | None:
    match = _CONTENT_ADDRESSED_KEY_RE.search(key.strip())
    if match is None:
        return None
    return match.groupdict()


def _looks_like_content_addressed_artifact_namespace(key: str) -> bool:
    return "get-artifacts/" in key or "post-artifacts/" in key


def _normalized_sha256_hex(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if len(normalized) != 64 or any(char not in "0123456789abcdef" for char in normalized):
        return None
    return normalized


def _normalize_sample_day(value: str | None) -> date:
    if value is None:
        return datetime.now(timezone.utc).date()
    if not isinstance(value, str) or not value.strip():
        raise ValueError("sample_day must be an ISO date")
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        try:
            return datetime.strptime(value.strip(), "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValueError("sample_day must be an ISO date") from exc
    return parsed.date()


def _deterministic_sample_score(seed: str, digest: str) -> float:
    sample_digest = hashlib.sha256(f"{seed}:{digest}".encode("utf-8")).hexdigest()
    return int(sample_digest[:16], 16) / float(16**16)


def _rolling_rescan_bucket(digest: str, interval_days: int) -> int:
    return int(hashlib.sha256(f"rolling:{digest}".encode("utf-8")).hexdigest()[:16], 16) % interval_days


def _sample_score_bucket(score: float) -> str:
    if score < 0.001:
        return "lt_0_001"
    if score < 0.01:
        return "lt_0_01"
    if score < 0.1:
        return "lt_0_1"
    return "gte_0_1"


def _byte_size_bucket(value: object) -> str:
    size = _positive_int_or_none(value)
    if size is None:
        return "unknown"
    if size < 1024:
        return "lt_1KiB"
    if size < 1024 * 1024:
        return "lt_1MiB"
    if size < 1024 * 1024 * 1024:
        return "lt_1GiB"
    return "gte_1GiB"


def _content_type_code_bucket(value: object) -> str:
    if isinstance(value, bool) or value is None:
        return "unknown"
    if isinstance(value, int):
        return f"content_type_code:{value}"
    return "unknown"


def _referenced_artifact_storage_keys_for_candidates(db: Session, candidate_keys: list[str]) -> set[str]:
    keys = {key.strip() for key in candidate_keys if isinstance(key, str) and key.strip()}
    if not keys:
        return set()
    referenced: set[str] = set()
    for row in (
        db.query(GetArtifact)
        .filter(GetArtifact.storage_path.in_(keys), GetArtifact.is_deleted.is_(False))
        .all()
    ):
        storage_path = getattr(row, "storage_path", None)
        if isinstance(storage_path, str) and storage_path.strip():
            referenced.add(storage_path.strip())
    for row in (
        db.query(PostArtifact)
        .filter(PostArtifact.storage_path.in_(keys), PostArtifact.is_deleted.is_(False))
        .all()
    ):
        storage_path = getattr(row, "storage_path", None)
        if isinstance(storage_path, str) and storage_path.strip():
            referenced.add(storage_path.strip())
    for row in db.query(PendingNetworkResponse).filter(PendingNetworkResponse.body_storage_path.in_(keys)).all():
        storage_path = getattr(row, "body_storage_path", None)
        if isinstance(storage_path, str) and storage_path.strip():
            referenced.add(storage_path.strip())
    return referenced


def _empty_reference_cluster() -> dict[str, int | set[int]]:
    return {
        "get": 0,
        "post": 0,
        "pending_response": 0,
        "get_bytes": 0,
        "post_bytes": 0,
        "pending_response_bytes": 0,
        "active_bytes": 0,
        "unknown_size": 0,
        "distinct_sizes": set(),
    }


def _positive_int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _optional_non_negative_float(value: object, *, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a non-negative finite number")
    normalized = float(value)
    if normalized < 0 or not math.isfinite(normalized):
        raise ValueError(f"{field_name} must be a non-negative finite number")
    return normalized


def _required_non_negative_float(value: object, *, field_name: str) -> float:
    parsed = _optional_non_negative_float(value, field_name=field_name)
    if parsed is None:
        raise ValueError(f"{field_name} must be a non-negative finite number")
    return parsed


def _required_compact_text(value: object, *, field_name: str, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} is required")
    return value.strip()[:max_length]


def _optional_compact_text(value: object, *, max_length: int) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not normalized:
        return None
    return normalized[:max_length]


def _optional_iso_datetime(value: object, *, field_name: str) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _normalize_datetime(value)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be an ISO datetime")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an ISO datetime") from exc
    return _normalize_datetime(parsed)


def _required_iso_datetime(value: object, *, field_name: str) -> datetime:
    parsed = _optional_iso_datetime(value, field_name=field_name)
    if parsed is None:
        raise ValueError(f"{field_name} must be an ISO datetime")
    return parsed


def _artifact_storage_price_version_key(
    *,
    provider: str,
    storage_backend: str,
    storage_class: str,
    region: str | None,
    price_version: str,
    currency: str,
    storage_price_usd_per_gib_month: float,
    request_price_usd_per_million_operations: float,
    inventory_scan_price_usd_per_million_objects: float,
    fixity_read_price_usd_per_gib: float,
    effective_from: datetime | None,
    effective_to: datetime | None,
) -> str:
    payload = {
        "provider": provider,
        "storage_backend": storage_backend,
        "storage_class": storage_class,
        "region": region,
        "price_version": price_version,
        "currency": currency,
        "storage_price_usd_per_gib_month": round(float(storage_price_usd_per_gib_month), 10),
        "request_price_usd_per_million_operations": round(float(request_price_usd_per_million_operations), 10),
        "inventory_scan_price_usd_per_million_objects": round(
            float(inventory_scan_price_usd_per_million_objects), 10
        ),
        "fixity_read_price_usd_per_gib": round(float(fixity_read_price_usd_per_gib), 10),
        "effective_from": effective_from.isoformat() if effective_from is not None else None,
        "effective_to": effective_to.isoformat() if effective_to is not None else None,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    return f"artifact-storage-price:{digest}"


def _artifact_storage_billing_reconciliation_key(
    *,
    provider: str,
    storage_backend: str,
    storage_class: str,
    region: str | None,
    currency: str,
    billing_period_start: datetime,
    billing_period_end: datetime,
    provider_billed_cost: float,
    ledger_estimated_cost: float,
    price_version_counts: dict[str, int],
    observed_storage_bytes_total: int,
    observed_request_operation_count: int,
    observed_inventory_scan_object_count: int,
    observed_fixity_read_bytes_total: int,
) -> str:
    payload = {
        "provider": provider,
        "storage_backend": storage_backend,
        "storage_class": storage_class,
        "region": region,
        "currency": currency,
        "billing_period_start": billing_period_start.isoformat(),
        "billing_period_end": billing_period_end.isoformat(),
        "provider_billed_cost": round(float(provider_billed_cost), 10),
        "ledger_estimated_cost": round(float(ledger_estimated_cost), 10),
        "price_version_counts": price_version_counts,
        "observed_storage_bytes_total": observed_storage_bytes_total,
        "observed_request_operation_count": observed_request_operation_count,
        "observed_inventory_scan_object_count": observed_inventory_scan_object_count,
        "observed_fixity_read_bytes_total": observed_fixity_read_bytes_total,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    return f"artifact-storage-billing-reconciliation:{digest}"


def _artifact_storage_cost_allocation_key(
    *,
    reconciliation_key_hash_prefix: str | None,
    provider: str,
    cost_scope_kind: str,
    cost_scope_hash_prefix: str,
    allocation_basis: str,
    allocation_ratio: float,
    billing_period_start: datetime,
    billing_period_end: datetime,
    source_cost: float,
) -> str:
    payload = {
        "reconciliation_key_hash_prefix": reconciliation_key_hash_prefix,
        "provider": provider,
        "cost_scope_kind": cost_scope_kind,
        "cost_scope_hash_prefix": cost_scope_hash_prefix,
        "allocation_basis": allocation_basis,
        "allocation_ratio": round(float(allocation_ratio), 10),
        "billing_period_start": billing_period_start.isoformat(),
        "billing_period_end": billing_period_end.isoformat(),
        "source_cost": round(float(source_cost), 10),
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    return f"artifact-storage-cost-allocation:{digest}"


def _artifact_storage_cost_allocation_rule_key(
    *,
    provider: str | None,
    cost_scope_kind: str,
    cost_scope_hash_prefix: str,
    allocation_basis: str,
    allocation_ratio: float,
    effective_from: datetime | None,
    effective_to: datetime | None,
) -> str:
    payload = {
        "provider": provider,
        "cost_scope_kind": cost_scope_kind,
        "cost_scope_hash_prefix": cost_scope_hash_prefix,
        "allocation_basis": allocation_basis,
        "allocation_ratio": round(float(allocation_ratio), 10),
        "effective_from": effective_from.isoformat() if isinstance(effective_from, datetime) else None,
        "effective_to": effective_to.isoformat() if isinstance(effective_to, datetime) else None,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    return f"artifact-storage-cost-allocation-rule:{digest}"


def _artifact_storage_cost_allocation_rules_for_reconciliation(
    db: Session,
    *,
    provider: str,
    period_start: datetime,
    limit: int,
) -> list[ArtifactStorageCostAllocationRule]:
    rows = (
        db.query(ArtifactStorageCostAllocationRule)
        .filter(ArtifactStorageCostAllocationRule.rule_status == "active")
        .order_by(ArtifactStorageCostAllocationRule.created_at.desc())
        .limit(limit + 1)
        .all()
    )
    selected: list[ArtifactStorageCostAllocationRule] = []
    for row in rows:
        row_provider = getattr(row, "provider", None)
        if row_provider is not None and row_provider != provider:
            continue
        effective_from = getattr(row, "effective_from", None)
        effective_to = getattr(row, "effective_to", None)
        if isinstance(effective_from, datetime) and _normalize_datetime(effective_from) > period_start:
            continue
        if isinstance(effective_to, datetime) and _normalize_datetime(effective_to) <= period_start:
            continue
        selected.append(row)
        if len(selected) >= limit:
            break
    return selected


def _artifact_storage_invoice_line_summary_key(
    *,
    provider: str,
    storage_backend: str,
    storage_class: str,
    region: str | None,
    currency: str,
    billing_period_start: datetime,
    billing_period_end: datetime,
    invoice_line_kind: str,
    usage_unit: str,
    usage_quantity: float,
    billed_cost: float,
    invoice_source_hash_prefix: str | None,
    invoice_line_identifier_hash_prefix: str | None,
) -> str:
    payload = {
        "provider": provider,
        "storage_backend": storage_backend,
        "storage_class": storage_class,
        "region": region,
        "currency": currency,
        "billing_period_start": billing_period_start.isoformat(),
        "billing_period_end": billing_period_end.isoformat(),
        "invoice_line_kind": invoice_line_kind,
        "usage_unit": usage_unit,
        "usage_quantity": round(float(usage_quantity), 10),
        "billed_cost": round(float(billed_cost), 10),
        "invoice_source_hash_prefix": invoice_source_hash_prefix,
        "invoice_line_identifier_hash_prefix": invoice_line_identifier_hash_prefix,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    return f"artifact-storage-invoice-line-summary:{digest}"


def _optional_hash_prefix(value: str | None) -> str | None:
    text = _optional_compact_text(value, max_length=255)
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _select_artifact_storage_reconciliation_for_allocation(
    db: Session,
    *,
    reconciliation_key_hash_prefix: str | None,
    provider: str | None,
) -> ArtifactStorageBillingReconciliation | None:
    query = db.query(ArtifactStorageBillingReconciliation)
    provider_value = _optional_compact_text(provider, max_length=64)
    if provider_value is not None:
        query = query.filter(ArtifactStorageBillingReconciliation.provider == provider_value.lower())
    rows = query.order_by(ArtifactStorageBillingReconciliation.created_at.desc()).limit(100).all()
    hash_prefix_value = _optional_compact_text(reconciliation_key_hash_prefix, max_length=16)
    if hash_prefix_value is None:
        return rows[0] if rows else None
    for row in rows:
        key = getattr(row, "reconciliation_key", "") or ""
        if hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16] == hash_prefix_value:
            return row
    return None


def _artifact_storage_price_rows_for_reconciliation(
    db: Session,
    *,
    provider: str,
    storage_backend: str,
    storage_class: str,
    region: str | None,
    period_start: datetime,
    limit: int,
) -> list[ArtifactStoragePriceVersion]:
    query = db.query(ArtifactStoragePriceVersion).filter(
        ArtifactStoragePriceVersion.provider == provider,
        ArtifactStoragePriceVersion.storage_backend == storage_backend,
        ArtifactStoragePriceVersion.storage_class == storage_class,
        ArtifactStoragePriceVersion.status == "active",
    )
    if region is not None:
        query = query.filter(ArtifactStoragePriceVersion.region == region)
    rows = query.order_by(ArtifactStoragePriceVersion.created_at.desc()).limit(limit).all()
    selected: list[ArtifactStoragePriceVersion] = []
    for row in rows:
        effective_from = getattr(row, "effective_from", None)
        effective_to = getattr(row, "effective_to", None)
        if isinstance(effective_from, datetime) and _normalize_datetime(effective_from) > period_start:
            continue
        if isinstance(effective_to, datetime) and _normalize_datetime(effective_to) <= period_start:
            continue
        selected.append(row)
    return selected


def _serialize_artifact_storage_price_version(row: ArtifactStoragePriceVersion) -> dict[str, object]:
    key = getattr(row, "price_version_key", "") or ""
    effective_from = getattr(row, "effective_from", None)
    effective_to = getattr(row, "effective_to", None)
    return {
        "price_version_key_hash_prefix": hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16],
        "provider": getattr(row, "provider", None),
        "storage_backend": getattr(row, "storage_backend", None),
        "storage_class": getattr(row, "storage_class", None),
        "region": getattr(row, "region", None),
        "price_version": getattr(row, "price_version", None),
        "currency": getattr(row, "currency", None),
        "storage_price_usd_per_gib_month": getattr(row, "storage_price_usd_per_gib_month", 0.0),
        "request_price_usd_per_million_operations": getattr(row, "request_price_usd_per_million_operations", 0.0),
        "inventory_scan_price_usd_per_million_objects": getattr(
            row,
            "inventory_scan_price_usd_per_million_objects",
            0.0,
        ),
        "fixity_read_price_usd_per_gib": getattr(row, "fixity_read_price_usd_per_gib", 0.0),
        "effective_from": effective_from.isoformat() if isinstance(effective_from, datetime) else None,
        "effective_to": effective_to.isoformat() if isinstance(effective_to, datetime) else None,
        "status": getattr(row, "status", None),
        "source": getattr(row, "source", None),
    }


def _serialize_artifact_storage_billing_reconciliation(
    row: ArtifactStorageBillingReconciliation,
) -> dict[str, object]:
    key = getattr(row, "reconciliation_key", "") or ""
    period_start = getattr(row, "billing_period_start", None)
    period_end = getattr(row, "billing_period_end", None)
    reconciliation_json = getattr(row, "reconciliation_json", None)
    if not isinstance(reconciliation_json, dict):
        reconciliation_json = {}
    return {
        "reconciliation_key_hash_prefix": hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16],
        "provider": getattr(row, "provider", None),
        "storage_backend": getattr(row, "storage_backend", None),
        "storage_class": getattr(row, "storage_class", None),
        "region": getattr(row, "region", None),
        "currency": getattr(row, "currency", None),
        "billing_period_start": period_start.isoformat() if isinstance(period_start, datetime) else None,
        "billing_period_end": period_end.isoformat() if isinstance(period_end, datetime) else None,
        "provider_billed_cost": getattr(row, "provider_billed_cost", 0.0),
        "ledger_estimated_cost": getattr(row, "ledger_estimated_cost", 0.0),
        "cost_delta": getattr(row, "cost_delta", 0.0),
        "cost_delta_ratio": getattr(row, "cost_delta_ratio", None),
        "price_version_count": getattr(row, "price_version_count", 0),
        "missing_price_count": getattr(row, "missing_price_count", 0),
        "observed_storage_bytes_total": getattr(row, "observed_storage_bytes_total", 0),
        "observed_request_operation_count": getattr(row, "observed_request_operation_count", 0),
        "observed_inventory_scan_object_count": getattr(row, "observed_inventory_scan_object_count", 0),
        "observed_fixity_read_bytes_total": getattr(row, "observed_fixity_read_bytes_total", 0),
        "reconciliation_status": getattr(row, "reconciliation_status", None),
        "source": getattr(row, "source", None),
        "price_version_counts": (
            reconciliation_json.get("price_version_counts")
            if isinstance(reconciliation_json.get("price_version_counts"), dict)
            else {}
        ),
        "provider_billed_cost_source": reconciliation_json.get("provider_billed_cost_source"),
        "invoice_line_summary_count": int(reconciliation_json.get("invoice_line_summary_count") or 0),
        "invoice_line_summary_billed_cost_total": float(
            reconciliation_json.get("invoice_line_summary_billed_cost_total") or 0.0
        ),
        "provider_invoice_line_items_returned": False,
        "raw_storage_keys_returned": False,
    }


def _serialize_artifact_storage_invoice_line_summary(row: ArtifactStorageInvoiceLineSummary) -> dict[str, object]:
    key = getattr(row, "invoice_line_key", "") or ""
    period_start = getattr(row, "billing_period_start", None)
    period_end = getattr(row, "billing_period_end", None)
    return {
        "invoice_line_key_hash_prefix": hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16],
        "invoice_source_hash_prefix": getattr(row, "invoice_source_hash_prefix", None),
        "invoice_line_identifier_hash_prefix": getattr(row, "invoice_line_identifier_hash_prefix", None),
        "provider": getattr(row, "provider", None),
        "storage_backend": getattr(row, "storage_backend", None),
        "storage_class": getattr(row, "storage_class", None),
        "region": getattr(row, "region", None),
        "currency": getattr(row, "currency", None),
        "billing_period_start": period_start.isoformat() if isinstance(period_start, datetime) else None,
        "billing_period_end": period_end.isoformat() if isinstance(period_end, datetime) else None,
        "invoice_line_kind": getattr(row, "invoice_line_kind", None),
        "usage_unit": getattr(row, "usage_unit", None),
        "usage_quantity": getattr(row, "usage_quantity", 0.0),
        "billed_cost": getattr(row, "billed_cost", 0.0),
        "line_status": getattr(row, "line_status", None),
        "source": getattr(row, "source", None),
        "raw_invoice_line_identifier_returned": False,
        "raw_invoice_source_identifier_returned": False,
        "provider_sku_returned": False,
        "raw_storage_keys_returned": False,
        "raw_urls_returned": False,
    }


def _serialize_artifact_storage_cost_allocation_rule(row: ArtifactStorageCostAllocationRule) -> dict[str, object]:
    key = getattr(row, "rule_key", "") or ""
    effective_from = getattr(row, "effective_from", None)
    effective_to = getattr(row, "effective_to", None)
    return {
        "rule_key_hash_prefix": hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16],
        "provider": getattr(row, "provider", None),
        "cost_scope_kind": getattr(row, "cost_scope_kind", None),
        "cost_scope_hash_prefix": getattr(row, "cost_scope_hash_prefix", None),
        "allocation_basis": getattr(row, "allocation_basis", None),
        "allocation_ratio": getattr(row, "allocation_ratio", 0.0),
        "effective_from": effective_from.isoformat() if isinstance(effective_from, datetime) else None,
        "effective_to": effective_to.isoformat() if isinstance(effective_to, datetime) else None,
        "rule_status": getattr(row, "rule_status", None),
        "source": getattr(row, "source", None),
        "raw_cost_scope_identifier_returned": False,
        "raw_storage_keys_returned": False,
    }


def _serialize_artifact_storage_cost_allocation(row: ArtifactStorageCostAllocation) -> dict[str, object]:
    key = getattr(row, "allocation_key", "") or ""
    period_start = getattr(row, "billing_period_start", None)
    period_end = getattr(row, "billing_period_end", None)
    return {
        "allocation_key_hash_prefix": hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16],
        "reconciliation_key_hash_prefix": getattr(row, "reconciliation_key_hash_prefix", None),
        "provider": getattr(row, "provider", None),
        "storage_backend": getattr(row, "storage_backend", None),
        "storage_class": getattr(row, "storage_class", None),
        "region": getattr(row, "region", None),
        "currency": getattr(row, "currency", None),
        "billing_period_start": period_start.isoformat() if isinstance(period_start, datetime) else None,
        "billing_period_end": period_end.isoformat() if isinstance(period_end, datetime) else None,
        "cost_scope_kind": getattr(row, "cost_scope_kind", None),
        "cost_scope_hash_prefix": getattr(row, "cost_scope_hash_prefix", None),
        "allocation_basis": getattr(row, "allocation_basis", None),
        "allocation_ratio": getattr(row, "allocation_ratio", 0.0),
        "allocated_cost": getattr(row, "allocated_cost", 0.0),
        "source_cost": getattr(row, "source_cost", 0.0),
        "allocation_status": getattr(row, "allocation_status", None),
        "source": getattr(row, "source", None),
        "raw_cost_scope_identifier_returned": False,
        "provider_invoice_line_items_returned": False,
        "raw_storage_keys_returned": False,
    }


def _round_cost(value: float) -> float:
    return round(value, 6)


def _artifact_storage_price_estimate_summary(
    *,
    observed_storage_bytes_total: int,
    observed_object_count_total: int,
    fixity_work_attempt_count_total: int,
    fixity_result_count: int,
    fixity_payload_bytes_read_total: int,
    inventory_row_scan_count_total: int,
    inventory_object_count_total: int,
    storage_price_usd_per_gib_month: float | None,
    request_price_usd_per_million_operations: float | None,
    inventory_scan_price_usd_per_million_objects: float | None,
    fixity_read_price_usd_per_gib: float | None,
) -> dict[str, object]:
    supplied_prices = {
        "storage_price_usd_per_gib_month": storage_price_usd_per_gib_month,
        "request_price_usd_per_million_operations": request_price_usd_per_million_operations,
        "inventory_scan_price_usd_per_million_objects": inventory_scan_price_usd_per_million_objects,
        "fixity_read_price_usd_per_gib": fixity_read_price_usd_per_gib,
    }
    estimate_available = any(value is not None for value in supplied_prices.values())
    storage_gib_month = observed_storage_bytes_total / float(1024**3)
    request_operation_count = (
        observed_object_count_total
        + fixity_work_attempt_count_total
        + fixity_result_count
        + inventory_row_scan_count_total
    )
    fixity_read_gib = fixity_payload_bytes_read_total / float(1024**3)
    storage_cost = (
        storage_gib_month * storage_price_usd_per_gib_month
        if storage_price_usd_per_gib_month is not None
        else 0.0
    )
    request_cost = (
        request_operation_count / 1_000_000.0 * request_price_usd_per_million_operations
        if request_price_usd_per_million_operations is not None
        else 0.0
    )
    inventory_scan_cost = (
        inventory_object_count_total / 1_000_000.0 * inventory_scan_price_usd_per_million_objects
        if inventory_scan_price_usd_per_million_objects is not None
        else 0.0
    )
    fixity_read_cost = (
        fixity_read_gib * fixity_read_price_usd_per_gib
        if fixity_read_price_usd_per_gib is not None
        else 0.0
    )
    return {
        "profile": "artifact-storage-cost-price-estimate-summary-v1",
        "estimate_available": estimate_available,
        "currency": "USD",
        "authoritative_price_table": False,
        "operator_supplied_price_estimate": estimate_available,
        "supplied_prices": supplied_prices,
        "estimated_storage_gib_month": storage_gib_month,
        "estimated_storage_cost_usd": _round_cost(storage_cost),
        "estimated_request_operation_count": request_operation_count,
        "estimated_request_operation_cost_usd": _round_cost(request_cost),
        "estimated_inventory_scan_object_count": inventory_object_count_total,
        "estimated_inventory_scan_cost_usd": _round_cost(inventory_scan_cost),
        "estimated_fixity_read_gib": fixity_read_gib,
        "estimated_fixity_read_cost_usd": _round_cost(fixity_read_cost),
        "estimated_total_cost_usd": _round_cost(storage_cost + request_cost + inventory_scan_cost + fixity_read_cost),
        "limitations": [
            "operator_supplied_price_estimate_only",
            "not_authoritative_cloud_billing",
            "not_provider_invoice_ingest",
            "not_cost_allocation_ledger",
            "not_bound_to_price_version_ledger",
        ],
    }


def _object_lock_support_status(value: object) -> str:
    if value is True:
        return "supported"
    if value is False:
        return "unsupported"
    if isinstance(value, str):
        normalized = value.strip().lower().replace("-", "_")
        if normalized in {"true", "supported", "available", "enabled"}:
            return "supported"
        if normalized in {"false", "unsupported", "not_supported", "disabled"}:
            return "unsupported"
    return "unknown"


def _safe_object_lock_metadata(object_lock_reader, storage_key: str) -> dict[str, object]:
    try:
        metadata = object_lock_reader(storage_key)
    except FileNotFoundError:
        return {
            "profile": "artifact-storage-object-lock-object-metadata-v1",
            "verification_status": "missing_object",
            "object_lock_status": "missing",
            "error_kind": "missing_object",
        }
    except Exception as exc:
        return {
            "profile": "artifact-storage-object-lock-object-metadata-v1",
            "verification_status": "read_error",
            "object_lock_status": "unknown",
            "error_kind": type(exc).__name__[:80],
        }
    if not isinstance(metadata, dict):
        return {
            "profile": "artifact-storage-object-lock-object-metadata-v1",
            "verification_status": "read_error",
            "object_lock_status": "unknown",
            "error_kind": "invalid_metadata_response",
        }
    return metadata


def _compact_metadata_text(value: object, *, default: str | None) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return default
    normalized = value.strip().lower().replace("-", "_")
    return normalized[:80]


def _increment_count(counts: dict[str, int], key: str | None) -> None:
    normalized = key if isinstance(key, str) and key else "unknown"
    counts[normalized] = counts.get(normalized, 0) + 1


def _reference_profile_counts(reference_profile: dict[str, object]) -> dict[str, object]:
    return {
        "profile": reference_profile.get("profile"),
        "active_reference_count": reference_profile.get("active_reference_count", 0),
        "pending_response_reference_count": reference_profile.get("pending_response_reference_count", 0),
        "active_reference_bytes": reference_profile.get("active_reference_bytes", 0),
        "distinct_referenced_storage_bytes": reference_profile.get("distinct_referenced_storage_bytes", 0),
        "unknown_size_reference_count": reference_profile.get("unknown_size_reference_count", 0),
        "distinct_storage_key_count": reference_profile.get("distinct_storage_key_count", 0),
        "multi_reference_key_count": reference_profile.get("multi_reference_key_count", 0),
        "top_referenced_key_limit": reference_profile.get("top_referenced_key_limit", 0),
        "top_referenced_key_count": reference_profile.get("top_referenced_key_count", 0),
        "top_referenced_key_truncated": reference_profile.get("top_referenced_key_truncated", False),
    }


def _ceil_div(numerator: int, denominator: int) -> int:
    return (numerator + denominator - 1) // denominator


def _distinct_storage_bytes(counts: dict[str, int | set[int]]) -> int:
    sizes = counts.get("distinct_sizes")
    if not isinstance(sizes, set) or not sizes:
        return 0
    return max(size for size in sizes if isinstance(size, int))


def _active_artifact_rows(db: Session, model: type) -> list[object]:
    return db.query(model).filter(model.is_deleted.is_(False)).all()


def _generated_site_crawler_payload_rows(db: Session) -> list[object]:
    return db.query(GeneratedSiteCrawlerPayload).all()


def _payload_contract_findings(row: object, *, expected: dict[str, str]) -> list[str]:
    findings: list[str] = []
    for field_name, expected_value in expected.items():
        actual = getattr(row, field_name, None)
        if actual in (None, ""):
            findings.append(f"missing_{field_name}")
        elif actual != expected_value:
            findings.append(f"unexpected_{field_name}")
    return findings


def _record_payload_contract_counts(
    *,
    source_counts: dict[str, int],
    payload_kind_counts: dict[str, int],
    payload_role_counts: dict[str, int],
    backend_counts: dict[str, int],
    hash_algorithm_counts: dict[str, int],
    finding_counts: dict[str, int],
    source: str,
    row: object,
    findings: list[str],
) -> None:
    _increment_count(source_counts, source)
    _increment_count(payload_kind_counts, _compact_contract_value(getattr(row, "payload_kind", None)))
    _increment_count(payload_role_counts, _compact_contract_value(getattr(row, "payload_role", None)))
    _increment_count(backend_counts, _compact_contract_value(getattr(row, "payload_storage_backend", None)))
    _increment_count(hash_algorithm_counts, _compact_contract_value(getattr(row, "payload_hash_algorithm", None)))
    for finding in findings:
        _increment_count(finding_counts, finding)


def _artifact_payload_contract_row_profile(source: str, row: object, findings: list[str]) -> dict[str, object]:
    storage_path = getattr(row, "storage_path", None)
    return {
        "source": source,
        "id": getattr(row, "id", None),
        "payload_kind": _compact_contract_value(getattr(row, "payload_kind", None)),
        "payload_role": _compact_contract_value(getattr(row, "payload_role", None)),
        "payload_storage_backend": _compact_contract_value(getattr(row, "payload_storage_backend", None)),
        "payload_hash_algorithm": _compact_contract_value(getattr(row, "payload_hash_algorithm", None)),
        "storage_key_hash_prefix": _storage_key_hash_prefix(storage_path),
        "size_bucket": _storage_size_bucket(getattr(row, "size_bytes", None)),
        "findings": findings,
    }


def _generated_payload_contract_row_profile(row: object, findings: list[str]) -> dict[str, object]:
    return {
        "source": "generated_site_crawler_payloads",
        "id": getattr(row, "id", None),
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "generated_run_id": getattr(row, "generated_run_id", None),
        "payload_kind": _compact_contract_value(getattr(row, "payload_kind", None)),
        "payload_role": _compact_contract_value(getattr(row, "payload_role", None)),
        "payload_storage_backend": _compact_contract_value(getattr(row, "payload_storage_backend", None)),
        "payload_hash_algorithm": _compact_contract_value(getattr(row, "payload_hash_algorithm", None)),
        "storage_decision": _compact_contract_value(getattr(row, "storage_decision", None)),
        "decision_reason": _compact_contract_value(getattr(row, "decision_reason", None)),
        "has_payload_storage_key": bool(getattr(row, "payload_storage_key", None)),
        "payload_digest_prefix": _digest_prefix(getattr(row, "payload_digest", None)),
        "size_bucket": _storage_size_bucket(getattr(row, "payload_size_bytes", None)),
        "findings": findings,
    }


def _compact_contract_value(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return "missing"
    text = value.strip()
    if len(text) > 80 or any(character.isspace() for character in text):
        return "other"
    return text


def _storage_key_hash_prefix(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()[:16]


def _digest_prefix(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().removeprefix("sha256:")[:16]


def _storage_size_bucket(value: object) -> str:
    size = _positive_int_or_none(value)
    if size is None:
        return "unknown"
    if size <= 1024:
        return "le_1KiB"
    if size <= 65_536:
        return "le_64KiB"
    if size <= 1_048_576:
        return "le_1MiB"
    if size <= 16_777_216:
        return "le_16MiB"
    return "gt_16MiB"


def _artifact_rows(db: Session, model: type) -> list[object]:
    return db.query(model).all()


def _pending_response_body_rows(db: Session) -> list[object]:
    return db.query(PendingNetworkResponse).all()


def _artifact_created_at_by_storage_key(db: Session) -> dict[str, datetime]:
    created_at_by_key: dict[str, datetime] = {}
    for model in (GetArtifact, PostArtifact):
        for row in _artifact_rows(db, model):
            storage_path = getattr(row, "storage_path", None)
            created_at = getattr(row, "created_at", None)
            if not isinstance(storage_path, str) or not storage_path.strip() or not isinstance(created_at, datetime):
                continue
            key = storage_path.strip()
            normalized_created_at = _normalize_datetime(created_at)
            existing = created_at_by_key.get(key)
            if existing is None or normalized_created_at > existing:
                created_at_by_key[key] = normalized_created_at
    return created_at_by_key


def _artifact_created_at_by_storage_key_for_candidates(db: Session, candidate_keys: list[str]) -> dict[str, datetime]:
    keys = {key.strip() for key in candidate_keys if isinstance(key, str) and key.strip()}
    if not keys:
        return {}
    created_at_by_key: dict[str, datetime] = {}
    for model in (GetArtifact, PostArtifact):
        for row in db.query(model).filter(model.storage_path.in_(keys)).all():
            storage_path = getattr(row, "storage_path", None)
            created_at = getattr(row, "created_at", None)
            if not isinstance(storage_path, str) or not storage_path.strip() or not isinstance(created_at, datetime):
                continue
            key = storage_path.strip()
            normalized_created_at = _normalize_datetime(created_at)
            existing = created_at_by_key.get(key)
            if existing is None or normalized_created_at > existing:
                created_at_by_key[key] = normalized_created_at
    return created_at_by_key


def _find_latest_artifact_storage_deletion_plan_decision(db: Session, plan_id: str) -> object | None:
    normalized_plan_id = plan_id.strip()
    if not normalized_plan_id:
        raise ValueError("required_approved_plan_id is required")
    approvals = _artifact_storage_deletion_plan_decisions(db, normalized_plan_id)
    if not approvals:
        return None
    return max(enumerate(approvals), key=lambda item: _approval_decision_order_key(item[0], item[1]))[1]


def _artifact_storage_deletion_plan_decisions(db: Session, plan_id: str) -> list[object]:
    if _is_sqlalchemy_session(db):
        return []
    return (
        db.query(ArtifactStorageDeletionApproval)
        .filter(
            ArtifactStorageDeletionApproval.plan_id == plan_id,
        )
        .all()
    )


def _approval_decision_order_key(index: int, approval: object) -> tuple[datetime, int]:
    created_at = getattr(approval, "created_at", None)
    if not isinstance(created_at, datetime):
        created_at = datetime.min.replace(tzinfo=timezone.utc)
    else:
        created_at = _normalize_datetime(created_at)
    approval_id = getattr(approval, "id", None)
    if not isinstance(approval_id, int):
        approval_id = index
    return (created_at, approval_id)


def _approval_decision_at(approval: object) -> str | None:
    created_at = getattr(approval, "created_at", None)
    if not isinstance(created_at, datetime):
        return None
    return _normalize_datetime(created_at).isoformat()


def _filter_orphans_by_min_age(
    orphan_keys: list[str],
    *,
    created_at_by_key: dict[str, datetime],
    min_age_seconds: int,
    now: datetime,
) -> tuple[list[str], list[str]]:
    normalized_now = _normalize_datetime(now)
    eligible: list[str] = []
    blocked: list[str] = []
    for key in orphan_keys:
        created_at = created_at_by_key.get(key)
        if created_at is None:
            blocked.append(key)
            continue
        age_seconds = (normalized_now - created_at).total_seconds()
        if age_seconds >= min_age_seconds:
            eligible.append(key)
        else:
            blocked.append(key)
    return eligible, blocked


def _normalize_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _required_plan_text(plan: dict[str, object], key: str) -> str:
    value = plan.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} is required")
    return value.strip()


def _optional_plan_text(plan: dict[str, object], key: str) -> str | None:
    value = plan.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string or null")
    return value.strip() or None


def _int_plan_value(plan: dict[str, object], key: str, *, default: int | None = None) -> int:
    value = plan.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    if value < 0:
        raise ValueError(f"{key} must be non-negative")
    return value


def _deletion_plan_identity(
    *,
    prefix: str | None,
    limit: int | None,
    min_age_seconds: int,
    candidate_delete_keys: list[str],
    blocked_referenced_keys: list[str],
    blocked_retention_keys: list[str],
    truncated: bool,
    profile: str = "content-addressed-artifact-deletion-plan-v1",
    page_cursor: str | None = None,
    next_cursor: object = None,
) -> dict[str, object]:
    fingerprint = {
        "candidate_delete_count": len(candidate_delete_keys),
        "blocked_referenced_count": len(blocked_referenced_keys),
        "blocked_retention_count": len(blocked_retention_keys),
        "minimum_age_seconds": min_age_seconds,
        "prefix": prefix,
        "truncated": truncated,
    }
    if profile.endswith("-page-v1"):
        fingerprint["page_cursor"] = page_cursor
        fingerprint["page_limit"] = limit
        fingerprint["next_cursor"] = next_cursor
    canonical = {
        "profile": profile,
        "candidate_delete_keys": sorted(candidate_delete_keys),
        "blocked_referenced_keys": sorted(blocked_referenced_keys),
        "blocked_retention_keys": sorted(blocked_retention_keys),
        "fingerprint": fingerprint,
        "limit": limit,
    }
    digest = hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return {
        "plan_id": f"artifact-delete-plan:{digest[:24]}",
        "plan_digest": f"sha256:{digest}",
        "plan_fingerprint": fingerprint,
    }


def _stored_artifact_keys(storage: ArtifactStorage, *, prefix: str | None) -> list[str]:
    return sorted(storage.list_keys(prefix=prefix))


def _stored_artifact_key_page(
    storage: ArtifactStorage,
    *,
    prefix: str | None,
    limit: int,
    cursor: str | None,
) -> dict[str, object]:
    if callable(getattr(storage, "list_keys_page", None)):
        page = storage.list_keys_page(prefix=prefix, limit=limit, cursor=cursor)
    else:
        keys = _stored_artifact_keys(storage, prefix=prefix)
        start = int(cursor or 0)
        page_keys = keys[start : start + limit]
        next_offset = start + len(page_keys)
        page = {
            "keys": page_keys,
            "next_cursor": str(next_offset) if next_offset < len(keys) else None,
            "has_more": next_offset < len(keys),
        }
    keys = page.get("keys")
    if not isinstance(keys, list) or any(not isinstance(key, str) for key in keys):
        raise ValueError("storage list_keys_page must return a list of string keys")
    next_cursor = page.get("next_cursor")
    if next_cursor is not None and not isinstance(next_cursor, str):
        raise ValueError("storage list_keys_page next_cursor must be a string or null")
    return {
        "keys": sorted(keys),
        "next_cursor": next_cursor,
        "has_more": bool(page.get("has_more")),
    }


def _build_audit_report(
    *,
    storage: ArtifactStorage,
    prefix: str | None,
    referenced_keys: set[str],
    stored_keys: list[str],
    orphan_keys: list[str],
    limit: int | None,
    mode: str,
) -> ArtifactStorageAudit:
    limited_orphans = _apply_limit(orphan_keys, limit)
    return ArtifactStorageAudit(
        mode=mode,
        storage_backend=type(storage).__name__,
        prefix=prefix,
        referenced_count=len(referenced_keys),
        stored_count=len(stored_keys),
        orphan_count=len(orphan_keys),
        orphan_key_limit=limit,
        orphan_key_count=len(limited_orphans),
        orphan_key_truncated=len(limited_orphans) < len(orphan_keys),
        orphan_keys=limited_orphans,
        truncated=len(limited_orphans) < len(orphan_keys),
    )


def _apply_limit(keys: list[str], limit: int | None) -> list[str]:
    if limit is None:
        return list(keys)
    if limit < 0:
        raise ValueError("limit must be non-negative")
    return list(keys[:limit])
