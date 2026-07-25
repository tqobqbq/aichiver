from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.application.artifact_storage_inventory import (
    ArtifactStorage,
    apply_limit,
    build_storage,
    inspect_local_packfile_storage,
    is_local_packfile_storage,
    local_packfile_integrity_report,
    require_supported_inventory_prefix,
)


def cleanup_orphan_artifacts(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
    limit: int | None = 100,
) -> dict[str, object]:
    storage = storage or build_storage()
    if is_local_packfile_storage(storage):
        require_supported_inventory_prefix(storage, prefix)
        return _build_fail_closed_local_packfile_cleanup(
            db,
            storage=storage,
            limit=limit,
        )
    raise RuntimeError(
        "artifact cleanup requires a generation-safe backend deletion protocol"
    )


def _build_fail_closed_local_packfile_cleanup(
    db: Session,
    *,
    storage: ArtifactStorage,
    limit: int | None,
) -> dict[str, object]:
    """Report local pack cleanup candidates without deleting whole packfiles.

    A physical pack is never treated as a deletable object merely because its
    filesystem path differs from an ``artifact-pack://`` range key. Only packs
    with no live Artifact range are candidates, and the backend remains
    unsupported/fail-closed even when that candidate set is empty.
    """

    inventory = inspect_local_packfile_storage(db, storage=storage)
    physical_orphans_without_live_references = inventory[
        "unreferenced_physical_orphan_pack_paths"
    ]
    candidate_paths = sorted(
        {
            *inventory["reclaimable_pack_paths"],
            *physical_orphans_without_live_references,
        }
    )
    blocked_paths = apply_limit(candidate_paths, limit)
    result = {
        "mode": "delete",
        "storage_backend": type(storage).__name__,
        "prefix": None,
        "cleanup_status": "unsupported_for_packfile_backend",
        "cleanup_fail_closed": True,
        "cleanup_candidate_pack_paths": blocked_paths,
        "cleanup_candidate_pack_paths_count": len(candidate_paths),
        "cleanup_candidate_pack_paths_truncated": len(blocked_paths)
        < len(candidate_paths),
        "cleanup_policy": "whole_pack_deletion_not_implemented",
        **local_packfile_integrity_report(inventory),
    }
    return result
