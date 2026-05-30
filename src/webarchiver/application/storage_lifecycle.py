from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Protocol

from sqlalchemy.orm import Session

from webarchiver.db.models import (
    Artifact,
    PendingNetworkResponse,
)
from webarchiver.storage.factory import build_artifact_storage


_CONTENT_ADDRESSED_KEY_RE = re.compile(
    r"(?P<namespace>get-artifacts|post-artifacts)/(?P<shard>[0-9a-f]{2})/"
    r"(?P<digest>[0-9a-f]{64})\.(?P<suffix>html|bin)$"
)
_OCFL_INVENTORY_DIGEST_SIDECAR_BYTES = 128
_OCFL_PER_PAYLOAD_OBJECT_METADATA_FILE_COUNT = 4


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
    profile = _storage_capability_profile(storage)
    packfile_cleanup_blocked = bool(keys_to_delete) and profile.get("backend") == "local-packfile"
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
    if not packfile_cleanup_blocked:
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
        bounded_retention_blocked_keys = _apply_limit(retention_blocked_keys, limit)
        result["minimum_age_seconds"] = min_age_seconds
        result["retention_evidence"] = "artifact_created_at"
        result["blocked_retention_count"] = len(retention_blocked_keys)
        result["blocked_retention_key_limit"] = limit
        result["blocked_retention_key_count"] = len(bounded_retention_blocked_keys)
        result["blocked_retention_key_truncated"] = len(bounded_retention_blocked_keys) < len(retention_blocked_keys)
        result["blocked_retention_keys"] = bounded_retention_blocked_keys
    return result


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
    profile = _storage_capability_profile(storage)
    if profile.get("backend") == "local-packfile":
        return {
            "profile": "content-addressed-artifact-missing-reference-repair-executor-v1",
            "storage_backend": "local-packfile",
            "prefix": prefix,
            "apply_repairs": bool(apply_repairs),
            "status": "unsupported_for_packfile_backend",
            "reason": "packfile artifact locations are allocated through artifact_files rows",
            "missing_repairable_artifact_count": 0,
            "repair_candidate_count": 0,
            "repaired_count": 0,
            "failed_count": 0,
            "skipped_missing_without_source_count": 0,
            "repair_candidates": [],
            "repaired": [],
            "failed": [],
        }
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


def _build_storage() -> ArtifactStorage:
    storage = build_artifact_storage()
    if not callable(getattr(storage, "list_keys", None)):
        raise RuntimeError(f"Artifact storage backend must implement list_keys(): {type(storage).__name__}")
    if not callable(getattr(storage, "delete_key", None)):
        raise RuntimeError(f"Artifact storage backend must implement delete_key(): {type(storage).__name__}")
    return storage


def _referenced_artifact_storage_keys(db: Session) -> set[str]:
    keys: set[str] = set()
    for model in _artifact_query_models(db):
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


def _active_repairable_artifact_entries(db: Session, *, prefix: str | None = None) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for artifact_kind, model in _artifact_query_models_with_kind(db):
        for row in _active_artifact_rows(db, model):
            if getattr(row, "is_deleted", False) is True:
                continue
            storage_path = getattr(row, "storage_path", None)
            content_hash = _normalized_content_hash(getattr(row, "content_hash", None))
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


def _normalized_content_hash(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if len(normalized) not in {32, 64} or any(char not in "0123456789abcdef" for char in normalized):
        return None
    return normalized


def _positive_int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _active_artifact_rows(db: Session, model: type) -> list[object]:
    return db.query(model).filter(model.is_deleted.is_(False)).all()


def _artifact_rows(db: Session, model: type) -> list[object]:
    return db.query(model).all()


def _pending_response_body_rows(db: Session) -> list[object]:
    return db.query(PendingNetworkResponse).all()


def _artifact_created_at_by_storage_key(db: Session) -> dict[str, datetime]:
    created_at_by_key: dict[str, datetime] = {}
    for model in _artifact_query_models(db):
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


def _artifact_query_models(db: Session) -> tuple[type, ...]:
    _ = db
    return (Artifact,)


def _artifact_query_models_with_kind(db: Session) -> tuple[tuple[str, type], ...]:
    _ = db
    return (("artifact", Artifact),)


def _find_latest_artifact_storage_deletion_plan_decision(db: Session, plan_id: str) -> object | None:
    normalized_plan_id = plan_id.strip()
    if not normalized_plan_id:
        raise ValueError("required_approved_plan_id is required")
    approvals = _artifact_storage_deletion_plan_decisions(db, normalized_plan_id)
    if not approvals:
        return None
    return max(enumerate(approvals), key=lambda item: _approval_decision_order_key(item[0], item[1]))[1]


def _artifact_storage_deletion_plan_decisions(db: Session, plan_id: str) -> list[object]:
    return []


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


def _storage_capability_profile(storage: object) -> dict[str, object]:
    profile = getattr(storage, "backend_capability_profile", None)
    if callable(profile):
        value = profile()
        return value if isinstance(value, dict) else {}
    return {}


def _apply_limit(keys: list[str], limit: int | None) -> list[str]:
    if limit is None:
        return list(keys)
    if limit < 0:
        raise ValueError("limit must be non-negative")
    return list(keys[:limit])
