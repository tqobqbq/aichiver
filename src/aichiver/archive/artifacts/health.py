"""Compare ArtifactFile metadata with the packfiles on disk, without reading payloads."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.db.models import ArtifactFile

_DETAIL_LIMIT = 100


def build_artifact_storage_health(db: Session, *, storage: LocalArtifactStorage) -> dict[str, object]:
    written = dict(db.execute(select(ArtifactFile.id, ArtifactFile.written_bytes)).all())
    sizes = storage.packfile_sizes()
    missing = sorted(written.keys() - sizes.keys())
    truncated = sorted(file_id for file_id, size in sizes.items() if size < written.get(file_id, 0))
    orphan = sorted(sizes.keys() - written.keys())
    return {
        "status": "needs_attention" if missing or truncated or orphan else "healthy",
        "artifact_file_count": len(written),
        "packfile_count": len(sizes),
        "metadata_written_bytes": sum(written.values()),
        "packfile_bytes": sum(sizes.values()),
        "missing_file_ids": missing[:_DETAIL_LIMIT],
        "truncated_file_ids": truncated[:_DETAIL_LIMIT],
        "orphan_file_ids": orphan[:_DETAIL_LIMIT],
    }


__all__ = ["build_artifact_storage_health"]
