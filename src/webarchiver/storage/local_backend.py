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

    def list_keys(self, prefix: str | None = None) -> list[str]:
        if not self.root.exists():
            return []
        keys: list[str] = []
        for path in self.root.rglob("*"):
            if not path.is_file():
                continue
            relative_key = path.relative_to(self.root).as_posix()
            if prefix and not relative_key.startswith(prefix):
                continue
            keys.append(str(path))
        return sorted(keys)

    def delete_key(self, key: str) -> None:
        path = self._safe_key_path(key)
        path.unlink(missing_ok=True)

    def _safe_key_path(self, key: str) -> Path:
        path = Path(key)
        if not path.is_absolute():
            path = self.root / key
        root = self.root.resolve(strict=False)
        resolved = path.resolve(strict=False)
        if resolved != root and root not in resolved.parents:
            raise ValueError("local artifact key is outside storage root")
        return resolved
