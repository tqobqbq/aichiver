"""Durable file and directory publication for host-owned trees."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path


def fsync_directory(path: str | os.PathLike[str]) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_replace_bytes(
    path: str | os.PathLike[str], payload: bytes, *, mode: int = 0o644
) -> None:
    """Write a synced temporary sibling, rename it over ``path``, sync the directory."""

    target = Path(path)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    fsync_directory(target.parent)


def publish_directory(staging: Path, target: Path) -> None:
    """Sync a complete staged tree, rename it into place, then sync the parent."""

    for directory, _names, files in os.walk(staging, topdown=False):
        for name in files:
            descriptor = os.open(os.path.join(directory, name), os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        fsync_directory(directory)
    os.rename(staging, target)
    fsync_directory(target.parent)


def remove_tree(path: Path) -> bool:
    """Remove a host-owned tree, including read-only exports; report whether it existed."""

    if not path.exists():
        return False
    for directory, _names, _files in os.walk(path):
        os.chmod(directory, 0o700)
    shutil.rmtree(path)
    return True


__all__ = ["atomic_replace_bytes", "fsync_directory", "publish_directory", "remove_tree"]
