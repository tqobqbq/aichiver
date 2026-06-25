from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json

from sqlalchemy.orm import Session

from webarchiver.application.artifact_storage_inventory import (
    ArtifactStorage,
    apply_limit,
    artifact_created_at_by_storage_key,
    build_audit_report,
    build_storage,
    normalize_datetime,
    referenced_artifact_storage_keys,
    storage_capability_profile,
    stored_artifact_keys,
)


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
    storage = storage or build_storage()
    referenced_keys = referenced_artifact_storage_keys(db)
    stored_keys = stored_artifact_keys(storage, prefix=prefix)
    orphan_keys = [key for key in stored_keys if key not in referenced_keys]
    retention_blocked_keys: list[str] = []
    if min_age_seconds > 0:
        created_at_by_key = artifact_created_at_by_storage_key(db)
        eligible_orphan_keys, retention_blocked_keys = _filter_orphans_by_min_age(
            orphan_keys,
            created_at_by_key=created_at_by_key,
            min_age_seconds=min_age_seconds,
            now=now or datetime.now(timezone.utc),
        )
    else:
        eligible_orphan_keys = orphan_keys
    keys_to_delete = apply_limit(eligible_orphan_keys, limit)
    blocked_referenced_keys = [key for key in stored_keys if key in referenced_keys]
    profile = storage_capability_profile(storage)
    packfile_cleanup_blocked = bool(keys_to_delete) and profile.get("backend") == "local-packfile"
    current_plan_identity = None
    if approval is not None:
        current_plan_identity = _deletion_plan_identity(
            prefix=prefix,
            limit=limit,
            min_age_seconds=min_age_seconds,
            candidate_delete_keys=keys_to_delete,
            blocked_referenced_keys=apply_limit(blocked_referenced_keys, limit),
            blocked_retention_keys=apply_limit(retention_blocked_keys, limit),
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
    if not packfile_cleanup_blocked:
        for key in keys_to_delete:
            storage.delete_key(key)
    audit = build_audit_report(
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
    if packfile_cleanup_blocked:
        result["deleted_count"] = 0
        result["deleted_key_count"] = 0
        result["deleted_keys"] = []
        result["cleanup_status"] = "unsupported_for_packfile_backend"
        result["cleanup_blocked_keys"] = keys_to_delete
    if required_approved_plan_id is not None:
        result["required_approved_plan_id"] = required_approved_plan_id
        result["approval_gate"] = approval_gate
        if current_plan_identity is not None:
            result["current_deletion_plan_id"] = current_plan_identity["plan_id"]
            result["current_deletion_plan_digest"] = current_plan_identity["plan_digest"]
    if min_age_seconds > 0:
        bounded_retention_blocked_keys = apply_limit(retention_blocked_keys, limit)
        result["minimum_age_seconds"] = min_age_seconds
        result["retention_evidence"] = "artifact_created_at"
        result["blocked_retention_count"] = len(retention_blocked_keys)
        result["blocked_retention_key_limit"] = limit
        result["blocked_retention_key_count"] = len(bounded_retention_blocked_keys)
        result["blocked_retention_key_truncated"] = len(bounded_retention_blocked_keys) < len(retention_blocked_keys)
        result["blocked_retention_keys"] = bounded_retention_blocked_keys
    return result


def _find_latest_artifact_storage_deletion_plan_decision(db: Session, plan_id: str) -> object | None:
    normalized_plan_id = plan_id.strip()
    if not normalized_plan_id:
        raise ValueError("required_approved_plan_id is required")
    approvals = _artifact_storage_deletion_plan_decisions(db, normalized_plan_id)
    if not approvals:
        return None
    return max(enumerate(approvals), key=lambda item: _approval_decision_order_key(item[0], item[1]))[1]


def _artifact_storage_deletion_plan_decisions(db: Session, plan_id: str) -> list[object]:
    _ = db, plan_id
    return []


def _approval_decision_order_key(index: int, approval: object) -> tuple[datetime, int]:
    created_at = getattr(approval, "created_at", None)
    if not isinstance(created_at, datetime):
        created_at = datetime.min.replace(tzinfo=timezone.utc)
    else:
        created_at = normalize_datetime(created_at)
    approval_id = getattr(approval, "id", None)
    if not isinstance(approval_id, int):
        approval_id = index
    return (created_at, approval_id)


def _filter_orphans_by_min_age(
    orphan_keys: list[str],
    *,
    created_at_by_key: dict[str, datetime],
    min_age_seconds: int,
    now: datetime,
) -> tuple[list[str], list[str]]:
    normalized_now = normalize_datetime(now)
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
