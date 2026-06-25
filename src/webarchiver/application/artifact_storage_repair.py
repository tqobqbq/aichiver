from __future__ import annotations

import hashlib

from sqlalchemy.orm import Session

from webarchiver.application.artifact_storage_inventory import (
    ArtifactStorage,
    active_repairable_artifact_entries,
    build_storage,
    storage_capability_profile,
    stored_artifact_keys,
)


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
    storage = storage or build_storage()
    profile = storage_capability_profile(storage)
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
    stored_keys = set(stored_artifact_keys(storage, prefix=prefix))
    active_artifacts = active_repairable_artifact_entries(db, prefix=prefix)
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
        repair_candidates.append(
            {
                "artifact_kind": missing["artifact_kind"],
                "artifact_id": missing["artifact_id"],
                "target_storage_key": target_key,
                "source_storage_key": source["storage_key"],
                "content_hash_prefix": str(missing["content_hash"])[:16],
                "size_bytes": missing["size_bytes"],
                "repair_status": "candidate",
            }
        )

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
            "not_general_restore_from_backup",
            "not_replica_quorum_repair",
            "not_storage_inventory_reader",
            "not_delete_execution",
            "not_object_lock_verification",
            "not_exactly_once_worker_runtime",
        ],
    }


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
