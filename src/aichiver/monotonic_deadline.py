"""Plane-neutral validation and lock helpers for monotonic deadlines."""

from __future__ import annotations

import math
import time
from typing import Protocol


class _TimedLock(Protocol):
    def acquire(
        self,
        blocking: bool = True,
        timeout: float = -1,
    ) -> bool: ...


def optional_monotonic_deadline(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("deadline must be monotonic numeric time or None")
    deadline = float(value)
    if not math.isfinite(deadline):
        raise ValueError("deadline must be finite")
    return deadline


def acquire_before_deadline(
    lock: _TimedLock,
    deadline: float | None,
) -> bool:
    if deadline is None:
        return lock.acquire()
    remaining = deadline - time.monotonic()
    return remaining > 0.0 and lock.acquire(timeout=remaining)


def deadline_expired(deadline: float | None) -> bool:
    return deadline is not None and time.monotonic() >= deadline


__all__ = [
    "acquire_before_deadline",
    "deadline_expired",
    "optional_monotonic_deadline",
]
