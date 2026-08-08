from __future__ import annotations

from contextlib import suppress
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

import xxhash
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

from webarchiver.db.models import ArtifactFile
from webarchiver.storage.artifacts import StoredArtifact


DEFAULT_ARTIFACT_PACKFILE_MAX_BYTES = 10 * 1024 * 1024 * 1024
_ARTIFACT_COMPARE_CHUNK_BYTES = 1024 * 1024
_PACK_KEY_RE = re.compile(r"^artifact-pack://(?P<file_id>\d+)/(?P<offset>\d+)/(?P<size>\d+)$")
_PENDING_PACK_SYNCS_INFO_KEY = "webarchiver.local_artifact_pending_pack_syncs"
_DIRECTORY_OPEN_FLAGS = os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW
_PACKFILE_READ_FLAGS = (
    os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
)
_PACKFILE_WRITE_FLAGS = os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK


@dataclass(frozen=True, slots=True)
class LocalPackfileEntry:
    path: str
    mode: int | None
    size_bytes: int | None
    stat_error: str | None = None


@dataclass(slots=True)
class _OpenedDirectory:
    path: Path
    descriptor: int
    identity: tuple[int, int]


@dataclass(slots=True)
class _OpenedPackfile:
    path: Path
    name: str
    descriptor: int
    identity: tuple[int, int]
    root_path: Path
    root_identity: tuple[int, int]
    pack_root_path: Path
    pack_root_identity: tuple[int, int]
    created: bool
    pack_root_created: bool


@dataclass(slots=True)
class _PendingPackSync:
    path: Path
    name: str
    descriptor: int
    identity: tuple[int, int]
    root_path: Path
    root_identity: tuple[int, int]
    pack_root_path: Path
    pack_root_identity: tuple[int, int]
    required_end: int
    sync_pack_root: bool
    sync_storage_root: bool


@dataclass(slots=True)
class _PendingPackSyncs:
    packfiles: dict[Path, _PendingPackSync] = field(default_factory=dict)


def _stage_packfile_sync(
    db: Session,
    opened: _OpenedPackfile,
    *,
    required_end: int,
    sync_pack_root: bool,
    sync_storage_root: bool,
) -> None:
    if required_end < 0:
        raise ValueError("required packfile end must be non-negative")
    pending = db.info.get(_PENDING_PACK_SYNCS_INFO_KEY)
    if not isinstance(pending, _PendingPackSyncs):
        pending = _PendingPackSyncs()
        db.info[_PENDING_PACK_SYNCS_INFO_KEY] = pending
    current = pending.packfiles.get(opened.path)
    if current is not None:
        if (
            current.identity != opened.identity
            or current.root_identity != opened.root_identity
            or current.pack_root_identity != opened.pack_root_identity
        ):
            raise RuntimeError(
                "artifact storage identity changed within one database transaction"
            )
        current.required_end = max(current.required_end, required_end)
        current.sync_pack_root |= sync_pack_root
        current.sync_storage_root |= sync_storage_root
        os.close(opened.descriptor)
        return
    pending.packfiles[opened.path] = _PendingPackSync(
        path=opened.path,
        name=opened.name,
        descriptor=opened.descriptor,
        identity=opened.identity,
        root_path=opened.root_path,
        root_identity=opened.root_identity,
        pack_root_path=opened.pack_root_path,
        pack_root_identity=opened.pack_root_identity,
        required_end=required_end,
        sync_pack_root=sync_pack_root,
        sync_storage_root=sync_storage_root,
    )


def _file_identity(metadata: os.stat_result) -> tuple[int, int]:
    return int(metadata.st_dev), int(metadata.st_ino)


def _absolute_path(path: str | Path) -> Path:
    return Path(os.path.abspath(os.fspath(Path(path).expanduser())))


def _fsync_directory(directory: _OpenedDirectory) -> None:
    os.fsync(directory.descriptor)


def _open_directory(path: Path, *, create: bool) -> _OpenedDirectory:
    absolute = _absolute_path(path)
    descriptor = os.open("/", _DIRECTORY_OPEN_FLAGS)
    current_path = Path("/")
    created_any = False
    try:
        for component in absolute.parts[1:]:
            try:
                child = os.open(
                    component,
                    _DIRECTORY_OPEN_FLAGS,
                    dir_fd=descriptor,
                )
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(component, mode=0o777, dir_fd=descriptor)
                except FileExistsError:
                    pass
                _fsync_directory(
                    _OpenedDirectory(
                        path=current_path,
                        descriptor=descriptor,
                        identity=_file_identity(os.fstat(descriptor)),
                    )
                )
                child = os.open(
                    component,
                    _DIRECTORY_OPEN_FLAGS,
                    dir_fd=descriptor,
                )
                created_any = True
            except OSError as exc:
                raise RuntimeError(
                    f"artifact storage directory is a symlink or non-directory: {current_path / component}"
                ) from exc
            os.close(descriptor)
            descriptor = child
            current_path /= component
        metadata = os.fstat(descriptor)
        if not stat.S_ISDIR(metadata.st_mode):
            raise RuntimeError(
                f"artifact storage path is not a directory: {absolute}"
            )
        opened = _OpenedDirectory(
            path=absolute,
            descriptor=descriptor,
            identity=_file_identity(metadata),
        )
        if created_any:
            _fsync_directory(opened)
        return opened
    except BaseException:
        os.close(descriptor)
        raise


def _open_child_directory(
    parent: _OpenedDirectory,
    name: str,
    *,
    create: bool,
) -> tuple[_OpenedDirectory, bool]:
    created = False
    try:
        descriptor = os.open(name, _DIRECTORY_OPEN_FLAGS, dir_fd=parent.descriptor)
    except FileNotFoundError:
        if not create:
            raise
        try:
            os.mkdir(name, mode=0o777, dir_fd=parent.descriptor)
            created = True
        except FileExistsError:
            pass
        descriptor = os.open(name, _DIRECTORY_OPEN_FLAGS, dir_fd=parent.descriptor)
    except OSError as exc:
        raise RuntimeError(
            f"artifact storage directory is a symlink or non-directory: {parent.path / name}"
        ) from exc
    try:
        metadata = os.fstat(descriptor)
    except BaseException:
        os.close(descriptor)
        raise
    if not stat.S_ISDIR(metadata.st_mode):
        os.close(descriptor)
        raise RuntimeError(
            f"artifact storage path is not a directory: {parent.path / name}"
        )
    return (
        _OpenedDirectory(
            path=parent.path / name,
            descriptor=descriptor,
            identity=_file_identity(metadata),
        ),
        created,
    )


def _fsync_packfile(pending: _PendingPackSync) -> None:
    metadata = os.fstat(pending.descriptor)
    if not stat.S_ISREG(metadata.st_mode) or _file_identity(metadata) != pending.identity:
        raise RuntimeError(f"pending artifact packfile identity changed: {pending.path}")
    physical_size = int(metadata.st_size)
    if physical_size < pending.required_end:
        raise RuntimeError(
            "artifact packfile is shorter than the pending database range: "
            f"path={pending.path}, required_end={pending.required_end}, physical_size={physical_size}"
        )
    os.fsync(pending.descriptor)


def _close_directory(directory: _OpenedDirectory | None) -> None:
    if directory is not None:
        os.close(directory.descriptor)


def _close_pending_packfiles(pending: _PendingPackSyncs) -> None:
    for packfile in pending.packfiles.values():
        with suppress(OSError):
            os.close(packfile.descriptor)


@event.listens_for(Session, "before_commit")
def _sync_pending_packfiles_before_commit(session: Session) -> None:
    # Releasing a SAVEPOINT is not the durability boundary. The same listener
    # runs again for the root transaction commit, after the nested transaction
    # has ended.
    if session.in_nested_transaction():
        return
    pending = session.info.get(_PENDING_PACK_SYNCS_INFO_KEY)
    if not isinstance(pending, _PendingPackSyncs):
        return
    # SQLAlchemy invokes before_commit ahead of its final automatic flush. That
    # ordering is intentional: payload bytes already exist, so they must become
    # durable before metadata can commit. A later constraint/flush failure may
    # leave a physical orphan, which rollback cleanup is designed to tolerate.
    directories: dict[tuple[int, int], _OpenedDirectory] = {}
    try:
        for packfile in sorted(
            tuple(pending.packfiles.values()),
            key=lambda item: os.fspath(item.path),
        ):
            storage_root = _open_directory(packfile.root_path, create=False)
            pack_root: _OpenedDirectory | None = None
            try:
                if storage_root.identity != packfile.root_identity:
                    raise RuntimeError(
                        f"artifact storage root identity changed before commit: {storage_root.path}"
                    )
                pack_root, _created = _open_child_directory(
                    storage_root,
                    "packfiles",
                    create=False,
                )
                if pack_root.identity != packfile.pack_root_identity:
                    raise RuntimeError(
                        f"artifact packfile directory identity changed before commit: {pack_root.path}"
                    )
                try:
                    linked = os.stat(
                        packfile.name,
                        dir_fd=pack_root.descriptor,
                        follow_symlinks=False,
                    )
                except OSError as exc:
                    raise RuntimeError(
                        f"pending artifact packfile is no longer linked: {packfile.path}"
                    ) from exc
                if (
                    not stat.S_ISREG(linked.st_mode)
                    or _file_identity(linked) != packfile.identity
                ):
                    raise RuntimeError(
                        f"pending artifact packfile identity changed before commit: {packfile.path}"
                    )
                _fsync_packfile(packfile)
                if packfile.sync_pack_root and pack_root.identity not in directories:
                    directories[pack_root.identity] = _OpenedDirectory(
                        path=pack_root.path,
                        descriptor=os.dup(pack_root.descriptor),
                        identity=pack_root.identity,
                    )
                if (
                    packfile.sync_storage_root
                    and storage_root.identity not in directories
                ):
                    directories[storage_root.identity] = _OpenedDirectory(
                        path=storage_root.path,
                        descriptor=os.dup(storage_root.descriptor),
                        identity=storage_root.identity,
                    )
            finally:
                _close_directory(pack_root)
                _close_directory(storage_root)
        for directory in sorted(
            directories.values(),
            key=lambda item: (len(item.path.parts), os.fspath(item.path)),
            reverse=True,
        ):
            _fsync_directory(directory)
    finally:
        for directory in directories.values():
            _close_directory(directory)


@event.listens_for(Session, "after_transaction_end")
def _discard_pending_packfiles_after_root_transaction(session: Session, transaction) -> None:
    if getattr(transaction, "parent", None) is None:
        pending = session.info.pop(_PENDING_PACK_SYNCS_INFO_KEY, None)
        if isinstance(pending, _PendingPackSyncs):
            _close_pending_packfiles(pending)


class LocalArtifactStorage:
    def __init__(self, root: str, *, packfile_max_bytes: int = DEFAULT_ARTIFACT_PACKFILE_MAX_BYTES) -> None:
        self.root = _absolute_path(root)
        opened_root = _open_directory(self.root, create=True)
        self._root_identity = opened_root.identity
        self._pack_root_identity: tuple[int, int] | None = None
        pack_root: _OpenedDirectory | None = None
        try:
            try:
                pack_root, _created = _open_child_directory(
                    opened_root,
                    "packfiles",
                    create=False,
                )
            except FileNotFoundError:
                pass
            if pack_root is not None:
                self._pack_root_identity = pack_root.identity
        finally:
            _close_directory(pack_root)
            _close_directory(opened_root)
        self.packfile_max_bytes = int(packfile_max_bytes)

    def put_bytes(
        self,
        data: bytes,
        *,
        db: Session,
        content_hash: str | None = None,
        content_type: str | None = None,
    ) -> StoredArtifact:
        _ = content_type
        if not isinstance(data, bytes):
            raise TypeError("data must be bytes")
        self._lock_sqlite_packfile_allocator(db)
        file_row, file_row_created = self._claim_writable_file(
            db,
            size_bytes=len(data),
        )
        offset = int(file_row.written_bytes or 0)
        try:
            opened = self._open_packfile(
                int(file_row.id),
                writable=True,
                create_if_missing=offset == 0,
            )
        except FileNotFoundError as exc:
            raise FileNotFoundError(
                "artifact packfile is missing for a non-empty metadata row"
            ) from exc
        descriptor_owned = True
        try:
            physical_size = os.fstat(opened.descriptor).st_size
            if physical_size < offset:
                raise RuntimeError(
                    "artifact packfile is shorter than its committed written_bytes"
                )
            _pwrite_all(opened.descriptor, data, offset=offset)
            required_end = offset + len(data)
            if os.fstat(opened.descriptor).st_size < required_end:
                raise OSError(
                    "artifact packfile write was incomplete: "
                    f"expected_end={required_end}"
                )
            _stage_packfile_sync(
                db,
                opened,
                required_end=required_end,
                sync_pack_root=(opened.created or file_row_created or offset == 0),
                sync_storage_root=(
                    opened.pack_root_created or file_row_created or offset == 0
                ),
            )
            descriptor_owned = False
        finally:
            if descriptor_owned:
                os.close(opened.descriptor)
        # The database transaction owns durability. Tracking lives on the
        # Session rather than this backend instance because callers construct
        # short-lived LocalArtifactStorage objects for individual puts.
        # A path left by a rolled-back allocation is not evidence that its
        # directory entry was ever durable.  When this transaction allocated
        # the ArtifactFile row, treat an existing path as an adopted orphan and
        # sync its parent just like a newly created pack.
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

    def write_allocated_bytes(
        self,
        data: bytes,
        *,
        file_id: int,
        offset: int,
    ) -> None:
        """Durably fill a range allocated by an external DB transaction.

        The caller must hold the corresponding ``artifact_files`` row lock and
        advance ``written_bytes`` in that same transaction.  Bytes become
        durable before this method returns; rolling the transaction back may
        therefore leave only an unreferenced tail, which a later locked
        allocation may overwrite.
        """

        if not isinstance(data, bytes):
            raise TypeError("data must be bytes")
        if isinstance(file_id, bool) or not isinstance(file_id, int) or file_id <= 0:
            raise ValueError("file_id must be a positive integer")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer")

        try:
            opened = self._open_packfile(
                file_id,
                writable=True,
                create_if_missing=offset == 0,
            )
        except FileNotFoundError as exc:
            raise FileNotFoundError(
                "artifact packfile is missing for a non-empty metadata row"
            ) from exc

        storage_root: _OpenedDirectory | None = None
        pack_root: _OpenedDirectory | None = None
        try:
            physical_size = os.fstat(opened.descriptor).st_size
            if physical_size < offset:
                raise RuntimeError(
                    "artifact packfile is shorter than its committed written_bytes"
                )
            _pwrite_all(opened.descriptor, data, offset=offset)
            required_end = offset + len(data)
            if os.fstat(opened.descriptor).st_size < required_end:
                raise OSError(
                    "artifact packfile write was incomplete: "
                    f"expected_end={required_end}"
                )
            os.fsync(opened.descriptor)

            storage_root = _open_directory(opened.root_path, create=False)
            if storage_root.identity != opened.root_identity:
                raise RuntimeError(
                    f"artifact storage root identity changed: {storage_root.path}"
                )
            pack_root, _created = _open_child_directory(
                storage_root,
                "packfiles",
                create=False,
            )
            if pack_root.identity != opened.pack_root_identity:
                raise RuntimeError(
                    f"artifact packfile directory identity changed: {pack_root.path}"
                )
            linked = os.stat(
                opened.name,
                dir_fd=pack_root.descriptor,
                follow_symlinks=False,
            )
            if (
                not stat.S_ISREG(linked.st_mode)
                or _file_identity(linked) != opened.identity
            ):
                raise RuntimeError(
                    f"artifact packfile identity changed: {opened.path}"
                )

            if opened.created or opened.pack_root_created or offset == 0:
                _fsync_directory(pack_root)
                _fsync_directory(storage_root)
        finally:
            _close_directory(pack_root)
            _close_directory(storage_root)
            os.close(opened.descriptor)

    def get_bytes(self, key: str) -> bytes:
        location = parse_packfile_storage_key(key)
        opened = self._open_packfile(location.file_id, writable=False)
        try:
            data = os.pread(
                opened.descriptor,
                location.size_bytes,
                location.offset,
            )
        finally:
            os.close(opened.descriptor)
        if len(data) != location.size_bytes:
            raise FileNotFoundError(key)
        return data

    def get_bytes_prefix(self, key: str, max_bytes: int) -> bytes:
        """Read at most ``max_bytes`` from one logical artifact range."""

        if (
            isinstance(max_bytes, bool)
            or not isinstance(max_bytes, int)
            or max_bytes < 0
        ):
            raise ValueError("max_bytes must be a non-negative integer")
        location = parse_packfile_storage_key(key)
        requested = min(location.size_bytes, max_bytes)
        opened = self._open_packfile(location.file_id, writable=False)
        try:
            data = os.pread(opened.descriptor, requested, location.offset)
        finally:
            os.close(opened.descriptor)
        if len(data) != requested:
            raise FileNotFoundError(key)
        return data

    def matches_bytes(self, key: str, expected: bytes) -> bool:
        """Compare one pack range exactly without copying the whole payload."""

        if not isinstance(expected, bytes):
            raise TypeError("expected artifact data must be bytes")
        location = parse_packfile_storage_key(key)
        if len(expected) != location.size_bytes:
            return False
        opened = self._open_packfile(location.file_id, writable=False)
        expected_view = memoryview(expected)
        compared = 0
        try:
            while compared < location.size_bytes:
                requested = min(
                    _ARTIFACT_COMPARE_CHUNK_BYTES,
                    location.size_bytes - compared,
                )
                chunk = os.pread(
                    opened.descriptor,
                    requested,
                    location.offset + compared,
                )
                if len(chunk) != requested:
                    return False
                if memoryview(chunk) != expected_view[compared : compared + requested]:
                    return False
                compared += requested
            return True
        finally:
            os.close(opened.descriptor)

    def matches_content_identity(
        self,
        key: str,
        *,
        size_bytes: int,
        content_hash: str,
    ) -> bool:
        """Stream one complete range and verify its persisted size/hash identity."""

        if (
            isinstance(size_bytes, bool)
            or not isinstance(size_bytes, int)
            or size_bytes < 0
        ):
            raise ValueError("size_bytes must be a non-negative integer")
        normalized_hash = str(content_hash).strip().casefold()
        if len(normalized_hash) != 32 or any(
            character not in "0123456789abcdef" for character in normalized_hash
        ):
            raise ValueError("content_hash must be an XXH3-128 digest")
        location = parse_packfile_storage_key(key)
        if location.size_bytes != size_bytes:
            return False
        opened = self._open_packfile(location.file_id, writable=False)
        digest = xxhash.xxh3_128()
        compared = 0
        try:
            while compared < size_bytes:
                requested = min(
                    _ARTIFACT_COMPARE_CHUNK_BYTES,
                    size_bytes - compared,
                )
                chunk = os.pread(
                    opened.descriptor,
                    requested,
                    location.offset + compared,
                )
                if len(chunk) != requested:
                    return False
                digest.update(chunk)
                compared += requested
            return digest.hexdigest() == normalized_hash
        finally:
            os.close(opened.descriptor)

    def list_keys(self, prefix: str | None = None) -> list[str]:
        _ = prefix
        return [entry.path for entry in self.list_packfile_entries()]

    def list_packfile_entries(self) -> list[LocalPackfileEntry]:
        root = self._open_storage_root()
        pack_root: _OpenedDirectory | None = None
        try:
            try:
                pack_root, _created = self._open_pack_root(root, create=False)
            except FileNotFoundError:
                return []
            entries: list[LocalPackfileEntry] = []
            with os.scandir(pack_root.descriptor) as iterator:
                for entry in sorted(iterator, key=lambda item: item.name):
                    if not entry.name.endswith(".pack"):
                        continue
                    path = str(pack_root.path / entry.name)
                    try:
                        metadata = entry.stat(follow_symlinks=False)
                    except OSError as exc:
                        entries.append(
                            LocalPackfileEntry(
                                path=path,
                                mode=None,
                                size_bytes=None,
                                stat_error=f"{type(exc).__name__}: {exc}",
                            )
                        )
                        continue
                    entries.append(
                        LocalPackfileEntry(
                            path=path,
                            mode=int(metadata.st_mode),
                            size_bytes=int(metadata.st_size),
                        )
                    )
            return entries
        finally:
            _close_directory(pack_root)
            _close_directory(root)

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
        parse_packfile_storage_key(key)
        raise NotImplementedError(
            "deleting one artifact-pack byte range cannot delete its whole packfile"
        )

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

    def _open_storage_root(self) -> _OpenedDirectory:
        root = _open_directory(self.root, create=False)
        if root.identity != self._root_identity:
            _close_directory(root)
            raise RuntimeError(
                f"artifact storage root identity changed: {self.root}"
            )
        return root

    def _open_pack_root(
        self,
        root: _OpenedDirectory,
        *,
        create: bool,
    ) -> tuple[_OpenedDirectory, bool]:
        pack_root, created = _open_child_directory(
            root,
            "packfiles",
            create=create,
        )
        expected = self._pack_root_identity
        if expected is None:
            self._pack_root_identity = pack_root.identity
        elif pack_root.identity != expected:
            _close_directory(pack_root)
            raise RuntimeError(
                f"artifact packfile directory identity changed: {pack_root.path}"
            )
        return pack_root, created

    def _open_packfile(
        self,
        file_id: int,
        *,
        writable: bool,
        create_if_missing: bool = False,
    ) -> _OpenedPackfile:
        path = self._packfile_path(file_id)
        root = self._open_storage_root()
        pack_root: _OpenedDirectory | None = None
        descriptor: int | None = None
        try:
            pack_root, pack_root_created = self._open_pack_root(
                root,
                create=writable,
            )
            flags = _PACKFILE_WRITE_FLAGS if writable else _PACKFILE_READ_FLAGS
            created = False
            try:
                descriptor = os.open(path.name, flags, dir_fd=pack_root.descriptor)
            except FileNotFoundError:
                if not create_if_missing:
                    raise
                try:
                    descriptor = os.open(
                        path.name,
                        flags | os.O_CREAT | os.O_EXCL,
                        0o666,
                        dir_fd=pack_root.descriptor,
                    )
                    created = True
                except FileExistsError:
                    descriptor = os.open(
                        path.name,
                        flags,
                        dir_fd=pack_root.descriptor,
                    )
            except OSError as exc:
                raise RuntimeError(
                    f"artifact packfile is a symlink or non-regular file: {path}"
                ) from exc
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode):
                raise RuntimeError(
                    f"artifact packfile is not a regular file: {path}"
                )
            opened = _OpenedPackfile(
                path=path,
                name=path.name,
                descriptor=descriptor,
                identity=_file_identity(metadata),
                root_path=root.path,
                root_identity=root.identity,
                pack_root_path=pack_root.path,
                pack_root_identity=pack_root.identity,
                created=created,
                pack_root_created=pack_root_created,
            )
            descriptor = None
            return opened
        except BaseException:
            if descriptor is not None:
                os.close(descriptor)
            raise
        finally:
            _close_directory(pack_root)
            _close_directory(root)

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

    def _claim_writable_file(
        self,
        db: Session,
        *,
        size_bytes: int,
    ) -> tuple[ArtifactFile, bool]:
        remaining_limit = self.packfile_max_bytes - size_bytes
        row = (
            db.execute(
                select(ArtifactFile)
                .where(ArtifactFile.written_bytes <= remaining_limit)
                .order_by(ArtifactFile.id.asc())
                .with_for_update(skip_locked=True)
                .limit(1)
            ).scalar_one_or_none()
            if remaining_limit >= 0
            else None
        )
        if row is not None:
            return row, False
        row = ArtifactFile(written_bytes=0)
        db.add(row)
        db.flush()
        return row, True

    def _packfile_root(self) -> Path:
        return self.root / "packfiles"

    def _packfile_path(self, file_id: int) -> Path:
        if file_id <= 0:
            raise ValueError("file_id must be positive")
        return self._packfile_root() / f"{file_id:020d}.pack"


def _pwrite_all(descriptor: int, data: bytes, *, offset: int) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        count = os.pwrite(descriptor, view[written:], offset + written)
        if count <= 0:
            raise OSError(
                "artifact packfile write was incomplete: "
                f"expected={len(view)}, written={written}"
            )
        written += count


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
