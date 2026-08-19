"""Stable failures exposed by the Site-AI console facade."""

from __future__ import annotations


class ConsoleError(RuntimeError):
    """Base class for failures callers may map without knowing implementation."""


class ConsoleNotFound(ConsoleError):
    pass


class ConsoleConflict(ConsoleError):
    pass


class ConsoleInvalidRequest(ConsoleError):
    pass


class ConsoleSnapshotUnavailable(ConsoleError):
    def __init__(self, kind: str) -> None:
        if not kind:
            raise ValueError("snapshot kind must not be empty")
        self.kind = kind
        super().__init__(f"{kind} snapshot is unavailable or inconsistent")


__all__ = [
    "ConsoleConflict",
    "ConsoleError",
    "ConsoleInvalidRequest",
    "ConsoleNotFound",
    "ConsoleSnapshotUnavailable",
]
