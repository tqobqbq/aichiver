from __future__ import annotations

import heapq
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


@dataclass(slots=True)
class _PackRangeAccumulator:
    file_id: int
    written_bytes: int | None
    detail_limit: int
    live_artifact_count: int = 0
    logical_referenced_bytes: int = 0
    union_bytes: int = 0
    union_range_count: int = 0
    union_ranges: list[dict[str, int]] | None = None
    _union_start: int | None = None
    _union_end: int | None = None
    allocated_union_bytes: int = 0
    allocated_last_end: int = 0
    _allocated_start: int | None = None
    _allocated_end: int | None = None
    _active_heap: list[tuple[int, int, int]] | None = None
    _next_active_sequence: int = 0

    def __post_init__(self) -> None:
        self.union_ranges = []
        self._active_heap = []

    def add(
        self,
        *,
        offset: int,
        end: int,
        artifact_id: int,
        size_bytes: int,
        overlap_pairs: _BoundedCollector,
    ) -> None:
        self.live_artifact_count += 1
        self.logical_referenced_bytes += size_bytes
        if size_bytes <= 0:
            return

        self._add_union_interval(offset, end)
        if self.written_bytes is not None and offset < self.written_bytes:
            clipped_end = min(end, self.written_bytes)
            if clipped_end > offset:
                self._add_allocated_interval(offset, clipped_end)

        active_heap = self._active_heap
        assert active_heap is not None
        while active_heap and active_heap[0][0] <= offset:
            heapq.heappop(active_heap)
        active_count = len(active_heap)
        overlap_pairs.count += active_count
        remaining_samples = overlap_pairs.limit - len(overlap_pairs.values)
        if remaining_samples > 0:
            for _active_end, _sequence, left_artifact_id in sorted(
                active_heap,
                key=lambda item: item[1],
            ):
                overlap_pairs.values.append(
                    {
                        "file_id": self.file_id,
                        "left_artifact_id": left_artifact_id,
                        "right_artifact_id": artifact_id,
                    }
                )
                remaining_samples -= 1
                if remaining_samples == 0:
                    break
        sequence = self._next_active_sequence
        self._next_active_sequence += 1
        heapq.heappush(active_heap, (end, sequence, artifact_id))

    def finish(self) -> dict[str, object]:
        self._finish_union_interval()
        self._finish_allocated_interval()
        return {
            "file_id": self.file_id,
            "live_artifact_count": self.live_artifact_count,
            "logical_referenced_bytes": self.logical_referenced_bytes,
            "live_range_union_bytes": self.union_bytes,
            "allocated_live_range_union_bytes": self.allocated_union_bytes,
            "allocated_last_referenced_end": self.allocated_last_end,
            "union_range_count": self.union_range_count,
            "union_ranges": list(self.union_ranges or ()),
        }

    def _add_union_interval(self, offset: int, end: int) -> None:
        if self._union_start is None:
            self._union_start, self._union_end = offset, end
            return
        assert self._union_end is not None
        if offset > self._union_end:
            self._finish_union_interval()
            self._union_start, self._union_end = offset, end
            return
        self._union_end = max(self._union_end, end)

    def _finish_union_interval(self) -> None:
        if self._union_start is None or self._union_end is None:
            return
        size_bytes = self._union_end - self._union_start
        self.union_bytes += size_bytes
        self.union_range_count += 1
        union_ranges = self.union_ranges
        assert union_ranges is not None
        if len(union_ranges) < self.detail_limit:
            union_ranges.append(
                {
                    "offset": self._union_start,
                    "end": self._union_end,
                    "size_bytes": size_bytes,
                }
            )
        self._union_start = None
        self._union_end = None

    def _add_allocated_interval(self, offset: int, end: int) -> None:
        if self._allocated_start is None:
            self._allocated_start, self._allocated_end = offset, end
            return
        assert self._allocated_end is not None
        if offset > self._allocated_end:
            self._finish_allocated_interval()
            self._allocated_start, self._allocated_end = offset, end
            return
        self._allocated_end = max(self._allocated_end, end)

    def _finish_allocated_interval(self) -> None:
        if self._allocated_start is None or self._allocated_end is None:
            return
        self.allocated_union_bytes += self._allocated_end - self._allocated_start
        self.allocated_last_end = self._allocated_end
        self._allocated_start = None
        self._allocated_end = None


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
    """Join pack metadata, canonical physical files, and live byte ranges.

    Counts deliberately use one of three explicit units: unique ``file_id``
    values, unique listed filesystem paths, or bytes.  A pack is physically
    valid only when its name is the exact 20-digit name used by
    :class:`LocalArtifactStorage` and it is at the backend's canonical path.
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
    live_pack_file_ids: set[int] = set()
    invalid_range_artifact_ids = _BoundedCollector.create(effective_detail_limit)
    invalid_range_row_count = 0
    missing_artifact_file_row_artifact_ids = _BoundedCollector.create(
        effective_detail_limit
    )
    range_beyond_eof_artifact_ids = _BoundedCollector.create(
        effective_detail_limit
    )
    range_beyond_written_bytes_artifact_ids = _BoundedCollector.create(
        effective_detail_limit
    )
    overlap_pairs = _BoundedCollector.create(effective_detail_limit)
    active_artifact_count = 0
    logical_referenced_bytes = 0
    live_range_union_bytes = 0
    range_summaries: dict[int, dict[str, object]] = {}
    live_range_unions: list[dict[str, object]] = []
    current_ranges: _PackRangeAccumulator | None = None
    active_artifact_query = (
        db.query(
            Artifact.id,
            Artifact.file_id,
            Artifact.offset,
            Artifact.size_bytes,
        )
        .filter(Artifact.is_deleted.is_(False))
        .order_by(
            Artifact.file_id.asc(),
            Artifact.offset.asc(),
            Artifact.size_bytes.asc(),
            Artifact.id.asc(),
        )
        .yield_per(_INVENTORY_YIELD_PER)
    )
    for row in active_artifact_query:
        active_artifact_count += 1
        artifact_id = _positive_int_or_none(getattr(row, "id", None))
        file_id = _positive_int_or_none(getattr(row, "file_id", None))
        offset = _nonnegative_int_or_none(getattr(row, "offset", None))
        size_bytes = _nonnegative_int_or_none(getattr(row, "size_bytes", None))
        if file_id is not None:
            live_pack_file_ids.add(file_id)
        if artifact_id is None or file_id is None or offset is None or size_bytes is None:
            invalid_range_row_count += 1
            if artifact_id is not None:
                invalid_range_artifact_ids.add(artifact_id)
            continue
        logical_referenced_bytes += size_bytes
        end = offset + size_bytes
        if current_ranges is not None and current_ranges.file_id != file_id:
            summary = current_ranges.finish()
            range_summaries[current_ranges.file_id] = summary
            live_range_union_bytes += int(summary["live_range_union_bytes"])
            if len(live_range_unions) < effective_detail_limit:
                live_range_unions.append(_live_range_union_detail(summary))
            current_ranges = None
        if current_ranges is None:
            current_ranges = _PackRangeAccumulator(
                file_id=file_id,
                written_bytes=artifact_files.get(file_id),
                detail_limit=(
                    effective_detail_limit
                    if len(range_summaries) < effective_detail_limit
                    else 0
                ),
            )
        current_ranges.add(
            offset=offset,
            end=end,
            artifact_id=artifact_id,
            size_bytes=size_bytes,
            overlap_pairs=overlap_pairs,
        )

        if file_id not in artifact_files:
            missing_artifact_file_row_artifact_ids.add(artifact_id)
        else:
            written_bytes = artifact_files[file_id]
            if written_bytes is not None and end > written_bytes:
                range_beyond_written_bytes_artifact_ids.add(artifact_id)
        physical = physical_by_file_id.get(file_id)
        if physical is not None and end > physical[1]:
            range_beyond_eof_artifact_ids.add(artifact_id)
    if current_ranges is not None:
        summary = current_ranges.finish()
        range_summaries[current_ranges.file_id] = summary
        live_range_union_bytes += int(summary["live_range_union_bytes"])
        if len(live_range_unions) < effective_detail_limit:
            live_range_unions.append(_live_range_union_detail(summary))

    missing_pack_file_ids = sorted(artifact_file_ids - physical_file_ids)
    missing_live_pack_file_ids = sorted(live_pack_file_ids - physical_file_ids)
    missing_live_metadata_file_ids = sorted(live_pack_file_ids - artifact_file_ids)
    missing_reference_file_ids = sorted(
        live_pack_file_ids - (artifact_file_ids & physical_file_ids)
    )
    physical_orphan_file_ids = sorted(physical_file_ids - artifact_file_ids)
    physical_orphan_pack_paths = sorted(
        physical_by_file_id[file_id][0] for file_id in physical_orphan_file_ids
    )
    physical_orphan_bytes = sum(
        physical_by_file_id[file_id][1] for file_id in physical_orphan_file_ids
    )
    unreferenced_physical_orphan_file_ids = sorted(
        (physical_file_ids - artifact_file_ids) - live_pack_file_ids
    )
    unreferenced_physical_orphan_pack_paths = sorted(
        physical_by_file_id[file_id][0]
        for file_id in unreferenced_physical_orphan_file_ids
    )
    reclaimable_pack_file_ids = sorted(
        (artifact_file_ids & physical_file_ids) - live_pack_file_ids
    )
    reclaimable_pack_paths = sorted(
        physical_by_file_id[file_id][0] for file_id in reclaimable_pack_file_ids
    )
    reclaimable_pack_bytes = sum(
        physical_by_file_id[file_id][1] for file_id in reclaimable_pack_file_ids
    )
    metadata_only_file_ids = sorted(artifact_file_ids - physical_file_ids)
    truncated_pack_file_ids = sorted(
        file_id
        for file_id, written_bytes in artifact_files.items()
        if file_id in physical_by_file_id
        and written_bytes is not None
        and physical_by_file_id[file_id][1] < written_bytes
    )

    hole_bytes = 0
    unused_written_bytes = 0
    unreferenced_tail_bytes = 0
    pack_usage: list[dict[str, object]] = []
    physical_tail_bytes = 0
    physical_tail_file_ids: list[int] = []
    metadata_written_bytes = 0
    pack_usage_count = 0
    for file_id in sorted(artifact_file_ids):
        written_bytes = artifact_files[file_id]
        if written_bytes is None:
            continue
        pack_usage_count += 1
        metadata_written_bytes += written_bytes
        summary = range_summaries.get(file_id, {})
        allocated_union_bytes = int(
            summary.get("allocated_live_range_union_bytes", 0)
        )
        last_referenced_end = int(
            summary.get("allocated_last_referenced_end", 0)
        )
        file_hole_bytes = last_referenced_end - allocated_union_bytes
        file_tail_bytes = written_bytes - last_referenced_end
        file_unused_bytes = written_bytes - allocated_union_bytes
        hole_bytes += file_hole_bytes
        unreferenced_tail_bytes += file_tail_bytes
        unused_written_bytes += file_unused_bytes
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
        if len(pack_usage) < effective_detail_limit:
            pack_usage.append(
                {
                    "file_id": file_id,
                    "live_artifact_count": int(
                        summary.get("live_artifact_count", 0)
                    ),
                    "logical_referenced_bytes": int(
                        summary.get("logical_referenced_bytes", 0)
                    ),
                    "live_range_union_bytes": int(
                        summary.get("live_range_union_bytes", 0)
                    ),
                    "written_bytes": written_bytes,
                    "allocated_live_range_union_bytes": allocated_union_bytes,
                    "hole_bytes": file_hole_bytes,
                    "unreferenced_tail_bytes": file_tail_bytes,
                    "unused_written_bytes": file_unused_bytes,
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
            "range_beyond_eof": range_beyond_eof_artifact_ids.count > 0,
            "range_beyond_written_bytes": (
                range_beyond_written_bytes_artifact_ids.count > 0
            ),
            "overlapping_live_range": overlap_pairs.count > 0,
            "invalid_live_range": invalid_range_row_count > 0,
            "live_artifact_missing_metadata": (
                missing_artifact_file_row_artifact_ids.count > 0
            ),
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
        "artifact_file_ids": sorted(artifact_file_ids),
        "artifact_file_ids_count": len(artifact_file_ids),
        "artifact_file_row_count": artifact_file_row_count,
        "active_artifact_count": active_artifact_count,
        "live_pack_file_ids": sorted(live_pack_file_ids),
        "live_pack_file_ids_count": len(live_pack_file_ids),
        "missing_reference_file_ids": missing_reference_file_ids,
        "missing_reference_file_ids_count": len(missing_reference_file_ids),
        "missing_live_pack_file_ids": missing_live_pack_file_ids,
        "missing_live_pack_file_ids_count": len(missing_live_pack_file_ids),
        "missing_live_metadata_file_ids": missing_live_metadata_file_ids,
        "missing_live_metadata_file_ids_count": len(
            missing_live_metadata_file_ids
        ),
        "logical_referenced_bytes": logical_referenced_bytes,
        "live_range_union_bytes": live_range_union_bytes,
        "overlap_bytes": logical_referenced_bytes - live_range_union_bytes,
        "live_range_unions": live_range_unions,
        "live_range_unions_count": len(range_summaries),
        "metadata_written_bytes": metadata_written_bytes,
        "usage_metric_scope": "artifact_file_written_bytes",
        "hole_bytes": hole_bytes,
        "unreferenced_tail_bytes": unreferenced_tail_bytes,
        "unused_written_bytes": unused_written_bytes,
        "physical_tail_bytes": physical_tail_bytes,
        "physical_tail_file_ids": physical_tail_file_ids,
        "physical_tail_file_ids_count": len(physical_tail_file_ids),
        "pack_usage": pack_usage,
        "pack_usage_count": pack_usage_count,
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
        "unreferenced_physical_orphan_file_ids": unreferenced_physical_orphan_file_ids,
        "unreferenced_physical_orphan_file_ids_count": len(
            unreferenced_physical_orphan_file_ids
        ),
        "unreferenced_physical_orphan_pack_paths": unreferenced_physical_orphan_pack_paths,
        "unreferenced_physical_orphan_pack_paths_count": len(
            unreferenced_physical_orphan_pack_paths
        ),
        "reclaimable_pack_file_ids": reclaimable_pack_file_ids,
        "reclaimable_pack_file_ids_count": len(reclaimable_pack_file_ids),
        "reclaimable_pack_paths": reclaimable_pack_paths,
        "reclaimable_pack_paths_count": len(reclaimable_pack_paths),
        "reclaimable_pack_bytes": reclaimable_pack_bytes,
        "metadata_only_file_ids": metadata_only_file_ids,
        "metadata_only_file_ids_count": len(metadata_only_file_ids),
        "missing_pack_file_ids": missing_pack_file_ids,
        "missing_pack_file_ids_count": len(missing_pack_file_ids),
        "truncated_pack_file_ids": truncated_pack_file_ids,
        "truncated_pack_file_ids_count": len(truncated_pack_file_ids),
        "range_beyond_eof_artifact_ids": sorted(
            range_beyond_eof_artifact_ids.values
        ),
        "range_beyond_eof_artifact_ids_count": range_beyond_eof_artifact_ids.count,
        "range_beyond_written_bytes_artifact_ids": sorted(
            range_beyond_written_bytes_artifact_ids.values
        ),
        "range_beyond_written_bytes_artifact_ids_count": (
            range_beyond_written_bytes_artifact_ids.count
        ),
        "overlap_pairs": overlap_pairs.values,
        "overlap_pairs_count": overlap_pairs.count,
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
        "invalid_range_artifact_ids": sorted(invalid_range_artifact_ids.values),
        "invalid_range_artifact_ids_count": invalid_range_artifact_ids.count,
        "invalid_range_row_count": invalid_range_row_count,
        "missing_artifact_file_row_artifact_ids": sorted(
            missing_artifact_file_row_artifact_ids.values
        ),
        "missing_artifact_file_row_artifact_ids_count": (
            missing_artifact_file_row_artifact_ids.count
        ),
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
        "active_artifact_count": inventory["active_artifact_count"],
        "listed_entry_count": inventory["listed_entry_count"],
        "listed_unique_path_count": inventory["listed_unique_path_count"],
        "listed_pack_count": inventory["listed_pack_count"],
        "listed_pack_bytes": inventory["listed_pack_bytes"],
        "valid_physical_pack_count": inventory["valid_physical_pack_count"],
        "valid_physical_pack_bytes": inventory["valid_physical_pack_bytes"],
        "physical_orphan_bytes": inventory["physical_orphan_bytes"],
        "reclaimable_pack_bytes": inventory["reclaimable_pack_bytes"],
        "logical_referenced_bytes": inventory["logical_referenced_bytes"],
        "live_range_union_bytes": inventory["live_range_union_bytes"],
        "overlap_bytes": inventory["overlap_bytes"],
        "metadata_written_bytes": inventory["metadata_written_bytes"],
        "usage_metric_scope": inventory["usage_metric_scope"],
        "hole_bytes": inventory["hole_bytes"],
        "unreferenced_tail_bytes": inventory["unreferenced_tail_bytes"],
        "unused_written_bytes": inventory["unused_written_bytes"],
        "physical_tail_bytes": inventory["physical_tail_bytes"],
        "invalid_pack_bytes": inventory["invalid_pack_bytes"],
        "duplicate_pack_bytes": inventory["duplicate_pack_bytes"],
        "duplicate_listing_entry_count": inventory[
            "duplicate_listing_entry_count"
        ],
        "invalid_range_row_count": inventory["invalid_range_row_count"],
        "invalid_artifact_file_row_count": inventory[
            "invalid_artifact_file_row_count"
        ],
    }
    diagnostics = (
        ("integrity_issue_categories", "integrity_issue_categories_count"),
        ("live_pack_file_ids", "live_pack_file_ids_count"),
        ("missing_reference_file_ids", "missing_reference_file_ids_count"),
        ("missing_live_pack_file_ids", "missing_live_pack_file_ids_count"),
        (
            "missing_live_metadata_file_ids",
            "missing_live_metadata_file_ids_count",
        ),
        ("physical_orphan_file_ids", "physical_orphan_file_ids_count"),
        ("physical_orphan_pack_paths", "physical_orphan_pack_paths_count"),
        ("reclaimable_pack_file_ids", "reclaimable_pack_file_ids_count"),
        ("reclaimable_pack_paths", "reclaimable_pack_paths_count"),
        ("metadata_only_file_ids", "metadata_only_file_ids_count"),
        ("live_range_unions", "live_range_unions_count"),
        ("physical_tail_file_ids", "physical_tail_file_ids_count"),
        ("pack_usage", "pack_usage_count"),
        ("missing_pack_file_ids", "missing_pack_file_ids_count"),
        ("truncated_pack_file_ids", "truncated_pack_file_ids_count"),
        (
            "range_beyond_eof_artifact_ids",
            "range_beyond_eof_artifact_ids_count",
        ),
        (
            "range_beyond_written_bytes_artifact_ids",
            "range_beyond_written_bytes_artifact_ids_count",
        ),
        ("overlap_pairs", "overlap_pairs_count"),
        ("invalid_pack_paths", "invalid_pack_paths_count"),
        ("invalid_pack_file_paths", "invalid_pack_file_paths_count"),
        ("unreadable_pack_paths", "unreadable_pack_paths_count"),
        ("symlink_pack_paths", "symlink_pack_paths_count"),
        ("nonregular_pack_paths", "nonregular_pack_paths_count"),
        ("duplicate_pack_paths", "duplicate_pack_paths_count"),
        ("duplicate_listing_paths", "duplicate_listing_paths_count"),
        ("invalid_range_artifact_ids", "invalid_range_artifact_ids_count"),
        (
            "missing_artifact_file_row_artifact_ids",
            "missing_artifact_file_row_artifact_ids_count",
        ),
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
    if key == "live_range_unions":
        bounded_unions: list[dict[str, object]] = []
        for item in sample:
            if not isinstance(item, dict):
                continue
            bounded = dict(item)
            ranges = list(item.get("ranges") or ())
            range_count = int(item.get("range_count", len(ranges)))
            bounded["ranges"] = ranges[:limit]
            bounded["range_count"] = range_count
            bounded["ranges_truncated"] = len(bounded["ranges"]) < range_count
            bounded_unions.append(bounded)
        sample = bounded_unions
    report[key] = sample
    report[f"{key}_count"] = total
    report[f"{key}_truncated"] = len(sample) < total


def _live_range_union_detail(summary: dict[str, object]) -> dict[str, object]:
    ranges = list(summary.get("union_ranges") or ())
    range_count = int(summary.get("union_range_count", len(ranges)))
    return {
        "file_id": summary["file_id"],
        "ranges": ranges,
        "range_count": range_count,
        "ranges_truncated": len(ranges) < range_count,
        "union_bytes": summary["live_range_union_bytes"],
    }


def _merge_byte_ranges(ranges) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for offset, end in sorted(ranges):
        if end <= offset:
            continue
        if not merged or offset > merged[-1][1]:
            merged.append((offset, end))
            continue
        previous_offset, previous_end = merged[-1]
        merged[-1] = (previous_offset, max(previous_end, end))
    return merged
