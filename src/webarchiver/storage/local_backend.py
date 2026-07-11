from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from webarchiver.db.models import ArtifactFile
from webarchiver.storage.artifacts import StoredArtifact


DEFAULT_ARTIFACT_PACKFILE_MAX_BYTES = 10 * 1024 * 1024 * 1024
_PACK_KEY_RE = re.compile(r"^artifact-pack://(?P<file_id>\d+)/(?P<offset>\d+)/(?P<size>\d+)$")


class LocalArtifactStorage:
    def __init__(self, root: str, *, packfile_max_bytes: int = DEFAULT_ARTIFACT_PACKFILE_MAX_BYTES) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.packfile_max_bytes = int(packfile_max_bytes)

    def put_bytes(self, *args, db: Session | None = None, content_hash: str | None = None, content_type: str | None = None) -> StoredArtifact:
        _ = content_type
        if len(args) == 1:
            data = args[0]
        elif len(args) in {2, 3}:
            data = args[1]
            if len(args) == 3 and content_type is None:
                content_type = args[2]
        else:
            raise TypeError("put_bytes expects data or key, data")
        if db is None:
            raise TypeError("packfile artifact storage requires db= for writes")
        if not isinstance(data, bytes):
            raise TypeError("data must be bytes")
        self._lock_sqlite_packfile_allocator(db)
        file_row = self._claim_writable_file(db, size_bytes=len(data))
        offset = int(file_row.written_bytes or 0)
        path = self._packfile_path(int(file_row.id))
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("r+b" if path.exists() else "w+b") as handle:
            handle.seek(offset)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        file_row.written_bytes = offset + len(data)
        storage_key = packfile_storage_key(file_id=int(file_row.id), offset=offset, size_bytes=len(data))
        return StoredArtifact(
            storage_key=storage_key,
            version_id=None,
            size_bytes=len(data),
            content_hash=content_hash,
            file_id=int(file_row.id),
            offset=offset,
        )

    def get_bytes(self, key: str) -> bytes:
        location = parse_packfile_storage_key(key)
        path = self._packfile_path(location.file_id)
        with path.open("rb") as handle:
            handle.seek(location.offset)
            data = handle.read(location.size_bytes)
        if len(data) != location.size_bytes:
            raise FileNotFoundError(key)
        return data

    def list_keys(self, prefix: str | None = None) -> list[str]:
        _ = prefix
        if not self.root.exists():
            return []
        return sorted(str(path) for path in self._packfile_root().glob("*.pack") if path.is_file())

    def list_keys_page(self, *, prefix: str | None = None, limit: int = 100, cursor: str | None = None) -> dict[str, object]:
        if limit <= 0:
            raise ValueError("limit must be positive")
        keys = self.list_keys(prefix=prefix)
        start = _parse_cursor(cursor)
        page_keys = keys[start : start + limit]
        next_offset = start + len(page_keys)
        return {
            "keys": page_keys,
            "next_cursor": str(next_offset) if next_offset < len(keys) else None,
            "has_more": next_offset < len(keys),
        }

    def delete_key(self, key: str) -> None:
        location = parse_packfile_storage_key(key)
        self._packfile_path(location.file_id).unlink(missing_ok=True)

    def backend_capability_profile(self) -> dict[str, object]:
        return {
            "profile": "artifact-storage-backend-capability-profile-v1",
            "backend": "local-packfile",
            "object_store_profile": None,
            "s3_compatible": False,
            "content_addressed_put": {
                "hash_algorithm": "xxh3-128",
                "unique_key": ["size_bytes", "content_hash"],
                "payload_digest_returned": True,
            },
            "packfile": {
                "max_bytes": self.packfile_max_bytes,
                "single_writer_per_file": True,
                "storage_key_format": "artifact-pack://{file_id}/{offset}/{size_bytes}",
            },
            "listing": {
                "live_listing_supported": True,
                "paged_listing_supported": True,
                "live_listing_scale": "development-only",
            },
        }

    def object_lock_metadata(self, key: str) -> dict[str, object]:
        _ = key
        return {
            "profile": "artifact-storage-object-lock-object-metadata-v1",
            "backend": "local-packfile",
            "object_lock_supported": False,
            "verification_status": "unsupported_backend",
            "object_lock_status": "unknown_or_unsupported",
            "retention_mode": None,
            "legal_hold_status": None,
            "error_kind": "no_native_object_lock",
        }

    @staticmethod
    def _lock_sqlite_packfile_allocator(db: Session) -> None:
        """Serialize SQLite offset allocation before reading packfile metadata.

        SQLite ignores ``SELECT ... FOR UPDATE``. A harmless UPDATE acquires its
        database-wide writer lock before the offset query, and the caller's
        transaction keeps that lock through commit or rollback. The payload is
        fsynced before the metadata can commit, while rollback can leave only an
        unreferenced tail that the next locked writer safely overwrites.
        """
        bind = db.get_bind()
        if bind.dialect.name != "sqlite":
            return
        db.execute(
            text(
                "UPDATE artifact_files "
                "SET written_bytes = written_bytes "
                "WHERE 0"
            )
        )

    def _claim_writable_file(self, db: Session, *, size_bytes: int) -> ArtifactFile:
        row = db.execute(
            select(ArtifactFile)
            .where(ArtifactFile.written_bytes < self.packfile_max_bytes)
            .order_by(ArtifactFile.id.asc())
            .with_for_update(skip_locked=True)
            .limit(1)
        ).scalar_one_or_none()
        if row is not None:
            return row
        row = ArtifactFile(written_bytes=0)
        db.add(row)
        db.flush()
        return row

    def _packfile_root(self) -> Path:
        return self.root / "packfiles"

    def _packfile_path(self, file_id: int) -> Path:
        if file_id <= 0:
            raise ValueError("file_id must be positive")
        return self._packfile_root() / f"{file_id:020d}.pack"


@dataclass(frozen=True, slots=True)
class PackfileLocation:
    file_id: int
    offset: int
    size_bytes: int


def packfile_storage_key(*, file_id: int, offset: int, size_bytes: int) -> str:
    return f"artifact-pack://{int(file_id)}/{int(offset)}/{int(size_bytes)}"


def parse_packfile_storage_key(key: str) -> PackfileLocation:
    match = _PACK_KEY_RE.match(str(key))
    if match is None:
        raise ValueError("artifact storage key must use artifact-pack://file_id/offset/size_bytes")
    values = tuple(int(match.group(name)) for name in ("file_id", "offset", "size"))
    file_id, offset, size_bytes = values
    if file_id <= 0 or offset < 0 or size_bytes < 0:
        raise ValueError("invalid artifact packfile location")
    return PackfileLocation(file_id=file_id, offset=offset, size_bytes=size_bytes)


def _parse_cursor(cursor: str | None) -> int:
    if cursor is None or cursor == "":
        return 0
    try:
        offset = int(cursor)
    except ValueError as exc:
        raise ValueError("cursor must be a non-negative integer offset") from exc
    if offset < 0:
        raise ValueError("cursor must be a non-negative integer offset")
    return offset
