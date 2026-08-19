from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator


class DirectExecutionClosed(RuntimeError):
    pass


@dataclass(slots=True)
class DirectExecutionScope:
    """Cooperative request lifetime, not a database or package security gate."""

    _active: bool = True

    @property
    def can_execute(self) -> bool:
        return self._active

    @property
    def decision(self) -> None:
        return None

    @property
    def reason(self) -> None:
        return None

    def assert_active(self) -> None:
        if not self._active:
            raise DirectExecutionClosed("request execution scope is closed")

    def quarantine(self, _failure: BaseException | None = None) -> None:
        self._active = False

    def close(self) -> None:
        self._active = False


class DirectExecutionController:
    """Create ordinary cooperative scopes for host API/CLI calls."""

    @contextmanager
    def execution_scope(self) -> Iterator[DirectExecutionScope]:
        scope = DirectExecutionScope()
        try:
            yield scope
        finally:
            scope.close()


__all__ = [
    "DirectExecutionClosed",
    "DirectExecutionController",
    "DirectExecutionScope",
]
