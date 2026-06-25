from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.application.artifact_storage_inventory import (
    ArtifactStorage,
    active_artifact_rows,
    artifact_file_row_count,
    build_storage,
    packfile_stats,
    referenced_artifact_storage_keys,
    storage_capability_profile,
    stored_artifact_keys,
)
from webarchiver.db.models import Artifact


def build_artifact_storage_health(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
) -> dict[str, object]:
    storage = storage or build_storage()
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
    packfiles = packfile_stats(storage, stored_keys)
    profile = storage_capability_profile(storage)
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
        "referenced_bytes": sum(
            int(getattr(row, "size_bytes", 0) or 0)
            for row in active_artifacts
            if not isinstance(getattr(row, "size_bytes", None), bool)
        ),
        "packfile_count": packfiles["count"],
        "packfile_bytes": packfiles["bytes"],
        "artifact_file_row_count": artifact_file_row_count(db),
        "limitations": [
            "bounded_health_snapshot",
            "does_not_read_payload_bytes",
            "packfile_local_filesystem_stats_when_available",
            "local_packfile_writes_rely_on_database_row_locks",
            "not_multi_host_object_storage",
        ],
    }
