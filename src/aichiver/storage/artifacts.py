from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(slots=True)
class StoredArtifact:
    storage_key: str
    version_id: str | None
    file_id: int | None = None
    offset: int | None = None


class ArtifactByteStorage(Protocol):
    """Minimal byte plane shared by archive writers and verified readers."""

    def put_bytes(self, data: bytes, *, db: object) -> StoredArtifact: ...

    def get_bytes(self, key: str) -> bytes: ...
