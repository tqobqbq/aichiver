from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.application.artifact_storage_inventory import (
    DEFAULT_LOCAL_PACK_DETAIL_LIMIT,
    ArtifactStorage,
    active_artifact_rows,
    artifact_file_row_count,
    build_storage,
    inspect_local_packfile_storage,
    is_local_packfile_storage,
    local_packfile_integrity_report,
    referenced_artifact_storage_keys,
    require_supported_inventory_prefix,
    storage_capability_profile,
    stored_artifact_keys,
)
from webarchiver.db.models import Artifact


def build_artifact_storage_health(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
    detail_limit: int = DEFAULT_LOCAL_PACK_DETAIL_LIMIT,
) -> dict[str, object]:
    storage = storage or build_storage()
    profile = storage_capability_profile(storage)
    if is_local_packfile_storage(storage):
        require_supported_inventory_prefix(storage, prefix)
        inventory = inspect_local_packfile_storage(
            db,
            storage=storage,
            detail_limit=detail_limit,
        )
        integrity = local_packfile_integrity_report(
            inventory,
            detail_limit=detail_limit,
        )
        status = integrity.pop("integrity_status")
        return {
            "profile": "webarchiver-artifact-storage-health-v1",
            "status": status,
            "storage_backend": type(storage).__name__,
            "backend_capability_profile": profile,
            "prefix": None,
            "capacity_status": (
                "reclaimable"
                if inventory["reclaimable_pack_file_ids_count"]
                else "no_reclaimable_packs"
            ),
            **integrity,
            "limitations": [
                "point_in_time_health_snapshot",
                "diagnostic_lists_are_bounded_with_exact_total_counts",
                "does_not_read_payload_bytes",
                "packfile_integrity_uses_database_ranges_and_filesystem_size",
                "local_packfile_writes_rely_on_database_row_locks",
                "not_multi_host_object_storage",
            ],
        }
    stored_keys = stored_artifact_keys(storage, prefix=prefix)
    referenced_keys = {
        key
        for key in referenced_artifact_storage_keys(db)
        if prefix is None or key.startswith(prefix)
    }
    orphan_count = sum(1 for key in stored_keys if key not in referenced_keys)
    stored_key_set = set(stored_keys)
    missing_reference_count = sum(1 for key in referenced_keys if key not in stored_key_set)
    active_artifacts = [
        row
        for row in active_artifact_rows(db, Artifact)
        if isinstance(getattr(row, "storage_path", None), str)
        and (prefix is None or str(getattr(row, "storage_path")).startswith(prefix))
    ]
    return {
        "profile": "webarchiver-artifact-storage-health-v1",
        "status": "healthy" if orphan_count == 0 and missing_reference_count == 0 else "needs_attention",
        "storage_backend": type(storage).__name__,
        "backend_capability_profile": profile,
        "prefix": prefix,
        "active_artifact_count": len(active_artifacts),
        "referenced_key_count": len(referenced_keys),
        "stored_key_count": len(stored_keys),
        "orphan_count": orphan_count,
        "missing_reference_count": missing_reference_count,
        "logical_referenced_bytes": sum(
            int(getattr(row, "size_bytes", 0) or 0)
            for row in active_artifacts
            if not isinstance(getattr(row, "size_bytes", None), bool)
        ),
        "artifact_file_row_count": artifact_file_row_count(db),
        "limitations": [
            "bounded_health_snapshot",
            "does_not_read_payload_bytes",
            "local_packfile_writes_rely_on_database_row_locks",
            "not_multi_host_object_storage",
        ],
    }
