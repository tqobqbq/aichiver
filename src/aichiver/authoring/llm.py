"""Host exceptions and per-invocation capabilities for migagent."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

from migagent import RunMetrics


class AuthoringProcessCancelled(RuntimeError):
    """An LLM turn was cancelled and its process tree has been reaped."""

    def __init__(self, message: str, *, metrics: RunMetrics | None = None) -> None:
        super().__init__(message)
        self.metrics = metrics


class LLMError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        metrics: RunMetrics | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.metrics = metrics
        self.retryable = retryable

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
