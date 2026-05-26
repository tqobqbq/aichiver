from __future__ import annotations

import hashlib
from pathlib import Path

from webarchiver.storage.artifacts import StoredArtifact


class LocalArtifactStorage:
    def __init__(self, root: str) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> StoredArtifact:
        target = self._safe_key_path(key)
        if target.exists():
            existing = target.read_bytes()
            return StoredArtifact(
                storage_key=str(target),
                version_id=None,
                size_bytes=len(existing),
                content_hash=hashlib.sha256(existing).hexdigest(),
            )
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

    def list_keys_page(self, *, prefix: str | None = None, limit: int = 100, cursor: str | None = None) -> dict[str, object]:
        if limit <= 0:
            raise ValueError("limit must be positive")
        keys = self.list_keys(prefix=prefix)
        start = _parse_cursor(cursor)
        page_keys = keys[start : start + limit]
        next_offset = start + len(page_keys)
        has_more = next_offset < len(keys)
        return {
            "keys": page_keys,
            "next_cursor": str(next_offset) if has_more else None,
            "has_more": has_more,
        }

    def delete_key(self, key: str) -> None:
        path = self._safe_key_path(key)
        path.unlink(missing_ok=True)

    def backend_capability_profile(self) -> dict[str, object]:
        return {
            "profile": "artifact-storage-backend-capability-profile-v1",
            "backend": "local-filesystem",
            "object_store_profile": "posix-paths",
            "s3_compatible": False,
            "content_addressed_put": {
                "conditional_create": True,
                "idempotent_existing_key": True,
                "payload_digest_returned": True,
            },
            "listing": {
                "live_listing_supported": True,
                "paged_listing_supported": True,
                "live_listing_scale": "development-only",
                "recommended_billion_object_audit": "external_inventory_required",
            },
            "retention": {
                "versioning_supported": False,
                "object_lock_supported": False,
                "lifecycle_policy_supported": False,
            },
            "inventory": {
                "scheduled_inventory_supported": False,
                "inventory_manifest_formats": [],
            },
            "key_shape": {
                "returned_storage_key": "absolute_path",
                "stable_relative_key_lookup_supported": True,
            },
            "limitations": [
                "not_distributed_storage",
                "live_listing_not_suitable_for_billion_object_audit",
                "no_native_object_lock",
                "no_native_version_id",
            ],
        }

    def object_lock_metadata(self, key: str) -> dict[str, object]:
        return {
            "profile": "artifact-storage-object-lock-object-metadata-v1",
            "backend": "local-filesystem",
            "object_lock_supported": False,
            "verification_status": "unsupported_backend",
            "object_lock_status": "unknown_or_unsupported",
            "retention_mode": None,
            "legal_hold_status": None,
            "error_kind": "no_native_object_lock",
        }

    def _safe_key_path(self, key: str) -> Path:
        path = Path(key)
        if not path.is_absolute():
            path = self.root / key
        root = self.root.resolve(strict=False)
        resolved = path.resolve(strict=False)
        if resolved != root and root not in resolved.parents:
            raise ValueError("local artifact key is outside storage root")
        return resolved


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
