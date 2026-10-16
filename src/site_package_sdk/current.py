"""Facts about the package call being executed, read without a host round trip."""

from __future__ import annotations

from pathlib import Path
import time

from .rpc import current_call


def package_id() -> int:
    return current_call().package_id


def scratch() -> Path:
    """This call's temporary directory; the host deletes it after the call."""
    return current_call().scratch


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
