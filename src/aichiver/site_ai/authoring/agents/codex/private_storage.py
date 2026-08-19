"""Atomic private-file materialization for the isolated Codex runtime."""

from __future__ import annotations

import os
from pathlib import Path


def atomic_private_write(path: Path, payload: bytes) -> None:
    pending = path.with_name(f".{path.name}.pending")
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = -1
    created = False
    try:
        descriptor = os.open(os.fspath(pending), flags, 0o600)
        created = True
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(pending, path)
        path.chmod(0o600)
    except Exception:
        if descriptor >= 0:
            os.close(descriptor)
        if created:
            pending.unlink(missing_ok=True)
        raise
