"""Repository initialization, readiness markers, fsck, and delayed GC."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import re
import secrets
import stat

from aichiver.site_ai.package.durability import (
    sync_directory_durably,
    sync_directory_tree_durably,
)
from aichiver.site_ai.package.errors import SitePackageError

from .errors import PackageRepositoryError
from .lock import repository_operation_lock
from .models import GitMaintenanceReport, GitMaintenanceStatus
from .process import _error_text

_REPOSITORY_READY_PROFILE = "aichiver-site-ai-repository-ready/v1"
_MAINTENANCE_PROFILE = "aichiver-site-ai-git-maintenance/v1"
_MAINTENANCE_MARKER = "repository.maintenance"
_DEFAULT_MAINTENANCE_INTERVAL = timedelta(hours=24)
_DEFAULT_UNREACHABLE_GRACE = timedelta(days=14)
_TEMPORARY_PATTERNS = (
    re.compile(r"\.repository\.ready\.[0-9a-f]{16}\.tmp\Z"),
    re.compile(r"\.repository\.maintenance\.[0-9a-f]{16}\.tmp\Z"),
)
_TEMPORARY_PREFIXES = (".repository.ready.", ".repository.maintenance.")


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
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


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


class _RepositoryMaintenanceMixin:
    """Initialize and maintain the single durable bare repository."""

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
            self._run("git", "init", "--bare", "--quiet", str(self.path))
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

    def _config_matches(self, key: str, value: str) -> bool:
        current = self._git("config", "--local", "--get-all", key, check=False)
        if current.returncode not in {0, 1}:
            raise PackageRepositoryError(_error_text(current))
        try:
            values = current.stdout.decode("utf-8").splitlines()
        except UnicodeDecodeError as exc:
            raise PackageRepositoryError(
                f"package repository config is invalid: {key}"
            ) from exc
        return current.returncode == 0 and values == [value]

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
            _write_all(descriptor, payload)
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
            raise PackageRepositoryError("Git maintenance marker failed verification")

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
