"""Process-shared repository lock and lock-handle verification."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import os
from pathlib import Path
import stat
from threading import local

from aichiver.site_ai.package.layout import PackageLayout

from .errors import PackageRepositoryError


@dataclass(frozen=True, slots=True)
class RepositoryOperationLock:
    acquired: bool
    descriptor: int | None


_REPOSITORY_LOCKS = local()


def _repository_lock_stack() -> list[tuple[Path, int]]:
    stack = getattr(_REPOSITORY_LOCKS, "stack", None)
    if stack is None:
        stack = []
        _REPOSITORY_LOCKS.stack = stack
    return stack


def current_repository_lock(layout: PackageLayout) -> int | None:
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
        raise PackageRepositoryError("secure package repository locking is unavailable")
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
        visible_lock = os.stat(path.name, dir_fd=root_fd, follow_symlinks=False)
        opened_root_metadata = os.fstat(root_fd)
        visible_root = root.lstat()
    except OSError as exc:
        raise PackageRepositoryError(
            "package repository lock path is unavailable"
        ) from exc
    if (
        not stat.S_ISREG(opened_lock_metadata.st_mode)
        or opened_lock_metadata.st_nlink != 1
        or (opened_lock_metadata.st_dev, opened_lock_metadata.st_ino) != lock_identity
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
        or (opened_root_metadata.st_dev, opened_root_metadata.st_ino) != root_identity
    ):
        raise PackageRepositoryError("package repository lock root changed")
    if (
        stat.S_ISLNK(visible_root.st_mode)
        or not stat.S_ISDIR(visible_root.st_mode)
        or (visible_root.st_dev, visible_root.st_ino) != root_identity
    ):
        raise PackageRepositoryError("package repository lock root path changed")


__all__ = ["RepositoryOperationLock", "repository_operation_lock"]
