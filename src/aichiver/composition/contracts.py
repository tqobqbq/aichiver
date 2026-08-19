from __future__ import annotations

from typing import Protocol

from aichiver.composition.status import RuntimeStatus


class ExecutionRuntime(Protocol):
    """Accepted-package execution services, without governance mutation."""

    def execution_scope(self) -> object: ...

    @property
    def archive_service(self) -> object: ...

    @property
    def frontier_runner(self) -> object: ...

    @property
    def periodic_runner(self) -> object: ...

    @property
    def frontend_runtime(self) -> object: ...

    @property
    def package_render_service(self) -> object: ...

    def status_snapshot(self) -> RuntimeStatus: ...

    def close(self) -> None: ...


class LearningRuntime(Protocol):
    """Optional prediction/feedback service behind a degradable boundary."""

    def predict(self, features: object) -> float | None: ...

    def record(self, features: object, reward: float) -> None: ...

    def status_snapshot(self) -> RuntimeStatus: ...

    def close(self) -> None: ...


class GovernanceRuntime(Protocol):
    """Package source, workflow, review, activation, and deletion services."""

    @property
    def workflow(self) -> object: ...

    @property
    def console(self) -> object: ...

    def status_snapshot(self) -> RuntimeStatus: ...

    def close(self) -> None: ...


class AuthoringRuntime(Protocol):
    """Optional provider, agent, MCP, and generation services."""

    @property
    def generator(self) -> object | None: ...

    def preflight_snapshot(self) -> dict[str, object]: ...

    def status_snapshot(self) -> RuntimeStatus: ...

    def close(self) -> None: ...


__all__ = [
    "AuthoringRuntime",
    "ExecutionRuntime",
    "GovernanceRuntime",
    "LearningRuntime",
]
