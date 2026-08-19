from __future__ import annotations

from dataclasses import dataclass, field
from threading import Lock

from aichiver.composition.status import RuntimeStatus


@dataclass(slots=True)
class DisabledLearningRuntime:
    """Deterministic learning slot that never loads or mutates a model."""

    _lock: Lock = field(default_factory=Lock, init=False, repr=False)
    _prediction_calls: int = field(default=0, init=False, repr=False)
    _record_calls: int = field(default=0, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def predict(self, features: object) -> float | None:
        del features
        with self._lock:
            self._require_open()
            self._prediction_calls += 1
        return None

    def record(self, features: object, reward: float) -> None:
        del features, reward
        with self._lock:
            self._require_open()
            self._record_calls += 1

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

    def observation_snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "profile": "disabled-learning-runtime-v1",
                "disabled": True,
                "prediction_calls": self._prediction_calls,
                "record_calls": self._record_calls,
            }

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("learning runtime is closed")


def build_disabled_learning_runtime() -> DisabledLearningRuntime:
    return DisabledLearningRuntime()


__all__ = ["DisabledLearningRuntime", "build_disabled_learning_runtime"]
