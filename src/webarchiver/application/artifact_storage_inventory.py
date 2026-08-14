from __future__ import annotations

import re
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol, cast

from sqlalchemy.orm import Session

from webarchiver.db.models import Artifact, ArtifactFile
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.storage.local_backend import LocalPackfileEntry


_PACKFILE_NAME_RE = re.compile(r"^(?P<file_id>[0-9]{20})\.pack$")
DEFAULT_LOCAL_PACK_DETAIL_LIMIT = 100
_INVENTORY_YIELD_PER = 1_000


@dataclass(slots=True)
class _BoundedCollector:
    limit: int
    values: list[object]
    count: int = 0

    @classmethod
    def create(cls, limit: int) -> _BoundedCollector:
        return cls(limit=limit, values=[])

    def add(self, value: object) -> None:
        self.count += 1
        if len(self.values) < self.limit:
            self.values.append(value)


class ArtifactStorage(Protocol):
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


class LocalPackfileInventoryStorage(ArtifactStorage, Protocol):
    def list_packfile_entries(self) -> list[LocalPackfileEntry]:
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
    limit: int | None = 100,
) -> dict[str, object]:
    storage = storage or build_storage()
    if is_local_packfile_storage(storage):
        require_supported_inventory_prefix(storage, prefix)
        inventory = inspect_local_packfile_storage(
            db,
            storage=storage,
            detail_limit=limit,
        )
        return {
            "mode": "audit",
            "storage_backend": type(storage).__name__,
            "prefix": None,
            **local_packfile_integrity_report(
                inventory,
                detail_limit=limit,
            ),
        }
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


def is_local_packfile_storage(storage: object) -> bool:
    return storage_capability_profile(storage).get("backend") == "local-packfile"


def require_supported_inventory_prefix(storage: object, prefix: str | None) -> None:
    if prefix is not None and is_local_packfile_storage(storage):
        raise ValueError(
            "prefix filtering is unsupported for local-packfile storage inventory"
        )


def inspect_local_packfile_storage(
    db: Session,
    *,
    storage: ArtifactStorage,
    detail_limit: int | None = None,
) -> dict[str, object]:
    """Compare pack metadata with canonical physical files.

    Counts deliberately use one of three explicit units: unique ``file_id``
    values, unique listed filesystem paths, or bytes.  A pack is physically
    valid only when its name is the exact 20-digit name used by
    :class:`LocalArtifactStorage` and it is at the backend's canonical path.

    This inspection intentionally never queries ``artifacts``.  Routine
    health checks are bounded by the number of packfiles, not by the number of
    archived payloads.
    """

    if not is_local_packfile_storage(storage):
        raise ValueError("local packfile inspection requires a local-packfile backend")
    effective_detail_limit = _validated_detail_limit(detail_limit)
    local_storage = cast(LocalPackfileInventoryStorage, storage)
    raw_entries = sorted(
        local_storage.list_packfile_entries(),
        key=lambda entry: entry.path,
    )
    listed_entries = [entry.path for entry in raw_entries]

    artifact_files: dict[int, int | None] = {}
    artifact_file_row_count = 0
    invalid_artifact_file_row_count = 0
    invalid_written_bytes = _BoundedCollector.create(effective_detail_limit)
    artifact_file_query = db.query(
        ArtifactFile.id,
        ArtifactFile.written_bytes,
    ).yield_per(_INVENTORY_YIELD_PER)
    for row in artifact_file_query:
        artifact_file_row_count += 1
        file_id = _positive_int_or_none(getattr(row, "id", None))
        if file_id is None or file_id in artifact_files:
            invalid_artifact_file_row_count += 1
            continue
        written_bytes = _nonnegative_int_or_none(
            getattr(row, "written_bytes", None)
        )
        artifact_files[file_id] = written_bytes
        if written_bytes is None:
            invalid_written_bytes.add(file_id)

    physical_by_file_id: dict[int, tuple[str, int]] = {}
    invalid_pack_paths: list[str] = []
    invalid_pack_file_paths: list[str] = []
    unreadable_pack_paths: list[str] = []
    symlink_pack_paths: list[str] = []
    nonregular_pack_paths: list[str] = []
    duplicate_pack_paths: list[str] = []
    duplicate_listing_paths: list[str] = []
    duplicate_listing_entry_count = 0
    invalid_pack_bytes = 0
    duplicate_pack_bytes = 0
    listed_pack_bytes = 0
    listed_file_count = 0
    seen_paths: set[str] = set()
    unique_entries: list[LocalPackfileEntry] = []
    for entry in raw_entries:
        key = entry.path
        if key in seen_paths:
            duplicate_listing_entry_count += 1
            if key not in duplicate_listing_paths:
                duplicate_listing_paths.append(key)
            continue
        seen_paths.add(key)
        unique_entries.append(entry)

    for entry in unique_entries:
        key = entry.path
        path = Path(key)
        mode = entry.mode
        if entry.stat_error is not None or mode is None:
            invalid_pack_paths.append(key)
            unreadable_pack_paths.append(key)
            continue
        if stat.S_ISLNK(mode):
            invalid_pack_paths.append(key)
            invalid_pack_file_paths.append(key)
            symlink_pack_paths.append(key)
            continue
        if not stat.S_ISREG(mode):
            invalid_pack_paths.append(key)
            invalid_pack_file_paths.append(key)
            nonregular_pack_paths.append(key)
            continue
        size_bytes = entry.size_bytes
        if size_bytes is None or size_bytes < 0:
            invalid_pack_paths.append(key)
            unreadable_pack_paths.append(key)
            continue
        listed_file_count += 1
        listed_pack_bytes += size_bytes
        match = _PACKFILE_NAME_RE.fullmatch(path.name)
        file_id = _positive_int_or_none(
            int(match.group("file_id")) if match is not None else None
        )
        if (
            file_id is None
            or path.name != f"{file_id:020d}.pack"
            or not _is_backend_canonical_pack_path(storage, path, file_id)
        ):
            invalid_pack_paths.append(key)
            invalid_pack_file_paths.append(key)
            invalid_pack_bytes += size_bytes
            continue
        if file_id in physical_by_file_id:
            duplicate_pack_paths.append(key)
            duplicate_pack_bytes += size_bytes
            continue
        physical_by_file_id[file_id] = (key, size_bytes)

    artifact_file_ids = set(artifact_files)
    physical_file_ids = set(physical_by_file_id)
    missing_pack_file_ids = sorted(artifact_file_ids - physical_file_ids)
    physical_orphan_file_ids = sorted(physical_file_ids - artifact_file_ids)
    physical_orphan_pack_paths = sorted(
        physical_by_file_id[file_id][0] for file_id in physical_orphan_file_ids
    )
    physical_orphan_bytes = sum(
        physical_by_file_id[file_id][1] for file_id in physical_orphan_file_ids
    )
    truncated_pack_file_ids = sorted(
        file_id
        for file_id, written_bytes in artifact_files.items()
        if file_id in physical_by_file_id
        and written_bytes is not None
        and physical_by_file_id[file_id][1] < written_bytes
    )

    file_size_comparisons: list[dict[str, object]] = []
    physical_tail_bytes = 0
    physical_tail_file_ids: list[int] = []
    metadata_written_bytes = 0
    file_size_comparison_count = 0
    for file_id in sorted(artifact_file_ids):
        written_bytes = artifact_files[file_id]
        if written_bytes is None:
            continue
        file_size_comparison_count += 1
        metadata_written_bytes += written_bytes
        physical = physical_by_file_id.get(file_id)
        physical_size_bytes = physical[1] if physical is not None else None
        file_physical_tail_bytes = (
            max(physical_size_bytes - written_bytes, 0)
            if physical_size_bytes is not None
            else 0
        )
        if file_physical_tail_bytes:
            physical_tail_file_ids.append(file_id)
            physical_tail_bytes += file_physical_tail_bytes
        if len(file_size_comparisons) < effective_detail_limit:
            file_size_comparisons.append(
                {
                    "file_id": file_id,
                    "written_bytes": written_bytes,
                    "physical_size_bytes": physical_size_bytes,
                    "physical_tail_bytes": file_physical_tail_bytes,
                }
            )

    valid_physical_pack_bytes = sum(size for _path, size in physical_by_file_id.values())

    issue_categories = sorted(
        category
        for category, present in {
            "physical_orphan_pack": bool(physical_orphan_pack_paths),
            "missing_pack": bool(missing_pack_file_ids),
            "truncated_pack": bool(truncated_pack_file_ids),
            "invalid_written_bytes": invalid_written_bytes.count > 0,
            "invalid_artifact_file_row": invalid_artifact_file_row_count > 0,
            "invalid_pack_path": bool(invalid_pack_paths),
            "symlink_pack_path": bool(symlink_pack_paths),
            "nonregular_pack_path": bool(nonregular_pack_paths),
            "duplicate_pack": bool(duplicate_pack_paths),
            "duplicate_listing_entry": duplicate_listing_entry_count > 0,
        }.items()
        if present
    )
    return {
        "integrity_status": (
            "healthy" if not issue_categories else "needs_attention"
        ),
        "integrity_issue_categories_count": len(issue_categories),
        "integrity_issue_categories": issue_categories,
        "artifact_file_row_count": artifact_file_row_count,
        "metadata_written_bytes": metadata_written_bytes,
        "physical_tail_bytes": physical_tail_bytes,
        "physical_tail_file_ids": physical_tail_file_ids,
        "physical_tail_file_ids_count": len(physical_tail_file_ids),
        "file_size_comparisons": file_size_comparisons,
        "file_size_comparisons_count": file_size_comparison_count,
        "listed_entry_count": len(listed_entries),
        "listed_unique_path_count": len(unique_entries),
        "listed_pack_count": listed_file_count,
        "listed_pack_bytes": listed_pack_bytes,
        "valid_physical_pack_count": len(physical_by_file_id),
        "valid_physical_pack_bytes": valid_physical_pack_bytes,
        "physical_orphan_file_ids": physical_orphan_file_ids,
        "physical_orphan_file_ids_count": len(physical_orphan_file_ids),
        "physical_orphan_pack_paths": physical_orphan_pack_paths,
        "physical_orphan_pack_paths_count": len(physical_orphan_pack_paths),
        "physical_orphan_bytes": physical_orphan_bytes,
        "missing_pack_file_ids": missing_pack_file_ids,
        "missing_pack_file_ids_count": len(missing_pack_file_ids),
        "truncated_pack_file_ids": truncated_pack_file_ids,
        "truncated_pack_file_ids_count": len(truncated_pack_file_ids),
        "invalid_pack_paths": sorted(invalid_pack_paths),
        "invalid_pack_paths_count": len(invalid_pack_paths),
        "invalid_pack_file_paths": sorted(invalid_pack_file_paths),
        "invalid_pack_file_paths_count": len(invalid_pack_file_paths),
        "invalid_pack_bytes": invalid_pack_bytes,
        "unreadable_pack_paths": sorted(unreadable_pack_paths),
        "unreadable_pack_paths_count": len(unreadable_pack_paths),
        "symlink_pack_paths": sorted(symlink_pack_paths),
        "symlink_pack_paths_count": len(symlink_pack_paths),
        "nonregular_pack_paths": sorted(nonregular_pack_paths),
        "nonregular_pack_paths_count": len(nonregular_pack_paths),
        "duplicate_pack_paths": sorted(duplicate_pack_paths),
        "duplicate_pack_paths_count": len(duplicate_pack_paths),
        "duplicate_pack_bytes": duplicate_pack_bytes,
        "duplicate_listing_paths": sorted(duplicate_listing_paths),
        "duplicate_listing_paths_count": len(duplicate_listing_paths),
        "duplicate_listing_entry_count": duplicate_listing_entry_count,
        "invalid_written_bytes_file_ids": sorted(invalid_written_bytes.values),
        "invalid_written_bytes_file_ids_count": invalid_written_bytes.count,
        "invalid_artifact_file_row_count": invalid_artifact_file_row_count,
    }


def local_packfile_integrity_report(
    inventory: dict[str, object],
    *,
    detail_limit: int | None = DEFAULT_LOCAL_PACK_DETAIL_LIMIT,
) -> dict[str, object]:
    limit = _validated_detail_limit(detail_limit)
    report: dict[str, object] = {
        "detail_limit": limit,
        "integrity_status": inventory["integrity_status"],
        "artifact_file_row_count": inventory["artifact_file_row_count"],
        "listed_entry_count": inventory["listed_entry_count"],
        "listed_unique_path_count": inventory["listed_unique_path_count"],
        "listed_pack_count": inventory["listed_pack_count"],
        "listed_pack_bytes": inventory["listed_pack_bytes"],
        "valid_physical_pack_count": inventory["valid_physical_pack_count"],
        "valid_physical_pack_bytes": inventory["valid_physical_pack_bytes"],
        "physical_orphan_bytes": inventory["physical_orphan_bytes"],
        "metadata_written_bytes": inventory["metadata_written_bytes"],
        "physical_tail_bytes": inventory["physical_tail_bytes"],
        "invalid_pack_bytes": inventory["invalid_pack_bytes"],
        "duplicate_pack_bytes": inventory["duplicate_pack_bytes"],
        "duplicate_listing_entry_count": inventory[
            "duplicate_listing_entry_count"
        ],
        "invalid_artifact_file_row_count": inventory[
            "invalid_artifact_file_row_count"
        ],
    }
    diagnostics = (
        ("integrity_issue_categories", "integrity_issue_categories_count"),
        ("physical_orphan_file_ids", "physical_orphan_file_ids_count"),
        ("physical_orphan_pack_paths", "physical_orphan_pack_paths_count"),
        ("physical_tail_file_ids", "physical_tail_file_ids_count"),
        ("file_size_comparisons", "file_size_comparisons_count"),
        ("missing_pack_file_ids", "missing_pack_file_ids_count"),
        ("truncated_pack_file_ids", "truncated_pack_file_ids_count"),
        ("invalid_pack_paths", "invalid_pack_paths_count"),
        ("invalid_pack_file_paths", "invalid_pack_file_paths_count"),
        ("unreadable_pack_paths", "unreadable_pack_paths_count"),
        ("symlink_pack_paths", "symlink_pack_paths_count"),
        ("nonregular_pack_paths", "nonregular_pack_paths_count"),
        ("duplicate_pack_paths", "duplicate_pack_paths_count"),
        ("duplicate_listing_paths", "duplicate_listing_paths_count"),
        (
            "invalid_written_bytes_file_ids",
            "invalid_written_bytes_file_ids_count",
        ),
    )
    for key, count_key in diagnostics:
        _add_bounded_diagnostic(
            report,
            inventory,
            key=key,
            count_key=count_key,
            limit=limit,
        )
    return report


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


def _positive_int_or_none(value: object) -> int | None:
    parsed = _nonnegative_int_or_none(value)
    return parsed if parsed is not None and parsed > 0 else None


def _nonnegative_int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _is_backend_canonical_pack_path(
    storage: object,
    path: Path,
    file_id: int,
) -> bool:
    path_builder = getattr(storage, "_packfile_path", None)
    if not callable(path_builder):
        return True
    try:
        expected = Path(path_builder(file_id))
    except (OSError, TypeError, ValueError):
        return False
    return path.absolute() == expected.absolute()


def _validated_detail_limit(value: int | None) -> int:
    if value is None:
        return DEFAULT_LOCAL_PACK_DETAIL_LIMIT
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("detail_limit must be a non-negative integer")
    return value


def _add_bounded_diagnostic(
    report: dict[str, object],
    inventory: dict[str, object],
    *,
    key: str,
    count_key: str,
    limit: int,
) -> None:
    raw_values = inventory.get(key)
    values = list(raw_values) if isinstance(raw_values, (list, tuple)) else []
    total = int(inventory.get(count_key, len(values)))
    sample = values[:limit]
    report[key] = sample
    report[f"{key}_count"] = total
    report[f"{key}_truncated"] = len(sample) < total
