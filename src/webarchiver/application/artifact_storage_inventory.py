from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from sqlalchemy.orm import Session

from webarchiver.db.models import Artifact, ArtifactFile
from webarchiver.storage.factory import build_artifact_storage


class ArtifactStorage(Protocol):
    def put_bytes(self, key: str, data: bytes, content_type: str | None = None):
        ...

    def list_keys(self, prefix: str | None = None) -> list[str]:
        ...

    def list_keys_page(self, *, prefix: str | None = None, limit: int = 100, cursor: str | None = None) -> dict[str, object]:
        ...

    def get_bytes(self, key: str) -> bytes:
        ...

    def delete_key(self, key: str) -> None:
        ...

    def backend_capability_profile(self) -> dict[str, object]:
        ...

    def object_lock_metadata(self, key: str) -> dict[str, object]:
        ...


@dataclass(slots=True)
class ArtifactStorageAudit:
    mode: str
    storage_backend: str
    prefix: str | None
    referenced_count: int
    stored_count: int
    orphan_count: int
    orphan_key_limit: int | None
    orphan_key_count: int
    orphan_key_truncated: bool
    orphan_keys: list[str]
    truncated: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "storage_backend": self.storage_backend,
            "prefix": self.prefix,
            "referenced_count": self.referenced_count,
            "stored_count": self.stored_count,
            "orphan_count": self.orphan_count,
            "orphan_key_limit": self.orphan_key_limit,
            "orphan_key_count": self.orphan_key_count,
            "orphan_key_truncated": self.orphan_key_truncated,
            "orphan_keys": self.orphan_keys,
            "truncated": self.truncated,
        }


def audit_artifact_storage(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    prefix: str | None = None,
    limit: int = 100,
) -> dict[str, object]:
    storage = storage or build_storage()
    referenced_keys = referenced_artifact_storage_keys(db)
    stored_keys = stored_artifact_keys(storage, prefix=prefix)
    orphan_keys = [key for key in stored_keys if key not in referenced_keys]
    return build_audit_report(
        storage=storage,
        prefix=prefix,
        referenced_keys=referenced_keys,
        stored_keys=stored_keys,
        orphan_keys=orphan_keys,
        limit=limit,
        mode="audit",
    ).as_dict()


def build_storage() -> ArtifactStorage:
    storage = build_artifact_storage()
    if not callable(getattr(storage, "list_keys", None)):
        raise RuntimeError(f"Artifact storage backend must implement list_keys(): {type(storage).__name__}")
    if not callable(getattr(storage, "delete_key", None)):
        raise RuntimeError(f"Artifact storage backend must implement delete_key(): {type(storage).__name__}")
    return storage


def referenced_artifact_storage_keys(db: Session) -> set[str]:
    keys: set[str] = set()
    for model in artifact_query_models(db):
        for row in active_artifact_rows(db, model):
            if getattr(row, "is_deleted", False) is True:
                continue
            storage_path = getattr(row, "storage_path", None)
            if isinstance(storage_path, str) and storage_path.strip():
                keys.add(storage_path.strip())
    return keys


def active_repairable_artifact_entries(db: Session, *, prefix: str | None = None) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for artifact_kind, model in artifact_query_models_with_kind(db):
        for row in active_artifact_rows(db, model):
            if getattr(row, "is_deleted", False) is True:
                continue
            storage_path = getattr(row, "storage_path", None)
            content_hash = normalized_content_hash(getattr(row, "content_hash", None))
            size_bytes = positive_int_or_none(getattr(row, "size_bytes", None))
            artifact_id = getattr(row, "id", None)
            if (
                not isinstance(storage_path, str)
                or not storage_path.strip()
                or content_hash is None
                or size_bytes is None
                or not isinstance(artifact_id, int)
                or isinstance(artifact_id, bool)
            ):
                continue
            storage_key = storage_path.strip()
            if prefix is not None and not storage_key.startswith(prefix):
                continue
            entries.append(
                {
                    "artifact_kind": artifact_kind,
                    "artifact_id": artifact_id,
                    "storage_key": storage_key,
                    "content_hash": content_hash,
                    "size_bytes": size_bytes,
                }
            )
    return entries


def active_artifact_rows(db: Session, model: type) -> list[object]:
    return db.query(model).filter(model.is_deleted.is_(False)).all()


def artifact_rows(db: Session, model: type) -> list[object]:
    return db.query(model).all()


def artifact_created_at_by_storage_key(db: Session) -> dict[str, datetime]:
    created_at_by_key: dict[str, datetime] = {}
    for model in artifact_query_models(db):
        for row in artifact_rows(db, model):
            storage_path = getattr(row, "storage_path", None)
            created_at = getattr(row, "created_at", None)
            if not isinstance(storage_path, str) or not storage_path.strip() or not isinstance(created_at, datetime):
                continue
            key = storage_path.strip()
            normalized_created_at = normalize_datetime(created_at)
            existing = created_at_by_key.get(key)
            if existing is None or normalized_created_at > existing:
                created_at_by_key[key] = normalized_created_at
    return created_at_by_key


def artifact_query_models(db: Session) -> tuple[type, ...]:
    _ = db
    return (Artifact,)


def artifact_query_models_with_kind(db: Session) -> tuple[tuple[str, type], ...]:
    _ = db
    return (("artifact", Artifact),)


def stored_artifact_keys(storage: ArtifactStorage, *, prefix: str | None) -> list[str]:
    return sorted(storage.list_keys(prefix=prefix))


def build_audit_report(
    *,
    storage: ArtifactStorage,
    prefix: str | None,
    referenced_keys: set[str],
    stored_keys: list[str],
    orphan_keys: list[str],
    limit: int | None,
    mode: str,
) -> ArtifactStorageAudit:
    limited_orphans = apply_limit(orphan_keys, limit)
    return ArtifactStorageAudit(
        mode=mode,
        storage_backend=type(storage).__name__,
        prefix=prefix,
        referenced_count=len(referenced_keys),
        stored_count=len(stored_keys),
        orphan_count=len(orphan_keys),
        orphan_key_limit=limit,
        orphan_key_count=len(limited_orphans),
        orphan_key_truncated=len(limited_orphans) < len(orphan_keys),
        orphan_keys=limited_orphans,
        truncated=len(limited_orphans) < len(orphan_keys),
    )


def storage_capability_profile(storage: object) -> dict[str, object]:
    profile = getattr(storage, "backend_capability_profile", None)
    if callable(profile):
        value = profile()
        return value if isinstance(value, dict) else {}
    return {}


def packfile_stats(storage: object, stored_keys: list[str]) -> dict[str, int]:
    profile = storage_capability_profile(storage)
    if profile.get("backend") != "local-packfile":
        return {"count": 0, "bytes": 0}
    total_bytes = 0
    count = 0
    for key in stored_keys:
        path = Path(str(key))
        if not path.is_file():
            continue
        count += 1
        total_bytes += path.stat().st_size
    return {"count": count, "bytes": total_bytes}


def artifact_file_row_count(db: Session) -> int:
    try:
        return int(db.query(ArtifactFile).count())
    except Exception:
        return 0


def apply_limit(keys: list[str], limit: int | None) -> list[str]:
    if limit is None:
        return list(keys)
    if limit < 0:
        raise ValueError("limit must be non-negative")
    return list(keys[:limit])


def normalize_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def normalized_content_hash(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if len(normalized) not in {32, 64} or any(char not in "0123456789abcdef" for char in normalized):
        return None
    return normalized


def positive_int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value
