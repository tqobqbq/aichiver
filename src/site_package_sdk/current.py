"""Facts about the package call being executed, read without a host round trip.

Values belong to the active host call. ``deadline()`` is ``time.monotonic()`` time.
``scratch()`` is temporary; ``resources()`` is the package's persistent mutable
directory, outside its source, whose concurrent writes, atomic replacement and
recovery the package owns.
"""

from __future__ import annotations

from pathlib import Path
import time

from .rpc import current_call


def package_id() -> int:
    return current_call().package_id


def scratch() -> Path:
    """This call's temporary directory, created on first use; the host deletes it after the call."""
    path = current_call().scratch
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def resources() -> Path:
    """The package's persistent writable directory, shared by all its calls."""
    return current_call().resources


def deadline() -> float | None:
    """The call's ``time.monotonic()`` deadline, or None when it has none."""
    return current_call().deadline


def remaining_seconds() -> float | None:
    value = current_call().deadline
    return None if value is None else max(0.0, value - time.monotonic())


__all__ = ["deadline", "package_id", "remaining_seconds", "resources", "scratch"]
