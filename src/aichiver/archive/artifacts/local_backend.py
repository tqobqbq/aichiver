"""Append-only packfiles addressed by packed Artifact IDs."""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from aichiver.artifact_locator import EMPTY_ARTIFACT_FILE_ID, pack_artifact_id, unpack_artifact_id
from aichiver.db.models import ArtifactFile
from aichiver.infra.durable_fs import fsync_directory

EMPTY_ARTIFACT_PACKFILE_BYTE = b"\0"
# Packfiles appended in a session; True when the file may be new on disk.
_PENDING_SYNCS = "aichiver_pending_packfile_syncs"


@event.listens_for(Session, "before_commit")
def _sync_packfiles_before_commit(session: Session) -> None:
    # Payload bytes become durable before the metadata that addresses them commits.
    if session.in_nested_transaction():
        return
    for path, created in session.info.pop(_PENDING_SYNCS, {}).items():
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        if created:
            fsync_directory(path.parent)


@event.listens_for(Session, "after_rollback")
def _forget_packfiles_after_rollback(session: Session) -> None:
    # Bytes past the rolled-back written_bytes are overwritten by the next append.
    if not session.in_nested_transaction():
        session.info.pop(_PENDING_SYNCS, None)


class LocalArtifactStorage:
    def __init__(self, root: str | Path, *, packfile_max_bytes: int) -> None:
        self.root = Path(root).absolute()
        self.packfile_max_bytes = packfile_max_bytes
        self.packfiles = self.root / "packfiles"
        self.packfiles.mkdir(parents=True, exist_ok=True)

    def path(self, file_id: int) -> Path:
        return self.packfiles / f"{file_id:020d}.pack"

    def put_bytes(self, data: bytes, *, db: Session) -> int:
        """Append ``data`` to the current packfile in the caller's transaction."""

        file_row = self._writable_file(db, len(data))
        offset = file_row.written_bytes
        path = self.path(file_row.id)
        view = memoryview(data)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)
        try:
            written = 0
            while written < len(view):
                written += os.pwrite(descriptor, view[written:], offset + written)
        finally:
            os.close(descriptor)
        pending = db.info.setdefault(_PENDING_SYNCS, {})
        pending[path] = pending.get(path, False) or offset == 0
        file_row.written_bytes = offset + len(data)
        return pack_artifact_id(file_row.id, offset)

    def get_bytes(self, artifact_id: int, size_bytes: int) -> bytes:
        file_id, offset = unpack_artifact_id(artifact_id)
        descriptor = os.open(self.path(file_id), os.O_RDONLY)
        try:
            data = os.pread(descriptor, size_bytes, offset)
        finally:
            os.close(descriptor)
        if len(data) != size_bytes:
            raise FileNotFoundError(f"artifact byte range is unavailable: {artifact_id}")
        return data

    def ensure_empty_packfile(self) -> None:
        """Create packfile 0, whose first byte is the empty Artifact's NUL sentinel."""

        path = self.path(EMPTY_ARTIFACT_FILE_ID)
        if path.exists() and path.stat().st_size:
            return
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)
        try:
            os.pwrite(descriptor, EMPTY_ARTIFACT_PACKFILE_BYTE, 0)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        fsync_directory(self.packfiles)
        fsync_directory(self.root)

    def packfile_sizes(self) -> dict[int, int]:
        return {int(path.stem): path.stat().st_size for path in self.packfiles.glob("*.pack")}

    def _writable_file(self, db: Session, size_bytes: int) -> ArtifactFile:
        # Flush our own pending advance, then lock and re-read the newest file so
        # an append never reuses an offset another transaction committed.
        db.flush()
        row = db.execute(
            select(ArtifactFile).order_by(ArtifactFile.id.desc()).limit(1)
            .with_for_update(skip_locked=True).execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if row is not None and row.written_bytes + size_bytes <= self.packfile_max_bytes:
            return row
        row = ArtifactFile(written_bytes=0)
        db.add(row)
        db.flush()
        return row


__all__ = ["EMPTY_ARTIFACT_PACKFILE_BYTE", "LocalArtifactStorage"]
