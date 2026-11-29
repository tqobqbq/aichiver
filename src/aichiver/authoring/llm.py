"""Host turn request, result, errors and capability context passed around migagent."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

from migagent import UPSTREAM_RETRYABLE, RunMetrics, SessionRef
from pydantic import BaseModel


class AuthoringProcessCancelled(RuntimeError):
    """An LLM turn was cancelled and its process tree has been reaped."""

    def __init__(self, message: str, *, metrics: RunMetrics | None = None) -> None:
        super().__init__(message)
        self.metrics = metrics


@dataclass(frozen=True, slots=True)
class LLMResult:
    value: BaseModel
    metrics: RunMetrics | None
    continuation: str | None = None
    run_id: str | None = None
    session_ref: SessionRef | None = None


class LLMError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        metrics: RunMetrics | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.metrics = metrics
        self._retryable = retryable

    @property
    def retryable(self) -> bool:
        if self._retryable is not None:
            return self._retryable
        return self.timed_out or (
            self.metrics is not None and self.metrics.failure_category in UPSTREAM_RETRYABLE
        )

    @property
    def timed_out(self) -> bool:
        return self.metrics is not None and self.metrics.timed_out


@dataclass(slots=True)
class AdapterContext:
    """Host capabilities bound to a single invocation."""

    environment: dict[str, str]
    authoring_cgroup_root: Path | None = None
    package_id: int | None = None
    on_event: Callable[[Mapping[str, object]], None] | None = None
    cancel_event: Event = field(default_factory=Event)
