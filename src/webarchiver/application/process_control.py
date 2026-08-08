"""Small process-group termination primitive shared by supervisors."""

from __future__ import annotations

import contextlib
import os
import signal
import time


def _signal_process_group(process: object, sig: int, *, pgid: int | None = None) -> int | None:
    pid = int(getattr(process, "pid", 0) or 0)
    if pid <= 0:
        return None
    if os.name != "posix":  # pragma: no cover - production is POSIX
        try:
            action = (
                getattr(process, "terminate")
                if sig == signal.SIGTERM
                else getattr(process, "kill", getattr(process, "terminate"))
            )
            action()
        except (OSError, ProcessLookupError):
            pass
        return None
    target = pgid
    try:
        if target is None:
            observed = os.getpgid(pid)
            target = observed if observed == pid else None
    except (OSError, ProcessLookupError):
        target = None
    try:
        os.killpg(target, sig) if target is not None else os.kill(pid, sig)
    except (OSError, ProcessLookupError):
        pass
    return target


def _process_group_exists(pgid: int) -> bool:
    try:
        os.killpg(int(pgid), 0)
    except ProcessLookupError:
        return False
    except (OSError, PermissionError):
        return True
    return True


def terminate_process_group(process: object, *, grace_seconds: float) -> bool:
    """Terminate a child-owned process group and reap its leader."""

    is_alive = getattr(process, "is_alive")
    join = getattr(process, "join")
    if is_alive():
        pgid = _signal_process_group(process, signal.SIGTERM)
        deadline = time.monotonic() + max(0.0, float(grace_seconds))
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            join(timeout=min(0.05, max(0.0, remaining)))
            if pgid is not None:
                if not _process_group_exists(pgid):
                    break
            elif not is_alive():
                break
        if pgid is not None and _process_group_exists(pgid):
            _signal_process_group(process, signal.SIGKILL, pgid=pgid)
        elif is_alive():
            _signal_process_group(process, signal.SIGKILL)
    join(timeout=max(1.0, float(grace_seconds) + 1.0))
    if is_alive():
        with contextlib.suppress(Exception):
            getattr(process, "terminate")()
        join(timeout=1.0)
    return not is_alive()


__all__ = ["terminate_process_group"]
