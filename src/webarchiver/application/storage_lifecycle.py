from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import re
from typing import Protocol

from sqlalchemy.orm import Session

from webarchiver.db.models import ArtifactStorageDeletionApproval, GetArtifact, PendingNetworkResponse, PostArtifact
from webarchiver.storage.factory import build_artifact_storage


_CONTENT_ADDRESSED_KEY_RE = re.compile(
    r"(?P<namespace>get-artifacts|post-artifacts)/(?P<shard>[0-9a-f]{2})/"
    r"(?P<digest>[0-9a-f]{64})\.(?P<suffix>html|bin)$"
)
_OCFL_INVENTORY_DIGEST_SIDECAR_BYTES = 128
_OCFL_PER_PAYLOAD_OBJECT_METADATA_FILE_COUNT = 4


class ArtifactStorage(Protocol):
    def list_keys(self, prefix: str | None = None) -> list[str]:
        ...

    def list_keys_page(self, *, prefix: str | None = None, limit: int = 100, cursor: str | None = None) -> dict[str, object]:
        ...

    def delete_key(self, key: str) -> None:
        ...

    def backend_capability_profile(self) -> dict[str, object]:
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


def _active_content_addressed_payload_entries(db: Session) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for artifact_kind, model in (("get", GetArtifact), ("post", PostArtifact)):
        for row in _active_artifact_rows(db, model):
            if getattr(row, "is_deleted", False) is True:
                continue
            content_hash = _normalized_sha256_hex(getattr(row, "content_hash", None))
            if content_hash is None:
                continue
            entries.append(
                {
                    "artifact_kind": artifact_kind,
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
