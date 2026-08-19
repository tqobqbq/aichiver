from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class StoredArtifact:
    storage_key: str
    version_id: str | None
    file_id: int | None = None
    offset: int | None = None
