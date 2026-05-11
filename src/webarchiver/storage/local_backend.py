from __future__ import annotations

import hashlib
from pathlib import Path

from webarchiver.storage.artifacts import StoredArtifact


class LocalArtifactStorage:
    def __init__(self, root: str) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> StoredArtifact:
        target = self.root / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return StoredArtifact(
            storage_key=str(target),
            version_id=None,
            size_bytes=len(data),
            content_hash=hashlib.sha256(data).hexdigest(),
        )

    def get_bytes(self, key: str) -> bytes:
        path = Path(key)
        if not path.is_absolute():
            path = self.root / key
        return path.read_bytes()
