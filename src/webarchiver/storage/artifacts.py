from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class StoredArtifact:
    storage_key: str
    version_id: str | None
    size_bytes: int | None = None
    content_hash: str | None = None
    file_id: int | None = None
    offset: int | None = None
