from __future__ import annotations

from dataclasses import dataclass, field
from threading import Lock

from aichiver.composition.status import RuntimeStatus


@dataclass(slots=True)
class DisabledLearningRuntime:
    """Deterministic learning slot that never loads or mutates a model."""

    _lock: Lock = field(default_factory=Lock, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def status_snapshot(self) -> RuntimeStatus:
        with self._lock:
            closed = self._closed
        return RuntimeStatus(
            plane="learning",
            state="stopped" if closed else "ready",
            available=not closed,
            ready=False,
            disabled=True,
        )

    def close(self) -> None:
        with self._lock:
            self._closed = True


def build_disabled_learning_runtime() -> DisabledLearningRuntime:
    return DisabledLearningRuntime()


__all__ = ["DisabledLearningRuntime", "build_disabled_learning_runtime"]
