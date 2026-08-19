"""One stable, inode-verified lock domain per candidate job."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat
from typing import Callable, Iterator

from .models import CandidateStoreError, _job_id


LOCKS_NAME = ".locks"


@contextmanager
def job_lock(
    *,
    root: Path,
    locks_root: Path,
    job_root: Callable[[int], Path],
    ensure: Callable[[], None],
    job_id: int,
) -> Iterator[Path]:
    job = _job_id(job_id)
    ensure()
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory:
        raise CandidateStoreError("secure candidate job locking is unavailable")
    cloexec = getattr(os, "O_CLOEXEC", 0)
    root_fd: int | None = None
    locks_fd: int | None = None
    lock_fd: int | None = None
    try:
        root_fd = os.open(root, os.O_RDONLY | nofollow | directory | cloexec)
        root_identity = _directory_identity(root_fd, root)
        locks_fd = os.open(
            LOCKS_NAME,
            os.O_RDONLY | nofollow | directory | cloexec,
            dir_fd=root_fd,
        )
        locks_identity = _directory_identity(locks_fd, locks_root)
        path = locks_root / f"{job}.lock"
        lock_fd = os.open(
            path.name,
            os.O_RDWR | os.O_CREAT | nofollow | cloexec,
            0o600,
            dir_fd=locks_fd,
        )
        os.fchmod(lock_fd, 0o600)
        os.fsync(lock_fd)
        os.fsync(locks_fd)
        lock_identity = _lock_identity(os.fstat(lock_fd), path)
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        _verify_job_lock(
            root_fd=root_fd,
            locks_fd=locks_fd,
            lock_fd=lock_fd,
            root_identity=root_identity,
            locks_identity=locks_identity,
            lock_identity=lock_identity,
            root=root,
            locks_root=locks_root,
            path=path,
        )
    except CandidateStoreError:
        _close_descriptors(lock_fd, locks_fd, root_fd)
        raise
    except OSError as exc:
        _close_descriptors(lock_fd, locks_fd, root_fd)
        raise CandidateStoreError("candidate job lock is unavailable") from exc
    failure: BaseException | None = None
    try:
        yield job_root(job)
        assert root_fd is not None and locks_fd is not None and lock_fd is not None
        _verify_job_lock(
            root_fd=root_fd,
            locks_fd=locks_fd,
            lock_fd=lock_fd,
            root_identity=root_identity,
            locks_identity=locks_identity,
            lock_identity=lock_identity,
            root=root,
            locks_root=locks_root,
            path=path,
        )
    except BaseException as exc:
        failure = exc
        raise
    finally:
        close_error = _close_descriptors(lock_fd, locks_fd, root_fd)
        if close_error is not None:
            if failure is not None:
                failure.add_note(
                    "candidate job lock descriptor close also failed: "
                    f"{close_error!r}"
                )
            else:
                raise CandidateStoreError(
                    "candidate job lock descriptor could not be closed"
                ) from close_error


def _directory_identity(descriptor: int, path: Path) -> tuple[int, int]:
    try:
        metadata = os.fstat(descriptor)
    except OSError as exc:
        raise CandidateStoreError(
            f"candidate lock directory is unavailable: {path}"
        ) from exc
    if not stat.S_ISDIR(metadata.st_mode):
        raise CandidateStoreError(f"candidate lock path is not a directory: {path}")
    return metadata.st_dev, metadata.st_ino


def _lock_identity(metadata: os.stat_result, path: Path) -> tuple[int, int]:
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise CandidateStoreError(
            f"candidate job lock is not a private regular file: {path}"
        )
    return metadata.st_dev, metadata.st_ino


def _verify_job_lock(
    *,
    root_fd: int,
    locks_fd: int,
    lock_fd: int,
    root_identity: tuple[int, int],
    locks_identity: tuple[int, int],
    lock_identity: tuple[int, int],
    root: Path,
    locks_root: Path,
    path: Path,
) -> None:
    try:
        opened_root = os.fstat(root_fd)
        opened_locks = os.fstat(locks_fd)
        opened_lock = os.fstat(lock_fd)
        visible_root = root.lstat()
        visible_locks = os.stat(LOCKS_NAME, dir_fd=root_fd, follow_symlinks=False)
        visible_lock = os.stat(path.name, dir_fd=locks_fd, follow_symlinks=False)
    except OSError as exc:
        raise CandidateStoreError("candidate job lock path is unavailable") from exc
    if (
        not stat.S_ISDIR(opened_root.st_mode)
        or (opened_root.st_dev, opened_root.st_ino) != root_identity
        or stat.S_ISLNK(visible_root.st_mode)
        or not stat.S_ISDIR(visible_root.st_mode)
        or (visible_root.st_dev, visible_root.st_ino) != root_identity
    ):
        raise CandidateStoreError("candidate store root changed while locked")
    if (
        not stat.S_ISDIR(opened_locks.st_mode)
        or (opened_locks.st_dev, opened_locks.st_ino) != locks_identity
        or stat.S_ISLNK(visible_locks.st_mode)
        or not stat.S_ISDIR(visible_locks.st_mode)
        or (visible_locks.st_dev, visible_locks.st_ino) != locks_identity
    ):
        raise CandidateStoreError(
            f"candidate lock directory changed while locked: {locks_root}"
        )
    if (
        not stat.S_ISREG(opened_lock.st_mode)
        or opened_lock.st_nlink != 1
        or (opened_lock.st_dev, opened_lock.st_ino) != lock_identity
        or not stat.S_ISREG(visible_lock.st_mode)
        or visible_lock.st_nlink != 1
        or (visible_lock.st_dev, visible_lock.st_ino) != lock_identity
    ):
        raise CandidateStoreError("candidate job lock changed while held")


def _close_descriptors(*descriptors: int | None) -> OSError | None:
    first_error: OSError | None = None
    for descriptor in descriptors:
        if descriptor is None:
            continue
        try:
            os.close(descriptor)
        except OSError as exc:
            if first_error is None:
                first_error = exc
    return first_error
