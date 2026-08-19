"""Symlink-safe, crash-durable candidate filesystem primitives."""

from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import Callable
from uuid import uuid4

from aichiver.site_ai.package.tree import (
    EXECUTABLE_FILE_MODE,
    PackageTree,
    PackageTreeEntry,
)

from .models import CandidateStoreError


def _absolute(path: str | Path) -> Path:
    return Path(os.path.abspath(os.fspath(Path(path).expanduser())))


def _materialize_tree(
    tree: PackageTree,
    destination: Path,
    *,
    readonly: bool,
    write_file: Callable[..., None],
) -> None:
    for entry in tree.entries:
        target = destination.joinpath(*entry.path.split("/"))
        # Seal directories only after every entry has been materialized.
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _require_beneath(destination, target)
        write_file(target, entry.data, mode=_file_mode(entry, readonly=readonly))
    if readonly:
        directories = sorted(
            (path for path in destination.rglob("*") if path.is_dir()),
            key=lambda path: len(path.parts),
            reverse=True,
        )
        for directory in directories:
            os.chmod(directory, 0o555)
        os.chmod(destination, 0o555)


def _file_mode(entry: PackageTreeEntry, *, readonly: bool) -> int:
    executable = entry.mode == EXECUTABLE_FILE_MODE
    if readonly:
        # Snapshots remain readable after validation drops host privileges.
        return 0o555 if executable else 0o444
    return 0o700 if executable else 0o600


def _write_new_file(path: Path, data: bytes, *, mode: int) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, mode)
    try:
        view = memoryview(data)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise CandidateStoreError(f"could not write candidate file: {path}")
            view = view[written:]
        os.fchmod(descriptor, mode)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _read_stable_plain_file(path: Path, *, max_bytes: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise CandidateStoreError(f"candidate marker is unavailable: {path}") from exc
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_size < 0
            or before.st_size > max_bytes
        ):
            raise CandidateStoreError(
                f"candidate marker is not a private plain file: {path}"
            )
        payload = bytearray()
        while len(payload) <= max_bytes:
            chunk = os.read(descriptor, max_bytes + 1 - len(payload))
            if not chunk:
                break
            payload.extend(chunk)
        after = os.fstat(descriptor)
    except CandidateStoreError:
        raise
    except OSError as exc:
        raise CandidateStoreError(f"candidate marker cannot be read: {path}") from exc
    finally:
        os.close(descriptor)
    if len(payload) > max_bytes or _file_fingerprint(after) != _file_fingerprint(
        before
    ):
        raise CandidateStoreError(f"candidate marker changed while reading: {path}")
    try:
        visible = path.lstat()
    except OSError as exc:
        raise CandidateStoreError(
            f"candidate marker path changed while reading: {path}"
        ) from exc
    if _file_fingerprint(visible) != _file_fingerprint(before):
        raise CandidateStoreError(
            f"candidate marker path changed while reading: {path}"
        )
    return bytes(payload)


def _file_fingerprint(metadata: os.stat_result) -> tuple[int, ...]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _replace_file(
    path: Path,
    data: bytes,
    *,
    write_file: Callable[..., None],
) -> None:
    temporary = path.with_name(f".{path.name}.tmp-{uuid4().hex}")
    try:
        write_file(temporary, data, mode=0o600)
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _sync_tree(root: Path) -> None:
    for path in root.rglob("*"):
        if path.is_file():
            _sync_file(path)
    directories = [root, *(path for path in root.rglob("*") if path.is_dir())]
    for directory in sorted(
        directories, key=lambda item: len(item.parts), reverse=True
    ):
        _sync_directory(directory)


def _sync_file(path: Path) -> None:
    descriptor = os.open(
        path,
        os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_directory(path: Path) -> None:
    descriptor = os.open(
        path,
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _make_writable(root: Path) -> None:
    if root.is_symlink():
        raise CandidateStoreError(f"candidate store entry became a symlink: {root}")
    for path in root.rglob("*"):
        if path.is_symlink():
            raise CandidateStoreError(f"candidate store entry became a symlink: {path}")
        try:
            current = path.stat().st_mode
            os.chmod(
                path, current | stat.S_IWUSR | (stat.S_IXUSR if path.is_dir() else 0)
            )
        except FileNotFoundError:
            continue
    current = root.stat().st_mode
    os.chmod(root, current | stat.S_IWUSR | stat.S_IXUSR)


def _ensure_plain_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise CandidateStoreError(
            f"candidate store path is not a plain directory: {path}"
        )


def _path_exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _require_existing_plain_directory(path: Path, *, label: str) -> None:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        raise CandidateStoreError(f"{label} is missing: {path}") from None
    except OSError as exc:
        raise CandidateStoreError(f"{label} is unavailable: {path}") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise CandidateStoreError(f"{label} is not a plain directory: {path}")


def _require_plain_descendant(root: Path, path: Path) -> None:
    _require_beneath(root, path)
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise CandidateStoreError(
                f"candidate store path contains a symlink: {current}"
            )


def _require_beneath(root: Path, path: Path) -> None:
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise CandidateStoreError("candidate path escapes its store") from exc
