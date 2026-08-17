from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
import fcntl
import json
import math
import os
from pathlib import Path
import re
import secrets
import selectors
import signal
import stat
import subprocess
import time
from threading import Lock, local
from typing import TypeAlias

from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_durability import (
    sync_directory_durably,
    sync_directory_tree_durably,
)
from webarchiver.site_ai.package_layout import (
    PackageLayout,
    PackageLayoutError,
    nondefault_package_id,
    normalize_job_id,
    normalize_object_id,
)
from webarchiver.site_ai.package_tree import (
    PackageTree,
    PackageTreeCaptureLimits,
    PackageTreeEntry,
    PackageTreeLimitExceeded,
    SITE_AI_CANDIDATE_TREE_LIMITS,
    normalize_tree_path,
)


class PackageRepositoryError(RuntimeError):
    """The durable package object store could not prove an operation."""


class PackageRefConflict(PackageRepositoryError):
    """A Git ref no longer contains the expected object."""


class PackageRepositoryTimeout(PackageRepositoryError):
    """A bounded Git command did not finish before its repository deadline."""


class AcceptedRefState(str, Enum):
    """Relationship between an existing package's activation base and ref."""

    UNCHANGED = "unchanged"
    ADVANCED = "advanced"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class PreparedPackageCommit:
    package_id: int
    job_id: str
    digest: str
    tree_oid: str
    commit_oid: str
    expected_accepted: str | None
    runtime_predecessor_oid: str | None
    base_oid: str | None
    accepted_ref: str
    candidate_ref: str
    base_ref: str
    created_commit: bool
    is_new_package: bool


@dataclass(frozen=True, slots=True)
class PublishingRefs:
    package_id: int
    job_id: str
    base_oid: str | None
    candidate_oid: str | None


class GitMaintenanceStatus(str, Enum):
    BUSY = "busy"
    NOT_DUE = "not_due"
    COMPLETED = "completed"


@dataclass(frozen=True, slots=True)
class GitMaintenanceReport:
    status: GitMaintenanceStatus
    last_success_at: datetime | None
    prune_before: datetime | None = None


@dataclass(frozen=True, slots=True)
class RepositoryOperationLock:
    acquired: bool
    descriptor: int | None


_TreeNode: TypeAlias = dict[str, "_TreeNode | PackageTreeEntry"]
_REPOSITORY_READY_PROFILE = "webarchiver-site-ai-repository-ready/v1"
_MAINTENANCE_PROFILE = "webarchiver-site-ai-git-maintenance/v1"
_MAINTENANCE_MARKER = "repository.maintenance"
_DEFAULT_MAINTENANCE_INTERVAL = timedelta(hours=24)
_DEFAULT_UNREACHABLE_GRACE = timedelta(days=14)
_TEMPORARY_PATTERNS = (
    re.compile(r"\.repository\.ready\.[0-9a-f]{16}\.tmp\Z"),
    re.compile(r"\.repository\.maintenance\.[0-9a-f]{16}\.tmp\Z"),
)
_TEMPORARY_PREFIXES = (".repository.ready.", ".repository.maintenance.")
_REPOSITORY_LOCKS = local()
_GIT_READ_CHUNK_BYTES = 64 * 1024
_GIT_STDERR_LIMIT_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class _GitTreeEntryMetadata:
    path: str
    mode: int
    oid: str
    size: int


@dataclass(slots=True)
class _GitTreeBudget:
    limits: PackageTreeCaptureLimits
    entries: int = 0
    files: int = 0
    total_bytes: int = 0
    total_path_bytes: int = 0
    directories: set[str] = field(default_factory=set)
    file_paths: set[str] = field(default_factory=set)

    def charge_file(self, path: str, size: int) -> None:
        normalized = normalize_tree_path(path)
        parts = normalized.split("/")
        for depth in range(1, len(parts)):
            directory = "/".join(parts[:depth])
            if directory in self.file_paths:
                raise PackageRepositoryError("Git package tree is malformed")
            if directory not in self.directories:
                self._charge_entry(directory, depth=depth)
                self.directories.add(directory)
        if normalized in self.directories or normalized in self.file_paths:
            raise PackageRepositoryError("Git package tree is malformed")
        self._charge_entry(normalized, depth=len(parts))
        if (
            self.files >= self.limits.max_files
            or size > self.limits.max_file_bytes
            or size > self.limits.max_total_bytes - self.total_bytes
        ):
            raise PackageTreeLimitExceeded()
        self.files += 1
        self.total_bytes += size
        self.file_paths.add(normalized)

    def _charge_entry(self, path: str, *, depth: int) -> None:
        path_bytes = len(path.encode("utf-8"))
        if (
            depth > self.limits.max_depth
            or self.entries >= self.limits.max_entries
            or path_bytes > self.limits.max_total_path_bytes - self.total_path_bytes
        ):
            raise PackageTreeLimitExceeded()
        self.entries += 1
        self.total_path_bytes += path_bytes


def _git_tree_listing_limit(
    limits: PackageTreeCaptureLimits,
    *,
    object_id_length: int,
) -> int:
    # ``git ls-tree --long -z`` emits one record per file.  A valid record is
    # the raw path plus a fixed mode/type/OID framing and a decimal size field
    # padded to at least seven bytes.  Directory path charges make the file
    # path subtotal no larger than max_total_path_bytes.
    maximum_records = min(
        limits.max_files,
        limits.max_entries,
        limits.max_total_path_bytes,
    )
    if limits.max_depth == 0 or maximum_records == 0:
        return 0
    size_width = max(7, len(str(limits.max_file_bytes)))
    record_overhead = object_id_length + size_width + 15
    return limits.max_total_path_bytes + maximum_records * record_overhead


def _git_tree_metadata(
    payload: bytes,
    *,
    limits: PackageTreeCaptureLimits,
    object_id_length: int,
) -> tuple[_GitTreeEntryMetadata, ...]:
    if payload and not payload.endswith(b"\0"):
        raise PackageRepositoryError("Git package tree is malformed")
    budget = _GitTreeBudget(limits)
    entries: list[_GitTreeEntryMetadata] = []
    records = payload[:-1].split(b"\0") if payload else ()
    maximum_size_digits = max(1, len(str(limits.max_file_bytes)))
    for record in records:
        if not record:
            raise PackageRepositoryError("Git package tree is malformed")
        try:
            raw_metadata, raw_path = record.split(b"\t", 1)
            fields = raw_metadata.split()
            if len(fields) != 4:
                raise ValueError("unexpected ls-tree field count")
            raw_mode, raw_kind, raw_oid, raw_size = fields
            if raw_mode == b"100644":
                mode = 0o100644
            elif raw_mode == b"100755":
                mode = 0o100755
            else:
                raise ValueError("unsupported Git mode")
            if raw_kind != b"blob":
                raise ValueError("unsupported Git object kind")
            if len(raw_oid) != object_id_length:
                raise ValueError("wrong Git object id width")
            oid = raw_oid.decode("ascii")
            normalize_object_id(oid)
            if len(raw_size) > maximum_size_digits:
                raise PackageTreeLimitExceeded()
            if not raw_size.isdigit():
                raise ValueError("invalid Git object size")
            size_text = raw_size.decode("ascii")
            size = int(size_text, 10)
            if size < 0 or size_text != str(size):
                raise ValueError("non-canonical Git object size")
            path = raw_path.decode("utf-8")
        except (PackageLayoutError, UnicodeDecodeError, ValueError) as exc:
            raise PackageRepositoryError("Git package tree is malformed") from exc
        budget.charge_file(path, size)
        entries.append(
            _GitTreeEntryMetadata(
                path=path,
                mode=mode,
                oid=oid,
                size=size,
            )
        )
    return tuple(entries)


def _repository_lock_stack() -> list[tuple[Path, int]]:
    stack = getattr(_REPOSITORY_LOCKS, "stack", None)
    if stack is None:
        stack = []
        _REPOSITORY_LOCKS.stack = stack
    return stack


def _current_repository_lock(layout: PackageLayout) -> int | None:
    for state_root, descriptor in reversed(_repository_lock_stack()):
        if state_root == layout.state_root:
            return descriptor
    return None


@contextmanager
def repository_operation_lock(
    layout: PackageLayout,
    *,
    exclusive: bool = True,
    blocking: bool = True,
) -> Iterator[RepositoryOperationLock]:
    """Hold the process-shared lock for repository reads or mutations."""

    if not isinstance(exclusive, bool):
        raise TypeError("exclusive must be a boolean")
    if not isinstance(blocking, bool):
        raise TypeError("blocking must be a boolean")
    layout.ensure_directories()
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory:
        raise PackageRepositoryError(
            "secure package repository locking is unavailable"
        )
    root_flags = os.O_RDONLY | nofollow | directory | getattr(os, "O_CLOEXEC", 0)
    lock_flags = os.O_RDWR | os.O_CREAT | nofollow | getattr(os, "O_CLOEXEC", 0)
    try:
        root_fd = os.open(layout.state_root, root_flags)
    except OSError as exc:
        raise PackageRepositoryError(
            f"package repository lock root cannot be opened: {layout.state_root}"
        ) from exc
    lock_fd: int | None = None
    try:
        root_identity = _lock_directory_identity(root_fd, layout.state_root)
        try:
            lock_fd = os.open(
                layout.repository_lock.name,
                lock_flags,
                0o600,
                dir_fd=root_fd,
            )
        except OSError as exc:
            raise PackageRepositoryError(
                f"package repository lock cannot be opened: {layout.repository_lock}"
            ) from exc
        opened_identity = _lock_file_identity(
            os.fstat(lock_fd),
            layout.repository_lock,
        )
        operation = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        if not blocking:
            operation |= fcntl.LOCK_NB
        try:
            fcntl.flock(lock_fd, operation)
        except BlockingIOError:
            yield RepositoryOperationLock(acquired=False, descriptor=None)
            return
        except OSError as exc:
            raise PackageRepositoryError("package repository lock failed") from exc
        _verify_repository_lock_handle(
            root_fd=root_fd,
            lock_fd=lock_fd,
            root_identity=root_identity,
            lock_identity=opened_identity,
            root=layout.state_root,
            path=layout.repository_lock,
        )
        stack = _repository_lock_stack()
        entry = (layout.state_root, lock_fd)
        stack.append(entry)
        try:
            yield RepositoryOperationLock(acquired=True, descriptor=lock_fd)
            _verify_repository_lock_handle(
                root_fd=root_fd,
                lock_fd=lock_fd,
                root_identity=root_identity,
                lock_identity=opened_identity,
                root=layout.state_root,
                path=layout.repository_lock,
            )
        finally:
            if not stack or stack.pop() != entry:
                raise PackageRepositoryError(
                    "package repository lock nesting is inconsistent"
                )
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
        os.close(root_fd)


def _lock_directory_identity(descriptor: int, path: Path) -> tuple[int, int]:
    try:
        metadata = os.fstat(descriptor)
    except OSError as exc:
        raise PackageRepositoryError(
            f"package repository lock root is unavailable: {path}"
        ) from exc
    if not stat.S_ISDIR(metadata.st_mode):
        raise PackageRepositoryError(
            f"package repository lock root is not a directory: {path}"
        )
    return metadata.st_dev, metadata.st_ino


def _lock_file_identity(metadata: os.stat_result, path: Path) -> tuple[int, int]:
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise PackageRepositoryError(
            f"package repository lock is not a plain file: {path}"
        )
    return metadata.st_dev, metadata.st_ino


def _verify_repository_lock_handle(
    *,
    root_fd: int,
    lock_fd: int,
    root_identity: tuple[int, int],
    lock_identity: tuple[int, int],
    root: Path,
    path: Path,
) -> None:
    try:
        opened_lock_metadata = os.fstat(lock_fd)
        visible_lock = os.stat(
            path.name,
            dir_fd=root_fd,
            follow_symlinks=False,
        )
        opened_root_metadata = os.fstat(root_fd)
        visible_root = root.lstat()
    except OSError as exc:
        raise PackageRepositoryError(
            "package repository lock path is unavailable"
        ) from exc
    if (
        not stat.S_ISREG(opened_lock_metadata.st_mode)
        or opened_lock_metadata.st_nlink != 1
        or (opened_lock_metadata.st_dev, opened_lock_metadata.st_ino)
        != lock_identity
    ):
        raise PackageRepositoryError("package repository lock changed")
    if (
        not stat.S_ISREG(visible_lock.st_mode)
        or visible_lock.st_nlink != 1
        or (visible_lock.st_dev, visible_lock.st_ino) != lock_identity
    ):
        raise PackageRepositoryError("package repository lock path changed")
    if (
        not stat.S_ISDIR(opened_root_metadata.st_mode)
        or (opened_root_metadata.st_dev, opened_root_metadata.st_ino)
        != root_identity
    ):
        raise PackageRepositoryError("package repository lock root changed")
    if (
        stat.S_ISLNK(visible_root.st_mode)
        or not stat.S_ISDIR(visible_root.st_mode)
        or (visible_root.st_dev, visible_root.st_ino) != root_identity
    ):
        raise PackageRepositoryError("package repository lock root path changed")


def _plain_directory_identity(path: Path) -> tuple[int, int]:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise PackageRepositoryError(
            f"package repository is unavailable: {path}"
        ) from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise PackageRepositoryError(
            f"package repository is not a plain directory: {path}"
        )
    return metadata.st_dev, metadata.st_ino


def _repository_ready_bytes(identity: tuple[int, int]) -> bytes:
    payload = {
        "profile": _REPOSITORY_READY_PROFILE,
        "repository_device": identity[0],
        "repository_inode": identity[1],
    }
    return (
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        + "\n"
    ).encode("ascii")


def _maintenance_time(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise TypeError("maintenance time must be timezone-aware")
    try:
        return value.astimezone(UTC)
    except (OverflowError, ValueError) as exc:
        raise ValueError("maintenance time is invalid") from exc


def _maintenance_duration(
    value: timedelta,
    *,
    label: str,
    allow_zero: bool,
) -> timedelta:
    if not isinstance(value, timedelta):
        raise TypeError(f"{label} must be a timedelta")
    if value < timedelta(0) or (not allow_zero and value == timedelta(0)):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{label} must be {qualifier}")
    return value


def _datetime_microseconds(value: datetime) -> int:
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    delta = value.astimezone(UTC) - epoch
    return (
        (delta.days * 86_400 + delta.seconds) * 1_000_000
        + delta.microseconds
    )


def _datetime_from_microseconds(value: int) -> datetime:
    try:
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=value)
    except OverflowError as exc:
        raise PackageRepositoryError(
            "Git maintenance marker timestamp is out of range"
        ) from exc


def _maintenance_marker_bytes(
    repository_identity: tuple[int, int],
    completed_at: datetime,
) -> bytes:
    payload = {
        "last_success_unix_microseconds": _datetime_microseconds(completed_at),
        "profile": _MAINTENANCE_PROFILE,
        "repository_device": repository_identity[0],
        "repository_inode": repository_identity[1],
    }
    return (
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        + "\n"
    ).encode("ascii")


def _write_all(descriptor: int, payload: bytes) -> None:
    view = memoryview(payload)
    written = 0
    while written < len(view):
        count = os.write(descriptor, view[written:])
        if count <= 0:
            raise OSError("short durable file write")
        written += count


class PackageRepository:
    """One shared bare Git repository with an independent ref per package."""

    def __init__(
        self,
        layout: PackageLayout,
        *,
        git_timeout_seconds: float = 30.0,
    ) -> None:
        if (
            isinstance(git_timeout_seconds, bool)
            or not isinstance(git_timeout_seconds, (int, float))
            or not math.isfinite(float(git_timeout_seconds))
            or git_timeout_seconds <= 0
        ):
            raise ValueError("git_timeout_seconds must be positive and finite")
        self.layout = layout
        self.path = layout.repository
        # This is an infrastructure deadline for the Git executable.  It is
        # deliberately independent from authored package LIMITS.
        self.git_timeout_seconds = float(git_timeout_seconds)
        self._object_id_length: int | None = None
        self._ensure_lock = Lock()
        self._repository_entry_synced = False
        self._managed_ref_locks_clean = False

    def ensure(self) -> None:
        with self._ensure_lock:
            self.layout.ensure_directories()
            with repository_operation_lock(self.layout):
                self._ensure_locked()

    def _ensure_locked(self) -> None:
        self._cleanup_repository_temporaries_locked()
        if self.path.is_symlink():
            raise PackageRepositoryError(
                f"package repository must not be a symlink: {self.path}"
            )
        if not self.path.exists():
            self._run(
                "git",
                "init",
                "--bare",
                "--quiet",
                str(self.path),
            )
        if not self.path.is_dir():
            raise PackageRepositoryError(
                f"package repository is not a directory: {self.path}"
            )
        bare = self._git("rev-parse", "--is-bare-repository").stdout.strip()
        if bare != b"true":
            raise PackageRepositoryError("package repository must be bare")
        if not self._managed_ref_locks_clean:
            self._cleanup_stale_managed_ref_locks_locked()
            self._managed_ref_locks_clean = True
        repository_identity = _plain_directory_identity(self.path)
        ready = self._ready_marker_matches(repository_identity)
        for key, value in (
            ("core.fileMode", "true"),
            ("core.fsync", "committed"),
            ("core.fsyncMethod", "fsync"),
            ("core.logAllRefUpdates", "false"),
            ("gc.auto", "0"),
            ("gc.autoDetach", "false"),
            ("gc.pruneExpire", "never"),
        ):
            if self._config_matches(key, value):
                continue
            if ready:
                self._invalidate_ready_marker()
                ready = False
            self._git("config", "--local", "--replace-all", key, value)
        self._object_id_length = self._detect_object_id_length()
        if not ready:
            try:
                sync_directory_tree_durably(self.path)
            except SitePackageError as exc:
                raise PackageRepositoryError(
                    "package repository initialization could not be synchronized"
                ) from exc
            self._write_ready_marker(repository_identity)
            ready = True
        if not self._repository_entry_synced:
            self.layout.sync_state_root()
            self._repository_entry_synced = True

    def _cleanup_repository_temporaries_locked(self) -> None:
        removed = False
        try:
            entries = tuple(os.scandir(self.layout.state_root))
        except OSError as exc:
            raise PackageRepositoryError(
                "package repository state root cannot be scanned"
            ) from exc
        for entry in entries:
            if not entry.name.startswith(_TEMPORARY_PREFIXES):
                continue
            if not any(
                pattern.fullmatch(entry.name) for pattern in _TEMPORARY_PATTERNS
            ):
                raise PackageRepositoryError(
                    f"invalid package repository temporary: {entry.name}"
                )
            try:
                metadata = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise PackageRepositoryError(
                    f"package repository temporary cannot be inspected: {entry.name}"
                ) from exc
            if (
                entry.is_symlink()
                or not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
            ):
                raise PackageRepositoryError(
                    f"package repository temporary is not a plain file: {entry.name}"
                )
            try:
                os.unlink(entry.path)
            except OSError as exc:
                raise PackageRepositoryError(
                    f"package repository temporary cannot be removed: {entry.name}"
                ) from exc
            removed = True
        if removed:
            self._repository_entry_synced = False
            self.layout.sync_state_root()

    def _cleanup_stale_managed_ref_locks_locked(self) -> None:
        """Remove only proved crash leftovers while holding repository EX."""

        candidates: list[tuple[Path, str | None]] = []
        directories = {self.path}
        packed_lock = self.path / "packed-refs.lock"
        if packed_lock.exists() or packed_lock.is_symlink():
            candidates.append((packed_lock, None))

        managed_root = self.path / "refs" / "packages"
        if managed_root.exists() or managed_root.is_symlink():
            try:
                root_metadata = managed_root.lstat()
            except OSError as exc:
                raise PackageRepositoryError(
                    "managed Git ref directory cannot be inspected"
                ) from exc
            if stat.S_ISLNK(root_metadata.st_mode) or not stat.S_ISDIR(
                root_metadata.st_mode
            ):
                raise PackageRepositoryError(
                    "managed Git ref directory is not a plain directory"
                )
            directories.add(managed_root)
            try:
                entries = tuple(managed_root.rglob("*"))
            except OSError as exc:
                raise PackageRepositoryError(
                    "managed Git ref directory cannot be scanned"
                ) from exc
            for entry in entries:
                try:
                    metadata = entry.lstat()
                except OSError as exc:
                    raise PackageRepositoryError(
                        "managed Git ref entry cannot be inspected"
                    ) from exc
                if stat.S_ISLNK(metadata.st_mode):
                    raise PackageRepositoryError(
                        "managed Git ref entry must not be a symlink"
                    )
                if stat.S_ISDIR(metadata.st_mode):
                    directories.add(entry)
                    continue
                if not stat.S_ISREG(metadata.st_mode):
                    raise PackageRepositoryError(
                        "managed Git ref entry is not a plain file"
                    )
                if not entry.name.endswith(".lock"):
                    continue
                relative = entry.relative_to(self.path).as_posix()
                ref = relative.removesuffix(".lock")
                try:
                    _require_managed_ref(ref)
                except PackageRepositoryError as exc:
                    raise PackageRepositoryError(
                        f"invalid managed Git ref lock: {relative}"
                    ) from exc
                candidates.append((entry, ref))

        for path, _ref in candidates:
            try:
                metadata = path.lstat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise PackageRepositoryError(
                    f"stale Git ref lock cannot be inspected: {path.name}"
                ) from exc
            if (
                stat.S_ISLNK(metadata.st_mode)
                or not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
            ):
                raise PackageRepositoryError(
                    f"stale Git ref lock is not a private file: {path.name}"
                )
            try:
                path.unlink()
            except OSError as exc:
                raise PackageRepositoryError(
                    f"stale Git ref lock cannot be removed: {path.name}"
                ) from exc
        # Always repeat this barrier, even when a previous attempt already
        # unlinked the last lock and then lost its directory-fsync result.
        self._sync_repository_directories_locked(directories)

    def _config_matches(self, key: str, value: str) -> bool:
        current = self._git(
            "config",
            "--local",
            "--get-all",
            key,
            check=False,
        )
        if current.returncode not in {0, 1}:
            raise PackageRepositoryError(_error_text(current))
        try:
            values = current.stdout.decode("utf-8").splitlines()
        except UnicodeDecodeError as exc:
            raise PackageRepositoryError(
                f"package repository config is invalid: {key}"
            ) from exc
        return current.returncode == 0 and values == [value]

    def _sync_managed_ref_directories_locked(
        self,
        refs: tuple[str, ...],
    ) -> None:
        """Persist loose-ref ancestry and packed-ref renames after Git exits."""

        self._require_repository()
        directories = {self.path}
        for ref in refs:
            normalized = _require_managed_ref(ref)
            current = self.path
            for part in normalized.split("/")[:-1]:
                candidate = current / part
                try:
                    metadata = candidate.lstat()
                except FileNotFoundError:
                    # Git removes empty loose-ref directories.  The last
                    # existing parent already records that removal.
                    break
                except OSError as exc:
                    raise PackageRepositoryError(
                        f"Git ref directory cannot be inspected: {candidate}"
                    ) from exc
                if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(
                    metadata.st_mode
                ):
                    raise PackageRepositoryError(
                        f"Git ref parent is not a plain directory: {candidate}"
                    )
                directories.add(candidate)
                current = candidate
        self._sync_repository_directories_locked(directories)

    def _sync_repository_directories_locked(
        self,
        directories: set[Path],
    ) -> None:
        for directory in sorted(
            directories,
            key=lambda path: len(path.relative_to(self.path).parts),
            reverse=True,
        ):
            try:
                sync_directory_durably(directory)
            except SitePackageError as exc:
                raise PackageRepositoryError(
                    f"Git ref directory could not be synchronized: {directory}"
                ) from exc

    def _ready_marker_matches(self, identity: tuple[int, int]) -> bool:
        expected = _repository_ready_bytes(identity)
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(self.layout.repository_ready, flags)
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise PackageRepositoryError(
                "package repository ready marker cannot be opened"
            ) from exc
        try:
            metadata = os.fstat(descriptor)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
                or metadata.st_size != len(expected)
            ):
                return False
            payload = bytearray()
            while len(payload) <= len(expected):
                chunk = os.read(descriptor, len(expected) + 1 - len(payload))
                if not chunk:
                    break
                payload.extend(chunk)
            return bytes(payload) == expected
        except OSError as exc:
            raise PackageRepositoryError(
                "package repository ready marker cannot be read"
            ) from exc
        finally:
            os.close(descriptor)

    def _invalidate_ready_marker(self) -> None:
        try:
            self.layout.repository_ready.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise PackageRepositoryError(
                "package repository ready marker cannot be invalidated"
            ) from exc
        self._repository_entry_synced = False
        self.layout.sync_state_root()

    def _write_ready_marker(self, identity: tuple[int, int]) -> None:
        payload = _repository_ready_bytes(identity)
        temporary = self.layout.state_root / (
            f".{self.layout.repository_ready.name}.{secrets.token_hex(8)}.tmp"
        )
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor: int | None = None
        try:
            descriptor = os.open(temporary, flags, 0o600)
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise PackageRepositoryError(
                    "package repository ready temporary is not a plain file"
                )
            view = memoryview(payload)
            written = 0
            while written < len(view):
                count = os.write(descriptor, view[written:])
                if count <= 0:
                    raise OSError("short repository ready marker write")
                written += count
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = None
            os.replace(temporary, self.layout.repository_ready)
            self._repository_entry_synced = False
            self.layout.sync_state_root()
            self._repository_entry_synced = True
        except PackageRepositoryError:
            raise
        except OSError as exc:
            raise PackageRepositoryError(
                "package repository ready marker cannot be published"
            ) from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        if not self._ready_marker_matches(identity):
            raise PackageRepositoryError(
                "package repository ready marker failed verification"
            )

    def accepted_ref(self, package_id: object) -> str:
        return self.layout.accepted_ref(package_id)

    def accepted_commit(self, package_id: object) -> str | None:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._accepted_commit_locked(package_id)

    def _accepted_commit_locked(self, package_id: object) -> str | None:
        return self._read_ref_locked(
            self.accepted_ref(package_id),
            require_commit=True,
        )

    def read_ref(self, ref: str, *, require_commit: bool = False) -> str | None:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._read_ref_locked(ref, require_commit=require_commit)

    def _read_ref_locked(
        self,
        ref: str,
        *,
        require_commit: bool = False,
    ) -> str | None:
        self._require_repository()
        _require_managed_ref(ref)
        result = self._git(
            "for-each-ref",
            "--format=%(refname)%00%(objectname)%00%(symref)%00%(objecttype)",
            "--count=2",
            ref,
        )
        records = result.stdout.splitlines()
        if not records:
            # for-each-ref omits a dangling symbolic ref, so absence still
            # needs this bounded check before it can be trusted as "missing".
            symbolic = self._git(
                "symbolic-ref",
                "--quiet",
                "--no-recurse",
                ref,
                check=False,
            )
            if symbolic.returncode == 0:
                raise PackageRepositoryError(
                    f"managed package ref must not be symbolic: {ref}"
                )
            if symbolic.returncode != 1:
                raise PackageRepositoryError(_error_text(symbolic))
            return None
        if len(records) != 1:
            raise PackageRepositoryError(f"Git ref lookup is ambiguous: {ref}")
        try:
            observed_ref, oid, symbolic_ref, object_type = (
                value.decode("ascii") for value in records[0].split(b"\0")
            )
        except (UnicodeDecodeError, ValueError) as exc:
            raise PackageRepositoryError(f"Git ref output is invalid: {ref}") from exc
        if observed_ref != ref:
            raise PackageRepositoryError(f"Git ref lookup escaped its target: {ref}")
        if symbolic_ref:
            raise PackageRepositoryError(
                f"managed package ref must not be symbolic: {ref}"
            )
        normalize_object_id(oid)
        if require_commit and object_type != "commit":
            raise PackageRepositoryError(
                f"package ref does not point to a commit: {ref}"
            )
        return oid

    def object_type(self, oid: object) -> str:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._object_type_locked(oid)

    def _object_type_locked(self, oid: object) -> str:
        normalized = normalize_object_id(oid)
        result = self._git("cat-file", "-t", normalized, check=False)
        if result.returncode != 0:
            raise PackageRepositoryError(
                f"Git object is missing or corrupt: {normalized}: {_error_text(result)}"
            )
        return _single_line(result.stdout, label=f"Git object {normalized}")

    def commit_tree_oid(self, commit_oid: object) -> str:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._commit_tree_oid_locked(commit_oid)

    def _commit_tree_oid_locked(self, commit_oid: object) -> str:
        commit = normalize_object_id(commit_oid)
        if self._object_type_locked(commit) != "commit":
            raise PackageRepositoryError(f"Git object is not a commit: {commit}")
        result = self._git("show", "-s", "--format=%T", commit)
        tree = _single_line(result.stdout, label=f"commit tree {commit}")
        normalize_object_id(tree)
        return tree

    def commit_parents(self, commit_oid: object) -> tuple[str, ...]:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._commit_parents_locked(commit_oid)

    def _commit_parents_locked(self, commit_oid: object) -> tuple[str, ...]:
        commit = normalize_object_id(commit_oid)
        result = self._git("rev-list", "--parents", "-n", "1", commit)
        values = _single_line(result.stdout, label=f"commit parents {commit}").split()
        if not values or values[0] != commit:
            raise PackageRepositoryError(f"could not read commit parents: {commit}")
        for parent in values[1:]:
            normalize_object_id(parent)
        return tuple(values[1:])

    def prepare_accepted(
        self,
        *,
        package_id: object,
        job_id: object,
        candidate: PackageTree,
        expected_digest: object,
        is_new_package: bool,
        message: str | None = None,
    ) -> PreparedPackageCommit:
        """Create an accepted commit and retain it on a job-scoped ref.

        Callers invoke this only after human acceptance. The public accepted
        ref is deliberately unchanged until :meth:`advance_accepted` wins its
        compare-and-swap.
        """

        if not isinstance(is_new_package, bool):
            raise TypeError("is_new_package must be a boolean")
        normalized_package_id = nondefault_package_id(package_id)
        normalized_job_id = normalize_job_id(job_id)
        candidate.require_digest(expected_digest)
        self.ensure()
        with repository_operation_lock(self.layout, exclusive=False):
            return self._prepare_accepted_locked(
                package_id=normalized_package_id,
                job_id=normalized_job_id,
                candidate=candidate,
                is_new_package=is_new_package,
                message=message,
            )

    def _prepare_accepted_locked(
        self,
        *,
        package_id: int,
        job_id: str,
        candidate: PackageTree,
        is_new_package: bool,
        message: str | None,
    ) -> PreparedPackageCommit:
        accepted_ref = self.layout.accepted_ref(package_id)
        candidate_ref = self.layout.publishing_ref(
            package_id, job_id, "candidate"
        )
        base_ref = self.layout.publishing_ref(
            package_id, job_id, "base"
        )
        accepted_now = self._read_ref_locked(accepted_ref, require_commit=True)
        base_oid = self._read_ref_locked(base_ref, require_commit=True)
        retained_candidate = self._read_ref_locked(
            candidate_ref,
            require_commit=True,
        )
        if is_new_package:
            if base_oid is not None:
                raise PackageRefConflict(
                    "new package publication unexpectedly has an activation base"
                )
            if retained_candidate is None and accepted_now is not None:
                raise PackageRefConflict(
                    "new package accepted ref has no candidate ownership journal"
                )
            if (
                accepted_now is not None
                and not self._has_rooted_linear_history_locked(accepted_now)
            ):
                raise PackageRefConflict(
                    "new package accepted history is not rooted and linear"
                )
        else:
            if base_oid is None or accepted_now is None:
                raise PackageRefConflict(
                    "existing package publication is missing its activation base"
                )
            if not self._has_rooted_linear_history_locked(base_oid):
                raise PackageRefConflict(
                    "existing package activation base is not rooted and linear"
                )
            self._require_linear_publication_history_locked(
                base_oid=base_oid,
                accepted_oid=accepted_now,
            )
            if retained_candidate is None and accepted_now != base_oid:
                raise PackageRefConflict(
                    "accepted package ref advanced without this job's candidate journal"
                )

        if retained_candidate is not None:
            parents = self._commit_parents_locked(retained_candidate)
            if accepted_now is None:
                if not is_new_package or parents:
                    raise PackageRefConflict(
                        "publishing candidate is outside the accepted package history"
                    )
            elif retained_candidate != accepted_now and parents != (accepted_now,):
                raise PackageRefConflict(
                    "publishing candidate is outside the accepted package history"
                )

        tree_oid = self._write_tree_locked(candidate)

        if (
            retained_candidate is not None
            and self._commit_tree_oid_locked(retained_candidate) == tree_oid
        ):
            # Reconstruct the same prepared publication.  This is the recovery
            # path both before and after the accepted-ref CAS.
            commit_oid = retained_candidate
            if accepted_now == commit_oid:
                expected_accepted = accepted_now
            else:
                parents = self._commit_parents_locked(commit_oid)
                expected_accepted = parents[0] if len(parents) == 1 else None
                if len(parents) > 1 or accepted_now != expected_accepted:
                    raise PackageRefConflict(
                        "accepted package ref is outside the retained publication"
                    )
            created_commit = accepted_now != commit_oid
        else:
            if (
                retained_candidate is not None
                and retained_candidate != accepted_now
            ):
                raise PackageRefConflict(
                    "retained publication cannot be replaced before it is accepted"
                )
            expected_accepted = accepted_now
            created_commit = not (
                expected_accepted is not None
                and self._commit_tree_oid_locked(expected_accepted) == tree_oid
            )
            if created_commit:
                commit_oid = self._commit_tree_locked(
                    tree_oid,
                    parent=expected_accepted,
                    message=(
                        message
                        if message is not None
                        else (
                            f"Accept Site-AI package {package_id} "
                            f"for job {job_id}"
                        )
                    ),
                )
            else:
                assert expected_accepted is not None
                commit_oid = expected_accepted
            self._retain_candidate_locked(
                candidate_ref,
                commit_oid,
                expected=retained_candidate,
            )
        parents = self._commit_parents_locked(commit_oid)
        if commit_oid == base_oid:
            runtime_predecessor_oid = commit_oid
        elif len(parents) == 1:
            runtime_predecessor_oid = parents[0]
        elif not parents:
            runtime_predecessor_oid = None
        else:
            raise PackageRepositoryError(
                "package publication commit has multiple parents"
            )
        # A retry can discover a ref whose update committed before the prior
        # caller lost its directory-fsync result.  Even the reconstruction
        # path must complete that durability barrier before returning.
        self._sync_managed_ref_directories_locked(
            (accepted_ref, base_ref, candidate_ref)
        )
        return PreparedPackageCommit(
            package_id=package_id,
            job_id=job_id,
            digest=candidate.digest,
            tree_oid=tree_oid,
            commit_oid=commit_oid,
            expected_accepted=expected_accepted,
            runtime_predecessor_oid=runtime_predecessor_oid,
            base_oid=base_oid,
            accepted_ref=accepted_ref,
            candidate_ref=candidate_ref,
            base_ref=base_ref,
            created_commit=created_commit,
            is_new_package=is_new_package,
        )

    def advance_accepted(self, prepared: PreparedPackageCommit) -> str:
        """Atomically prove the journal and CAS its accepted ref."""

        if not isinstance(prepared, PreparedPackageCommit):
            raise TypeError("prepared must be a PreparedPackageCommit")
        with repository_operation_lock(self.layout, exclusive=False):
            self._validate_prepared_locked(prepared)
            commands = (
                self._verify_ref_command(prepared.candidate_ref, prepared.commit_oid),
                self._verify_ref_command(prepared.base_ref, prepared.base_oid),
                self._update_ref_command(
                    prepared.accepted_ref,
                    prepared.commit_oid,
                    prepared.expected_accepted,
                ),
            )
            try:
                self._run_ref_transaction_locked(
                    commands,
                    message="accepted package ref changed before compare-and-swap",
                )
            except PackageRefConflict as original:
                # A lost update-ref reply is idempotent only when the entire
                # job journal still proves this exact accepted commit.
                try:
                    self._run_ref_transaction_locked(
                        (
                            self._verify_ref_command(
                                prepared.candidate_ref,
                                prepared.commit_oid,
                            ),
                            self._verify_ref_command(
                                prepared.base_ref,
                                prepared.base_oid,
                            ),
                            self._verify_ref_command(
                                prepared.accepted_ref,
                                prepared.commit_oid,
                            ),
                        ),
                        message="accepted package publication journal changed",
                    )
                except PackageRefConflict:
                    raise original
            return prepared.commit_oid

    def _validate_prepared_locked(self, prepared: PreparedPackageCommit) -> None:
        package = nondefault_package_id(prepared.package_id)
        job = normalize_job_id(prepared.job_id)
        commit = normalize_object_id(prepared.commit_oid)
        normalize_object_id(prepared.tree_oid)
        if prepared.expected_accepted is not None:
            normalize_object_id(prepared.expected_accepted)
        if prepared.base_oid is not None:
            normalize_object_id(prepared.base_oid)
        if not isinstance(prepared.is_new_package, bool):
            raise PackageRepositoryError("prepared package kind is invalid")
        if prepared.is_new_package == (prepared.base_oid is not None):
            raise PackageRepositoryError(
                "prepared package base does not match its kind"
            )
        expected_refs = (
            self.layout.accepted_ref(package),
            self.layout.publishing_ref(package, job, "candidate"),
            self.layout.publishing_ref(package, job, "base"),
        )
        if expected_refs != (
            prepared.accepted_ref,
            prepared.candidate_ref,
            prepared.base_ref,
        ):
            raise PackageRepositoryError("prepared package refs are inconsistent")
        if self._object_type_locked(commit) != "commit":
            raise PackageRepositoryError("prepared package object is not a commit")
        if self._commit_tree_oid_locked(commit) != prepared.tree_oid:
            raise PackageRepositoryError("prepared package tree is inconsistent")
        parents = self._commit_parents_locked(commit)
        if commit != prepared.expected_accepted and parents != (
            ()
            if prepared.expected_accepted is None
            else (prepared.expected_accepted,)
        ):
            raise PackageRepositoryError("prepared package history is inconsistent")
        if prepared.is_new_package:
            if not self._has_rooted_linear_history_locked(commit):
                raise PackageRepositoryError(
                    "prepared new package history is not rooted and linear"
                )
        else:
            assert prepared.base_oid is not None
            if (
                prepared.expected_accepted is None
                or not self._has_rooted_linear_history_locked(prepared.base_oid)
                or not self._is_linear_descendant_locked(
                    prepared.expected_accepted,
                    prepared.base_oid,
                )
            ):
                raise PackageRepositoryError(
                    "prepared existing package history is inconsistent"
                )

    def tree_for_commit(self, commit_oid: object) -> PackageTree:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._tree_for_commit_locked(commit_oid)

    def _tree_for_commit_locked(self, commit_oid: object) -> PackageTree:
        commit = normalize_object_id(commit_oid)
        tree_oid = self._commit_tree_oid_locked(commit)
        limits = SITE_AI_CANDIDATE_TREE_LIMITS
        object_id_length = self._object_id_length_locked()
        listing_limit = _git_tree_listing_limit(
            limits,
            object_id_length=object_id_length,
        )
        result = self._git_bounded_stdout(
            "ls-tree",
            "-r",
            "-z",
            "--full-tree",
            "--long",
            tree_oid,
            max_stdout_bytes=listing_limit,
            tree_limit_on_stdout=True,
        )
        metadata = _git_tree_metadata(
            result.stdout,
            limits=limits,
            object_id_length=object_id_length,
        )
        del result
        payloads: dict[str, bytes] = {}
        entries: list[PackageTreeEntry] = []
        for item in metadata:
            payload = payloads.get(item.oid)
            if payload is None:
                blob = self._git_bounded_stdout(
                    "cat-file",
                    "blob",
                    item.oid,
                    max_stdout_bytes=item.size,
                    tree_limit_on_stdout=False,
                )
                payload = blob.stdout
                if len(payload) != item.size:
                    raise PackageRepositoryError("Git package blob size is inconsistent")
                payloads[item.oid] = payload
            elif len(payload) != item.size:
                raise PackageRepositoryError("Git package blob size is inconsistent")
            entries.append(
                PackageTreeEntry(path=item.path, mode=item.mode, data=payload)
            )
        return PackageTree.from_entries(entries)

    def delete_ref(self, ref: str, *, expected: object) -> bool:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._delete_ref_locked(ref, expected=expected)

    def _delete_ref_locked(self, ref: str, *, expected: object) -> bool:
        normalized = normalize_object_id(expected)
        current = self._read_ref_locked(ref)
        if current is None:
            self._sync_managed_ref_directories_locked((ref,))
            return False
        if current != normalized:
            raise PackageRefConflict(f"Git ref changed before deletion: {ref}")
        self._delete_refs_locked(((ref, normalized),))
        return True

    def delete_job_refs(self, package_id: object, job_id: object) -> tuple[str, ...]:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._delete_job_refs_locked(package_id, job_id)

    def _delete_job_refs_locked(
        self,
        package_id: object,
        job_id: object,
    ) -> tuple[str, ...]:
        package = nondefault_package_id(package_id)
        job = normalize_job_id(job_id)
        refs = (
            self.layout.publishing_ref(package, job, "base"),
            self.layout.publishing_ref(package, job, "candidate"),
        )
        present = tuple(
            (ref, oid)
            for ref in refs
            if (oid := self._read_ref_locked(ref)) is not None
        )
        if present:
            self._delete_refs_locked(present)
        else:
            self._sync_managed_ref_directories_locked(refs)
        return tuple(ref for ref, _oid in present)

    def publishing_base(self, package_id: object, job_id: object) -> str | None:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._publishing_base_locked(package_id, job_id)

    def _publishing_base_locked(
        self,
        package_id: object,
        job_id: object,
    ) -> str | None:
        return self._read_ref_locked(
            self.layout.publishing_ref(package_id, job_id, "base"),
            require_commit=True,
        )

    def publishing_candidate(self, package_id: object, job_id: object) -> str | None:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._publishing_candidate_locked(package_id, job_id)

    def _publishing_candidate_locked(
        self,
        package_id: object,
        job_id: object,
    ) -> str | None:
        return self._read_ref_locked(
            self.layout.publishing_ref(package_id, job_id, "candidate"),
            require_commit=True,
        )

    def retain_publication_base(self, package_id: object, job_id: object) -> str:
        """Freeze the accepted commit before an existing package is authored.

        Existing-package workflows establish this journal before review.  A
        later missing base is therefore an indeterminate publication fact,
        never evidence that the accepted ref remained unchanged.
        """

        self.ensure()
        package = nondefault_package_id(package_id)
        job = normalize_job_id(job_id)
        with repository_operation_lock(self.layout, exclusive=False):
            return self._retain_publication_base_locked(package, job)

    def _retain_publication_base_locked(self, package: int, job: str) -> str:
        base_ref = self.layout.publishing_ref(package, job, "base")
        existing = self._read_ref_locked(base_ref, require_commit=True)
        if existing is not None:
            self._sync_managed_ref_directories_locked((base_ref,))
            return existing
        candidate = self._publishing_candidate_locked(package, job)
        if candidate is not None:
            raise PackageRefConflict(
                "publishing candidate exists without its activation base"
            )
        accepted = self._accepted_commit_locked(package)
        if accepted is None:
            raise PackageRepositoryError(
                f"existing package {package} has no accepted Git commit"
            )
        self._update_ref_locked(base_ref, new=accepted, expected=None)
        return accepted

    def accepted_advanced(
        self,
        package_id: object,
        job_id: object,
    ) -> AcceptedRefState:
        """Classify accepted-ref movement without treating absence as false.

        ``ADVANCED`` requires both the job-scoped candidate ref and a
        single-parent path from the retained activation base to the accepted
        commit.  A missing candidate is not enough evidence: another job may
        have advanced the same package from the same base.
        """

        try:
            with repository_operation_lock(self.layout, exclusive=False):
                return self._accepted_advanced_locked(package_id, job_id)
        except PackageRepositoryError:
            return AcceptedRefState.UNKNOWN

    def _accepted_advanced_locked(
        self,
        package_id: object,
        job_id: object,
    ) -> AcceptedRefState:
        base = self._publishing_base_locked(package_id, job_id)
        accepted = self._accepted_commit_locked(package_id)
        if base is None or accepted is None:
            return AcceptedRefState.UNKNOWN
        if not self._has_rooted_linear_history_locked(base):
            return AcceptedRefState.UNKNOWN
        if accepted == base:
            return AcceptedRefState.UNCHANGED
        candidate = self._publishing_candidate_locked(package_id, job_id)
        if candidate != accepted:
            return AcceptedRefState.UNKNOWN
        if not self._is_linear_descendant_locked(accepted, base):
            return AcceptedRefState.UNKNOWN
        return AcceptedRefState.ADVANCED

    def rewind_unadvanced_candidate(
        self,
        package_id: object,
        job_id: object,
        *,
        is_new_package: bool,
    ) -> AcceptedRefState:
        """Drop only an unadvanced candidate while preserving ownership proof."""

        if not isinstance(is_new_package, bool):
            raise TypeError("is_new_package must be a boolean")
        package = nondefault_package_id(package_id)
        job = normalize_job_id(job_id)
        with repository_operation_lock(self.layout, exclusive=False):
            return self._rewind_unadvanced_candidate_locked(
                package,
                job,
                is_new_package=is_new_package,
            )

    def _rewind_unadvanced_candidate_locked(
        self,
        package: int,
        job: str,
        *,
        is_new_package: bool,
    ) -> AcceptedRefState:
        accepted_ref = self.layout.accepted_ref(package)
        base_ref = self.layout.publishing_ref(package, job, "base")
        candidate_ref = self.layout.publishing_ref(package, job, "candidate")
        accepted = self._read_ref_locked(accepted_ref, require_commit=True)
        base = self._read_ref_locked(base_ref, require_commit=True)
        candidate = self._read_ref_locked(candidate_ref, require_commit=True)

        if is_new_package:
            if base is not None:
                return AcceptedRefState.UNKNOWN
            if candidate is None:
                if accepted is not None:
                    return AcceptedRefState.UNKNOWN
                return self._verified_rewind_state_locked(
                    base_ref=base_ref,
                    base=None,
                    accepted_ref=accepted_ref,
                    accepted=None,
                    candidate_ref=candidate_ref,
                    candidate=None,
                    state=AcceptedRefState.UNCHANGED,
                )
            if accepted is None:
                if self._commit_parents_locked(candidate):
                    return AcceptedRefState.UNKNOWN
                return self._verified_rewind_state_locked(
                    base_ref=base_ref,
                    base=None,
                    accepted_ref=accepted_ref,
                    accepted=None,
                    candidate_ref=candidate_ref,
                    candidate=candidate,
                    candidate_new=None,
                    state=AcceptedRefState.UNCHANGED,
                )
            if not self._has_rooted_linear_history_locked(accepted):
                return AcceptedRefState.UNKNOWN
            if candidate == accepted:
                return self._verified_rewind_state_locked(
                    base_ref=base_ref,
                    base=None,
                    accepted_ref=accepted_ref,
                    accepted=accepted,
                    candidate_ref=candidate_ref,
                    candidate=candidate,
                    state=AcceptedRefState.ADVANCED,
                )
            if self._commit_parents_locked(candidate) == (accepted,):
                return self._verified_rewind_state_locked(
                    base_ref=base_ref,
                    base=None,
                    accepted_ref=accepted_ref,
                    accepted=accepted,
                    candidate_ref=candidate_ref,
                    candidate=candidate,
                    candidate_new=accepted,
                    state=AcceptedRefState.ADVANCED,
                )
            return AcceptedRefState.UNKNOWN

        if base is None or accepted is None:
            return AcceptedRefState.UNKNOWN
        if (
            not self._has_rooted_linear_history_locked(base)
            or not self._is_linear_descendant_locked(accepted, base)
        ):
            return AcceptedRefState.UNKNOWN
        if accepted == base:
            if candidate is None:
                candidate_new: str | None | object = ...
            elif candidate == accepted or self._commit_parents_locked(candidate) == (
                accepted,
            ):
                candidate_new = None
            else:
                return AcceptedRefState.UNKNOWN
            return self._verified_rewind_state_locked(
                base_ref=base_ref,
                base=base,
                accepted_ref=accepted_ref,
                accepted=accepted,
                candidate_ref=candidate_ref,
                candidate=candidate,
                candidate_new=candidate_new,
                state=AcceptedRefState.UNCHANGED,
            )
        if candidate == accepted:
            candidate_new = ...
        elif candidate is not None and self._commit_parents_locked(candidate) == (
            accepted,
        ):
            candidate_new = accepted
        else:
            return AcceptedRefState.UNKNOWN
        return self._verified_rewind_state_locked(
            base_ref=base_ref,
            base=base,
            accepted_ref=accepted_ref,
            accepted=accepted,
            candidate_ref=candidate_ref,
            candidate=candidate,
            candidate_new=candidate_new,
            state=AcceptedRefState.ADVANCED,
        )

    def _verified_rewind_state_locked(
        self,
        *,
        base_ref: str,
        base: str | None,
        accepted_ref: str,
        accepted: str | None,
        candidate_ref: str,
        candidate: str | None,
        candidate_new: str | None | object = ...,
        state: AcceptedRefState,
    ) -> AcceptedRefState:
        commands = [
            self._verify_ref_command(base_ref, base),
            self._verify_ref_command(accepted_ref, accepted),
        ]
        if candidate_new is ...:
            commands.append(self._verify_ref_command(candidate_ref, candidate))
        elif candidate_new is None:
            commands.append(
                self._verify_ref_command(candidate_ref, None)
                if candidate is None
                else self._delete_ref_command(candidate_ref, candidate)
            )
        else:
            assert isinstance(candidate_new, str) and candidate is not None
            commands.append(
                self._update_ref_command(candidate_ref, candidate_new, candidate)
            )
        try:
            self._run_ref_transaction_locked(
                tuple(commands),
                message="publishing candidate changed during rewind",
            )
        except PackageRefConflict:
            return AcceptedRefState.UNKNOWN
        return state

    def publishing_refs(self) -> tuple[PublishingRefs, ...]:
        """Return every job-scoped publication journal in canonical order."""

        with repository_operation_lock(self.layout, exclusive=False):
            return self._publishing_refs_locked()

    def _publishing_refs_locked(self) -> tuple[PublishingRefs, ...]:
        self._require_repository()
        result = self._git(
            "for-each-ref",
            "--format=%(refname) %(objectname)",
            "refs/packages",
        )
        grouped: dict[tuple[int, str], dict[str, str]] = {}
        try:
            lines = result.stdout.decode("ascii").splitlines()
        except UnicodeDecodeError as exc:
            raise PackageRepositoryError("managed Git refs are not ASCII") from exc
        for line in lines:
            values = line.split(" ")
            if len(values) != 2:
                raise PackageRepositoryError("managed Git ref output is malformed")
            ref, oid = values
            normalize_object_id(oid)
            parts = ref.split("/")
            if len(parts) == 4 and parts[:2] == ["refs", "packages"]:
                # Accepted refs are intentionally not job journals.
                if parts[3] != "accepted":
                    raise PackageRepositoryError("unknown managed Git ref")
                nondefault_package_id(parts[2])
                continue
            _require_managed_ref(ref)
            package = nondefault_package_id(parts[2])
            job = normalize_job_id(parts[4])
            kind = parts[5]
            entry = grouped.setdefault((package, job), {})
            if kind in entry:
                raise PackageRepositoryError("duplicate managed Git ref")
            entry[kind] = oid
        return tuple(
            PublishingRefs(
                package_id=package,
                job_id=job,
                base_oid=refs.get("base"),
                candidate_oid=refs.get("candidate"),
            )
            for (package, job), refs in sorted(grouped.items())
        )

    def accepted_refs(self) -> tuple[tuple[int, str], ...]:
        """Return every public accepted ref in package-id order."""

        with repository_operation_lock(self.layout, exclusive=False):
            return self._accepted_refs_locked()

    def _accepted_refs_locked(self) -> tuple[tuple[int, str], ...]:
        self._require_repository()
        result = self._git(
            "for-each-ref",
            "--format=%(refname) %(objectname)",
            "refs/packages",
        )
        accepted: list[tuple[int, str]] = []
        try:
            lines = result.stdout.decode("ascii").splitlines()
        except UnicodeDecodeError as exc:
            raise PackageRepositoryError("managed Git refs are not ASCII") from exc
        for line in lines:
            values = line.split(" ")
            if len(values) != 2:
                raise PackageRepositoryError("managed Git ref output is malformed")
            ref, oid = values
            parts = ref.split("/")
            if len(parts) == 4 and parts[:2] == ["refs", "packages"]:
                if parts[3] != "accepted":
                    raise PackageRepositoryError("unknown managed Git ref")
                package = nondefault_package_id(parts[2])
                normalize_object_id(oid)
                accepted.append((package, oid))
        return tuple(sorted(accepted))

    def delete_publishing_candidate(
        self,
        package_id: object,
        job_id: object,
    ) -> bool:
        with repository_operation_lock(self.layout, exclusive=False):
            ref = self.layout.publishing_ref(package_id, job_id, "candidate")
            current = self._read_ref_locked(ref)
            if current is None:
                self._sync_managed_ref_directories_locked((ref,))
                return False
            return self._delete_ref_locked(ref, expected=current)

    def delete_accepted(self, package_id: object, *, expected: object) -> bool:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._delete_ref_locked(
                self.accepted_ref(package_id),
                expected=expected,
            )

    def fsck(self) -> None:
        with repository_operation_lock(self.layout, exclusive=False):
            self._fsck_locked()

    def _fsck_locked(self) -> None:
        self._require_repository()
        self._git("fsck", "--strict", "--no-dangling")

    def maybe_maintain(
        self,
        *,
        now: datetime | None = None,
        min_interval: timedelta = _DEFAULT_MAINTENANCE_INTERVAL,
        unreachable_grace: timedelta = _DEFAULT_UNREACHABLE_GRACE,
    ) -> GitMaintenanceReport:
        """Run delayed cruft GC when due without waiting for active Git work."""

        current = _maintenance_time(now)
        interval = _maintenance_duration(
            min_interval,
            label="maintenance interval",
            allow_zero=True,
        )
        grace = _maintenance_duration(
            unreachable_grace,
            label="unreachable grace",
            allow_zero=False,
        )
        self.layout.ensure_directories()
        with repository_operation_lock(
            self.layout,
            exclusive=True,
            blocking=False,
        ) as operation_lock:
            if not operation_lock.acquired:
                return GitMaintenanceReport(
                    status=GitMaintenanceStatus.BUSY,
                    last_success_at=None,
                )
            if operation_lock.descriptor is None:
                raise PackageRepositoryError(
                    "repository maintenance lock has no descriptor"
                )
            self._ensure_locked()
            self._cleanup_git_maintenance_transients_locked()
            identity = _plain_directory_identity(self.path)
            last_success = self._read_maintenance_marker_locked(identity)
            if (
                last_success is not None
                and last_success <= current
                and current - last_success < interval
            ):
                return GitMaintenanceReport(
                    status=GitMaintenanceStatus.NOT_DUE,
                    last_success_at=last_success,
                )

            prune_before = current - grace
            self._fsck_locked()
            try:
                result = self._run_maintenance_process(
                    self._gc_command(prune_before),
                    lock_descriptor=operation_lock.descriptor,
                )
                if result.returncode != 0:
                    raise PackageRepositoryError(_error_text(result))
            except BaseException:
                self._cleanup_git_maintenance_transients_locked()
                raise
            self._cleanup_git_maintenance_transients_locked()
            self._fsck_locked()
            self._write_maintenance_marker_locked(identity, current)
            return GitMaintenanceReport(
                status=GitMaintenanceStatus.COMPLETED,
                last_success_at=current,
                prune_before=prune_before,
            )

    def _gc_command(self, prune_before: datetime) -> tuple[str, ...]:
        cutoff = prune_before.astimezone(UTC).isoformat().replace("+00:00", "Z")
        return (
            "git",
            f"--git-dir={self.path}",
            "gc",
            "--quiet",
            "--cruft",
            f"--prune={cutoff}",
        )

    @property
    def _maintenance_marker(self) -> Path:
        return self.layout.state_root / _MAINTENANCE_MARKER

    def _read_maintenance_marker_locked(
        self,
        repository_identity: tuple[int, int],
    ) -> datetime | None:
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(self._maintenance_marker, flags)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise PackageRepositoryError(
                "Git maintenance marker cannot be opened"
            ) from exc
        try:
            metadata = os.fstat(descriptor)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
                or metadata.st_size <= 0
                or metadata.st_size > 1024
            ):
                raise PackageRepositoryError("Git maintenance marker is invalid")
            payload = bytearray()
            while len(payload) <= 1024:
                chunk = os.read(descriptor, 1025 - len(payload))
                if not chunk:
                    break
                payload.extend(chunk)
            if len(payload) > 1024:
                raise PackageRepositoryError("Git maintenance marker is too large")
        except PackageRepositoryError:
            raise
        except OSError as exc:
            raise PackageRepositoryError(
                "Git maintenance marker cannot be read"
            ) from exc
        finally:
            os.close(descriptor)
        try:
            decoded = json.loads(bytes(payload))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PackageRepositoryError("Git maintenance marker is invalid") from exc
        if (
            not isinstance(decoded, dict)
            or set(decoded)
            != {
                "last_success_unix_microseconds",
                "profile",
                "repository_device",
                "repository_inode",
            }
            or decoded.get("profile") != _MAINTENANCE_PROFILE
            or isinstance(decoded.get("repository_device"), bool)
            or decoded.get("repository_device") != repository_identity[0]
            or isinstance(decoded.get("repository_inode"), bool)
            or decoded.get("repository_inode") != repository_identity[1]
        ):
            raise PackageRepositoryError("Git maintenance marker is invalid")
        timestamp = decoded.get("last_success_unix_microseconds")
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, int)
            or timestamp < 0
        ):
            raise PackageRepositoryError("Git maintenance marker timestamp is invalid")
        last_success = _datetime_from_microseconds(timestamp)
        if bytes(payload) != _maintenance_marker_bytes(
            repository_identity,
            last_success,
        ):
            raise PackageRepositoryError("Git maintenance marker is not canonical")
        return last_success

    def _write_maintenance_marker_locked(
        self,
        repository_identity: tuple[int, int],
        completed_at: datetime,
    ) -> None:
        payload = _maintenance_marker_bytes(repository_identity, completed_at)
        temporary = self.layout.state_root / (
            f".{_MAINTENANCE_MARKER}.{secrets.token_hex(8)}.tmp"
        )
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor: int | None = None
        try:
            descriptor = os.open(temporary, flags, 0o600)
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise PackageRepositoryError(
                    "Git maintenance temporary is not a plain file"
                )
            _write_all(descriptor, payload)
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = None
            os.replace(temporary, self._maintenance_marker)
            self._repository_entry_synced = False
            self.layout.sync_state_root()
            self._repository_entry_synced = True
        except PackageRepositoryError:
            raise
        except OSError as exc:
            raise PackageRepositoryError(
                "Git maintenance marker cannot be published"
            ) from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        if self._read_maintenance_marker_locked(repository_identity) != completed_at:
            raise PackageRepositoryError(
                "Git maintenance marker failed verification"
            )

    def _cleanup_git_maintenance_transients_locked(self) -> None:
        candidates = [self.path / "gc.pid", self.path / "packed-refs.lock"]
        pack_directory = self.path / "objects" / "pack"
        try:
            pack_entries = tuple(pack_directory.iterdir())
        except FileNotFoundError:
            pack_entries = ()
        except OSError as exc:
            raise PackageRepositoryError(
                "Git pack directory cannot be scanned"
            ) from exc
        for entry in pack_entries:
            if entry.name.startswith("tmp_pack_") or re.fullmatch(
                r"\.tmp-[0-9]+-pack-[0-9a-f]+(?:\..+)?",
                entry.name,
            ):
                candidates.append(entry)
        synced: set[Path] = set()
        for path in candidates:
            try:
                metadata = path.lstat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise PackageRepositoryError(
                    f"Git maintenance transient cannot be inspected: {path.name}"
                ) from exc
            if (
                stat.S_ISLNK(metadata.st_mode)
                or not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
            ):
                raise PackageRepositoryError(
                    f"Git maintenance transient is not a plain file: {path.name}"
                )
            try:
                path.unlink()
            except OSError as exc:
                raise PackageRepositoryError(
                    f"Git maintenance transient cannot be removed: {path.name}"
                ) from exc
            synced.add(path.parent)
        for directory in sorted(synced, key=os.fspath):
            try:
                sync_directory_durably(directory)
            except SitePackageError as exc:
                raise PackageRepositoryError(
                    "Git maintenance cleanup could not be synchronized"
                ) from exc

    def _run_maintenance_process(
        self,
        arguments: tuple[str, ...],
        *,
        lock_descriptor: int,
    ) -> subprocess.CompletedProcess[bytes]:
        try:
            process = subprocess.Popen(
                list(arguments),
                cwd=self.layout.state_root,
                env=_git_environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                pass_fds=(lock_descriptor,),
            )
        except OSError as exc:
            raise PackageRepositoryError(
                f"could not execute Git maintenance: {exc}"
            ) from exc
        try:
            stdout, stderr = process.communicate(timeout=self.git_timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            self._terminate_process_group(process)
            raise PackageRepositoryTimeout(
                f"Git maintenance exceeded the {self.git_timeout_seconds:g}s deadline"
            ) from exc
        self._require_process_group_gone(process.pid)
        return subprocess.CompletedProcess(
            args=list(arguments),
            returncode=process.returncode,
            stdout=stdout,
            stderr=stderr,
        )

    def _terminate_process_group(self, process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + min(1.0, self.git_timeout_seconds)
        while process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            process.communicate(timeout=min(1.0, self.git_timeout_seconds))
        except subprocess.TimeoutExpired as exc:
            raise PackageRepositoryError(
                "Git maintenance process group could not be reaped"
            ) from exc
        self._require_process_group_gone(process.pid)

    def _require_process_group_gone(self, process_group: int) -> None:
        deadline = time.monotonic() + min(1.0, self.git_timeout_seconds)
        while True:
            try:
                os.killpg(process_group, 0)
            except ProcessLookupError:
                return
            except PermissionError as exc:
                raise PackageRepositoryError(
                    "Git maintenance process group cannot be verified"
                ) from exc
            if time.monotonic() >= deadline:
                raise PackageRepositoryError(
                    "Git maintenance process group is still alive"
                )
            time.sleep(0.01)

    def _retain_candidate_locked(
        self,
        ref: str,
        commit: str,
        *,
        expected: str | None,
    ) -> None:
        observed = self._read_ref_locked(ref, require_commit=True)
        if observed == commit:
            self._update_ref_locked(ref, new=commit, expected=commit)
            return
        if observed != expected:
            raise PackageRefConflict(
                "publishing candidate changed before compare-and-swap"
            )
        self._update_ref_locked(ref, new=commit, expected=expected)

    def _require_linear_publication_history_locked(
        self,
        *,
        base_oid: str | None,
        accepted_oid: str | None,
    ) -> None:
        if base_oid is None or accepted_oid is None:
            if base_oid is not None:
                raise PackageRefConflict(
                    "publishing base exists without an accepted package ref"
                )
            return
        if not self._is_linear_descendant_locked(accepted_oid, base_oid):
            raise PackageRefConflict(
                "accepted package ref diverged from its publishing base"
            )

    def _is_linear_descendant_locked(
        self,
        descendant: str,
        ancestor: str,
    ) -> bool:
        current = normalize_object_id(descendant)
        target = normalize_object_id(ancestor)
        visited: set[str] = set()
        while current != target:
            if current in visited:
                return False
            visited.add(current)
            parents = self._commit_parents_locked(current)
            if len(parents) != 1:
                return False
            current = parents[0]
        return True

    def _has_rooted_linear_history_locked(self, commit_oid: str) -> bool:
        current = normalize_object_id(commit_oid)
        visited: set[str] = set()
        while True:
            if current in visited:
                return False
            visited.add(current)
            parents = self._commit_parents_locked(current)
            if not parents:
                return True
            if len(parents) != 1:
                return False
            current = parents[0]

    def _write_tree_locked(self, package_tree: PackageTree) -> str:
        root: _TreeNode = {}
        for entry in package_tree.entries:
            node = root
            parts = entry.path.split("/")
            for part in parts[:-1]:
                current = node.get(part)
                if isinstance(current, PackageTreeEntry):
                    raise PackageRepositoryError(
                        f"package path is both a file and directory: {part}"
                    )
                if current is None:
                    child: _TreeNode = {}
                    node[part] = child
                    node = child
                else:
                    node = current
            leaf = parts[-1]
            if leaf in node:
                raise PackageRepositoryError(
                    f"package path collides with another entry: {entry.path}"
                )
            node[leaf] = entry
        return self._write_tree_node_locked(root)

    def _write_tree_node_locked(self, node: _TreeNode) -> str:
        records: list[bytes] = []
        for name in sorted(node, key=lambda value: value.encode("utf-8")):
            value = node[name]
            encoded_name = name.encode("utf-8")
            if isinstance(value, PackageTreeEntry):
                oid = _single_line(
                    self._git(
                        "hash-object",
                        "-w",
                        "--no-filters",
                        "--stdin",
                        input_bytes=value.data,
                    ).stdout,
                    label=f"Git blob {value.path}",
                )
                normalize_object_id(oid)
                records.append(
                    f"{value.mode:o} blob {oid}\t".encode("ascii")
                    + encoded_name
                    + b"\0"
                )
            else:
                oid = self._write_tree_node_locked(value)
                records.append(
                    f"040000 tree {oid}\t".encode("ascii") + encoded_name + b"\0"
                )
        oid = _single_line(
            self._git("mktree", "-z", input_bytes=b"".join(records)).stdout,
            label="Git tree",
        )
        normalize_object_id(oid)
        return oid

    def _commit_tree_locked(
        self,
        tree_oid: str,
        *,
        parent: str | None,
        message: str,
    ) -> str:
        if not isinstance(message, str) or "\x00" in message:
            raise PackageRepositoryError("Git commit message must be text without NUL")
        arguments = ["commit-tree", tree_oid]
        if parent is not None:
            arguments.extend(("-p", parent))
        arguments.extend(("-F", "-"))
        commit = _single_line(
            self._git(
                *arguments, input_bytes=(message.rstrip("\n") + "\n").encode()
            ).stdout,
            label="Git commit",
        )
        normalize_object_id(commit)
        expected_parents = (parent,) if parent is not None else ()
        if (
            self._commit_tree_oid_locked(commit) != tree_oid
            or self._commit_parents_locked(commit) != expected_parents
        ):
            raise PackageRepositoryError("created Git commit failed verification")
        return commit

    def _update_ref_locked(
        self,
        ref: str,
        *,
        new: str,
        expected: str | None,
    ) -> None:
        self._run_ref_transaction_locked(
            (self._update_ref_command(ref, new, expected),),
            message=f"Git ref compare-and-swap failed for {ref}",
        )

    def _delete_refs_locked(self, refs: tuple[tuple[str, str], ...]) -> None:
        normalized = tuple(
            (_require_managed_ref(ref), normalize_object_id(oid))
            for ref, oid in refs
        )
        self._run_ref_transaction_locked(
            tuple(self._delete_ref_command(ref, oid) for ref, oid in normalized),
            message="Git ref deletion compare-and-swap failed",
        )

    def _run_ref_transaction_locked(
        self,
        commands: tuple[str, ...],
        *,
        message: str,
    ) -> None:
        refs = _ref_transaction_refs(commands)
        payload = "\n".join(
            ("start", "option no-deref", *commands, "prepare", "commit", "")
        ).encode("ascii")
        try:
            result = self._git(
                "update-ref",
                "--stdin",
                input_bytes=payload,
                check=False,
            )
        except BaseException:
            # A killed update-ref may have left a loose ref lock.  The next
            # ensure takes repository EX before rescanning strict lock names.
            self._managed_ref_locks_clean = False
            raise
        if result.returncode != 0:
            self._managed_ref_locks_clean = False
            raise PackageRefConflict(f"{message}: {_error_text(result)}")
        self._sync_managed_ref_directories_locked(refs)

    def _verify_ref_command(self, ref: str, expected: str | None) -> str:
        _require_managed_ref(ref)
        return f"verify {ref} {self._ref_value_locked(expected)}"

    def _update_ref_command(
        self,
        ref: str,
        new: str,
        expected: str | None,
    ) -> str:
        _require_managed_ref(ref)
        return (
            f"update {ref} {normalize_object_id(new)} "
            f"{self._ref_value_locked(expected)}"
        )

    def _delete_ref_command(self, ref: str, expected: str) -> str:
        _require_managed_ref(ref)
        return f"delete {ref} {normalize_object_id(expected)}"

    def _ref_value_locked(self, oid: str | None) -> str:
        return (
            "0" * self._object_id_length_locked()
            if oid is None
            else normalize_object_id(oid)
        )

    @property
    def object_id_length(self) -> int:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._object_id_length_locked()

    def _object_id_length_locked(self) -> int:
        self._require_repository()
        if self._object_id_length is None:
            self._object_id_length = self._detect_object_id_length()
        return self._object_id_length

    def _detect_object_id_length(self) -> int:
        object_format = _single_line(
            self._git("rev-parse", "--show-object-format").stdout,
            label="Git object format",
        )
        if object_format == "sha1":
            return 40
        if object_format == "sha256":
            return 64
        raise PackageRepositoryError(f"unsupported Git object format: {object_format}")

    def _require_repository(self) -> None:
        if not self.path.is_dir() or self.path.is_symlink():
            raise PackageRepositoryError("package repository is not initialized")

    def _git(
        self,
        *arguments: str,
        input_bytes: bytes | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        return self._run(
            "git",
            f"--git-dir={self.path}",
            *arguments,
            input_bytes=input_bytes,
            check=check,
        )

    def _git_bounded_stdout(
        self,
        *arguments: str,
        max_stdout_bytes: int,
        tree_limit_on_stdout: bool,
    ) -> subprocess.CompletedProcess[bytes]:
        return self._run_bounded_stdout(
            "git",
            f"--git-dir={self.path}",
            *arguments,
            max_stdout_bytes=max_stdout_bytes,
            tree_limit_on_stdout=tree_limit_on_stdout,
        )

    def _run_bounded_stdout(
        self,
        *arguments: str,
        max_stdout_bytes: int,
        tree_limit_on_stdout: bool,
    ) -> subprocess.CompletedProcess[bytes]:
        lock_descriptor = _current_repository_lock(self.layout)
        try:
            process = subprocess.Popen(
                list(arguments),
                cwd=self.layout.state_root,
                env=_git_environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                pass_fds=(lock_descriptor,) if lock_descriptor is not None else (),
            )
        except OSError as exc:
            raise PackageRepositoryError(f"could not execute Git: {exc}") from exc

        assert process.stdout is not None
        assert process.stderr is not None
        selector = selectors.DefaultSelector()
        stdout = bytearray()
        stderr = bytearray()
        try:
            selector.register(process.stdout, selectors.EVENT_READ, "stdout")
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")
            deadline = time.monotonic() + self.git_timeout_seconds
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self._git_timeout(arguments)
                ready = selector.select(remaining)
                if not ready:
                    continue
                for key, _events in ready:
                    if key.data == "stdout":
                        target = stdout
                        limit = max_stdout_bytes
                    else:
                        target = stderr
                        limit = _GIT_STDERR_LIMIT_BYTES
                    room = limit - len(target)
                    try:
                        chunk = os.read(
                            key.fd,
                            min(_GIT_READ_CHUNK_BYTES, room + 1),
                        )
                    except BlockingIOError:
                        continue
                    except OSError as exc:
                        raise PackageRepositoryError(
                            "Git package output could not be read"
                        ) from exc
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    target.extend(chunk)
                    if len(target) <= limit:
                        continue
                    if key.data == "stdout" and tree_limit_on_stdout:
                        raise PackageTreeLimitExceeded()
                    if key.data == "stdout":
                        raise PackageRepositoryError(
                            "Git package blob size is inconsistent"
                        )
                    raise PackageRepositoryError(
                        "Git package diagnostics exceed the read limit"
                    )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise self._git_timeout(arguments)
            try:
                returncode = process.wait(timeout=remaining)
            except subprocess.TimeoutExpired as exc:
                raise self._git_timeout(arguments) from exc
        except BaseException:
            self._terminate_bounded_git_process(process)
            raise
        finally:
            selector.close()
            process.stdout.close()
            process.stderr.close()

        result = subprocess.CompletedProcess(
            args=list(arguments),
            returncode=returncode,
            stdout=bytes(stdout),
            stderr=bytes(stderr),
        )
        if result.returncode != 0:
            raise PackageRepositoryError(_error_text(result))
        return result

    def _git_timeout(self, arguments: tuple[str, ...]) -> PackageRepositoryTimeout:
        command = arguments[0] if arguments else "Git"
        return PackageRepositoryTimeout(
            f"{command} exceeded the {self.git_timeout_seconds:g}s Git deadline"
        )

    def _terminate_bounded_git_process(
        self,
        process: subprocess.Popen[bytes],
    ) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError as exc:
            raise PackageRepositoryError(
                "bounded Git process could not be terminated"
            ) from exc
        try:
            process.wait(timeout=min(1.0, self.git_timeout_seconds))
        except subprocess.TimeoutExpired as exc:
            raise PackageRepositoryError(
                "bounded Git process could not be reaped"
            ) from exc

    def _run(
        self,
        *arguments: str,
        input_bytes: bytes | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        lock_descriptor = _current_repository_lock(self.layout)
        try:
            result = subprocess.run(
                list(arguments),
                cwd=self.layout.state_root,
                env=_git_environment(),
                input=input_bytes,
                capture_output=True,
                check=False,
                timeout=self.git_timeout_seconds,
                pass_fds=(lock_descriptor,) if lock_descriptor is not None else (),
            )
        except subprocess.TimeoutExpired as exc:
            command = arguments[0] if arguments else "Git"
            raise PackageRepositoryTimeout(
                f"{command} exceeded the {self.git_timeout_seconds:g}s Git deadline"
            ) from exc
        except OSError as exc:
            raise PackageRepositoryError(f"could not execute Git: {exc}") from exc
        if check and result.returncode != 0:
            raise PackageRepositoryError(_error_text(result))
        return result


def _git_environment() -> dict[str, str]:
    environment = os.environ.copy()
    for name in tuple(environment):
        # This repository is a local durability boundary, not a participant in
        # the caller's Git invocation.  In particular GIT_NAMESPACE can make
        # apparently successful refs disappear on the next clean process.
        if name.startswith("GIT_"):
            environment.pop(name, None)
    environment.update(
        {
            "GIT_AUTHOR_NAME": "WebArchiver Site-AI",
            "GIT_AUTHOR_EMAIL": "site-ai@webarchiver.invalid",
            "GIT_COMMITTER_NAME": "WebArchiver Site-AI",
            "GIT_COMMITTER_EMAIL": "site-ai@webarchiver.invalid",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_COUNT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "LC_ALL": "C",
            "TZ": "UTC",
        }
    )
    return environment


def _require_managed_ref(ref: object) -> str:
    if not isinstance(ref, str):
        raise PackageRepositoryError("package ref is invalid")
    parts = ref.split("/")
    try:
        if len(parts) == 4 and parts[:2] == ["refs", "packages"]:
            nondefault_package_id(parts[2])
            if parts[3] == "accepted":
                return ref
        elif (
            len(parts) == 6
            and parts[:2] == ["refs", "packages"]
            and parts[3] == "publishing"
            and parts[5] in {"base", "candidate"}
        ):
            nondefault_package_id(parts[2])
            normalize_job_id(parts[4])
            return ref
    except PackageLayoutError as exc:
        raise PackageRepositoryError("package ref is invalid") from exc
    raise PackageRepositoryError("package ref is outside the managed namespace")


def _ref_transaction_refs(commands: tuple[str, ...]) -> tuple[str, ...]:
    if not commands:
        raise PackageRepositoryError("Git ref transaction has no commands")
    refs: set[str] = set()
    for command in commands:
        fields = command.split(" ")
        expected_fields = {"verify": 3, "delete": 3, "update": 4}
        if (
            not fields
            or fields[0] not in expected_fields
            or len(fields) != expected_fields[fields[0]]
            or any(not field for field in fields)
        ):
            raise PackageRepositoryError("Git ref transaction command is invalid")
        refs.add(_require_managed_ref(fields[1]))
    return tuple(sorted(refs))


def _single_line(payload: bytes, *, label: str) -> str:
    try:
        lines = payload.decode("ascii").strip().splitlines()
    except UnicodeDecodeError as exc:
        raise PackageRepositoryError(f"{label} output is not ASCII") from exc
    if len(lines) != 1 or not lines[0]:
        raise PackageRepositoryError(f"{label} output is invalid")
    return lines[0]


def _error_text(result: subprocess.CompletedProcess[bytes]) -> str:
    payload = result.stderr or result.stdout or b"unknown Git failure"
    return payload.decode("utf-8", errors="replace").strip()[:1000]


__all__ = [
    "AcceptedRefState",
    "GitMaintenanceReport",
    "GitMaintenanceStatus",
    "PackageRefConflict",
    "PackageRepository",
    "PackageRepositoryError",
    "PackageRepositoryTimeout",
    "PreparedPackageCommit",
    "PublishingRefs",
    "RepositoryOperationLock",
    "repository_operation_lock",
]
