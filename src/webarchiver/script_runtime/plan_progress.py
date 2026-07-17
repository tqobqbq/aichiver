"""Low-level cooperative progress hook for active plan execution.

This module deliberately has no application/database imports.  Script API and
network gateway code can report progress without creating an import cycle with
the process supervisor.
"""

from __future__ import annotations

import contextlib
import contextvars
from typing import Callable


ProgressCallback = Callable[[str], None]
_PROGRESS_CALLBACK: contextvars.ContextVar[ProgressCallback | None] = contextvars.ContextVar(
    "webarchiver_plan_progress_callback",
    default=None,
)


@contextlib.contextmanager
def bind_plan_progress(callback: ProgressCallback | None):
    token = _PROGRESS_CALLBACK.set(callback)
    try:
        yield callback
    finally:
        _PROGRESS_CALLBACK.reset(token)


def report_plan_progress(kind: str = "explicit") -> None:
    """Report a progress edge when a supervisor is bound; otherwise no-op."""

    callback = _PROGRESS_CALLBACK.get()
    if callback is None:
        return
    try:
        callback(str(kind or "progress")[:120])
    except Exception:
        # The supervisor may have timed out and closed its pipe while script
        # code is unwinding.  Progress reporting must never mask that failure.
        return


__all__ = ["ProgressCallback", "bind_plan_progress", "report_plan_progress"]
