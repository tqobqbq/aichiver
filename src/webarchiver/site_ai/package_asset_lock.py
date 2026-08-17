"""Reentrant process-shared locks for all mutable assets of one package."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
import os
from pathlib import Path
import stat
from threading import get_ident, local
from typing import Protocol, runtime_checkable

from webarchiver.site_ai.package_layout import PackageLayout, nondefault_package_id


class PackageAssetLockError(RuntimeError):
    """A package asset lock could not be acquired or proved stable."""


@runtime_checkable
class AuthoringProcessHandoff(Protocol):
    """Narrow capability for one host guardian handoff per CLI process."""

    @property
    def package_id(self) -> int: ...

    def open(self) -> PackageAssetChildLease: ...


@dataclass(frozen=True, slots=True)
class PackageAssetLease:
    """A proved package lock held by the current process and thread.

    ``child_handoff`` is the only supported way to keep the lock alive after
    its owner is killed. The authoring CLI launcher gives the duplicate to a
    host guardian, which must not forward it to the model-visible subprocess.
    The descriptor otherwise remains close-on-exec.
    """

    package_id: int
    path: Path
    _root: Path = field(repr=False, compare=False)
    _root_fd: int = field(repr=False, compare=False)
    _lock_fd: int = field(repr=False, compare=False)
    _root_identity: tuple[int, int] = field(repr=False, compare=False)
    _lock_identity: tuple[int, int] = field(repr=False, compare=False)
    _owner_pid: int = field(repr=False, compare=False)
    _owner_thread: int = field(repr=False, compare=False)
    _lifetime: _LeaseLifetime = field(repr=False, compare=False)

    def validate(self) -> None:
        """Fail closed unless this process still owns the visible lock."""

        if not self._lifetime.active:
            raise PackageAssetLockError("package asset lease is no longer held")
        if self._owner_pid != os.getpid():
            raise PackageAssetLockError(
                "package asset lease cannot be inherited across a process fork"
            )
        if self._owner_thread != get_ident():
            raise PackageAssetLockError(
                "package asset lease cannot move between threads"
            )
        _verify_asset_handle(
            root_fd=self._root_fd,
            lock_fd=self._lock_fd,
            root_identity=self._root_identity,
            lock_identity=self._lock_identity,
            root=self._root,
            path=self.path,
        )
        if os.get_inheritable(self._root_fd) or os.get_inheritable(self._lock_fd):
            raise PackageAssetLockError(
                "package asset lease descriptor became inheritable"
            )

    def fileno(self) -> int:
        """Return the verified owner descriptor; it is non-inheritable."""

        self.validate()
        return self._lock_fd

    def child_handoff(self) -> PackageAssetChildLease:
        """Duplicate this flock for one explicit authoring-child launch."""

        self.validate()
        root_fd: int | None = None
        lock_fd: int | None = None
        try:
            root_fd = os.dup(self._root_fd)
            lock_fd = os.dup(self._lock_fd)
            os.set_inheritable(root_fd, False)
            os.set_inheritable(lock_fd, False)
            handoff = PackageAssetChildLease(
                package_id=self.package_id,
                path=self.path,
                _root=self._root,
                _root_fd=root_fd,
                _lock_fd=lock_fd,
                _root_identity=self._root_identity,
                _lock_identity=self._lock_identity,
                _owner_pid=self._owner_pid,
                _owner_thread=self._owner_thread,
            )
            root_fd = None
            lock_fd = None
            handoff.validate()
            return handoff
        except BaseException:
            if lock_fd is not None:
                os.close(lock_fd)
            if root_fd is not None:
                os.close(root_fd)
            raise

    def authoring_handoff(self) -> AuthoringProcessHandoff:
        """Return the narrow capability accepted by authoring CLI launches."""

        self.validate()
        return _PackageAssetAuthoringHandoff(self)


@dataclass(slots=True)
class PackageAssetChildLease:
    """A short-lived descriptor handoff for exactly one child spawn."""

    package_id: int
    path: Path
    _root: Path = field(repr=False)
    _root_fd: int = field(repr=False)
    _lock_fd: int = field(repr=False)
    _root_identity: tuple[int, int] = field(repr=False)
    _lock_identity: tuple[int, int] = field(repr=False)
    _owner_pid: int = field(repr=False)
    _owner_thread: int = field(repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def validate(self) -> None:
        """Prove that this open handoff still names the acquired lock."""

        if self._closed:
            raise PackageAssetLockError("package asset child lease is closed")
        if self._owner_pid != os.getpid():
            raise PackageAssetLockError(
                "package asset child lease cannot be managed after a process fork"
            )
        if self._owner_thread != get_ident():
            raise PackageAssetLockError(
                "package asset child lease cannot move between threads"
            )
        _verify_asset_handle(
            root_fd=self._root_fd,
            lock_fd=self._lock_fd,
            root_identity=self._root_identity,
            lock_identity=self._lock_identity,
            root=self._root,
            path=self.path,
        )
        if os.get_inheritable(self._root_fd) or os.get_inheritable(self._lock_fd):
            raise PackageAssetLockError(
                "package asset child lease descriptor became inheritable"
            )

    def fileno(self) -> int:
        self.validate()
        return self._lock_fd

    @property
    def pass_fds(self) -> tuple[int, ...]:
        """Descriptors to pass to the one intended ``Popen`` call."""

        return (self.fileno(),)

    def close(self) -> None:
        """Close the parent's handoff copies without releasing other holders."""

        if self._closed:
            return
        self._closed = True
        try:
            os.close(self._lock_fd)
        finally:
            os.close(self._root_fd)

    def __enter__(self) -> PackageAssetChildLease:
        self.validate()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except (AttributeError, OSError):
            pass


@dataclass(frozen=True, slots=True)
class _PackageAssetAuthoringHandoff:
    """Asset-lease-backed implementation of the authoring capability."""

    _lease: PackageAssetLease = field(repr=False, compare=False)

    @property
    def package_id(self) -> int:
        return self._lease.package_id

    def open(self) -> PackageAssetChildLease:
        """Open a single-use child lease while the owner lease is still held."""

        return self._lease.child_handoff()


@dataclass(slots=True)
class _LeaseLifetime:
    active: bool = True


@dataclass(slots=True)
class _HeldLock:
    lease: PackageAssetLease
    root_fd: int
    lock_fd: int
    root_identity: tuple[int, int]
    lock_identity: tuple[int, int]
    owner_pid: int
    depth: int = 1


_THREAD_STATE = local()


@contextmanager
def package_asset_lock(
    layout: PackageLayout,
    package_id: object,
) -> Iterator[PackageAssetLease]:
    """Exclusively lock one package, reusing an outer lock in this thread."""

    package = nondefault_package_id(package_id)
    layout.ensure_directories()
    root = layout.pointer_locks
    path = layout.pointer_lock(package)
    held_locks = _thread_held_locks()
    held = held_locks.get(path)
    if held is not None:
        if held.owner_pid != os.getpid():
            raise PackageAssetLockError(
                "package asset lock cannot be inherited across a process fork"
            )
        _verify_held_lock(held, root=root, path=path)
        held.depth += 1
        try:
            yield held.lease
        finally:
            held.depth -= 1
        return

    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory:
        raise PackageAssetLockError("secure package asset locking is unavailable")
    cloexec = getattr(os, "O_CLOEXEC", 0)
    root_fd: int | None = None
    lock_fd: int | None = None
    try:
        try:
            root_fd = os.open(root, os.O_RDONLY | directory | nofollow | cloexec)
            root_identity = _directory_identity(os.fstat(root_fd), root)
            lock_fd = os.open(
                path.name,
                os.O_RDWR | os.O_CREAT | nofollow | cloexec,
                0o600,
                dir_fd=root_fd,
            )
            lock_identity = _lock_identity(os.fstat(lock_fd), path)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            lease = PackageAssetLease(
                package_id=package,
                path=path,
                _root=root,
                _root_fd=root_fd,
                _lock_fd=lock_fd,
                _root_identity=root_identity,
                _lock_identity=lock_identity,
                _owner_pid=os.getpid(),
                _owner_thread=get_ident(),
                _lifetime=_LeaseLifetime(),
            )
            held = _HeldLock(
                lease=lease,
                root_fd=root_fd,
                lock_fd=lock_fd,
                root_identity=root_identity,
                lock_identity=lock_identity,
                owner_pid=os.getpid(),
            )
            _verify_held_lock(held, root=root, path=path)
        except PackageAssetLockError:
            raise
        except OSError as exc:
            raise PackageAssetLockError("package asset lock is unavailable") from exc
        held_locks[path] = held
        try:
            yield lease
        finally:
            lease._lifetime.active = False
            held_locks.pop(path, None)
    finally:
        try:
            if lock_fd is not None:
                # Do not issue LOCK_UN here: a child handoff is a dup of this
                # open file description, and the flock must survive until the
                # final parent/child copy closes.
                os.close(lock_fd)
        finally:
            if root_fd is not None:
                os.close(root_fd)


def _thread_held_locks() -> dict[Path, _HeldLock]:
    held = getattr(_THREAD_STATE, "held", None)
    if held is None:
        held = {}
        _THREAD_STATE.held = held
    return held


def _verify_held_lock(held: _HeldLock, *, root: Path, path: Path) -> None:
    _verify_asset_handle(
        root_fd=held.root_fd,
        lock_fd=held.lock_fd,
        root_identity=held.root_identity,
        lock_identity=held.lock_identity,
        root=root,
        path=path,
    )


def _verify_asset_handle(
    *,
    root_fd: int,
    lock_fd: int,
    root_identity: tuple[int, int],
    lock_identity: tuple[int, int],
    root: Path,
    path: Path,
) -> None:
    try:
        current_root = _directory_identity(os.fstat(root_fd), root)
        current_lock = _lock_identity(os.fstat(lock_fd), path)
        visible_root = root.lstat()
        visible_lock = os.stat(
            path.name,
            dir_fd=root_fd,
            follow_symlinks=False,
        )
    except PackageAssetLockError as exc:
        raise PackageAssetLockError("package asset lock path changed") from exc
    except OSError as exc:
        raise PackageAssetLockError("package asset lock path is unavailable") from exc
    if current_root != root_identity:
        raise PackageAssetLockError("package asset lock root changed")
    if current_lock != lock_identity:
        raise PackageAssetLockError("package asset lock changed")
    if _directory_identity(visible_root, root) != root_identity:
        raise PackageAssetLockError("package asset lock root path changed")
    if _lock_identity(visible_lock, path) != lock_identity:
        raise PackageAssetLockError("package asset lock path changed")


def _directory_identity(metadata: os.stat_result, path: Path) -> tuple[int, int]:
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise PackageAssetLockError(
            f"package asset lock root is not a plain directory: {path}"
        )
    return metadata.st_dev, metadata.st_ino


def _lock_identity(metadata: os.stat_result, path: Path) -> tuple[int, int]:
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise PackageAssetLockError(
            f"package asset lock is not a plain file: {path}"
        )
    return metadata.st_dev, metadata.st_ino


__all__ = [
    "AuthoringProcessHandoff",
    "PackageAssetChildLease",
    "PackageAssetLease",
    "PackageAssetLockError",
    "package_asset_lock",
]
