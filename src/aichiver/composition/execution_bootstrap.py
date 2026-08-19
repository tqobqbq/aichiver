"""Standalone execution construction with an explicit package bootstrap."""

from __future__ import annotations

from aichiver.application.execution.coordination.leadership import (
    CoordinatorLeadership,
)
from aichiver.composition.execution import (
    ProductionExecutionRuntime,
    compose_execution_runtime,
)
from aichiver.composition.package_bootstrap import build_execution_package_sources


def build_execution_runtime(
    *,
    coordinator_leadership: CoordinatorLeadership | None = None,
) -> ProductionExecutionRuntime:
    from aichiver.settings import execution_settings

    sources = build_execution_package_sources()
    return compose_execution_runtime(
        layout=sources.layout,
        current_packages=sources.current_packages,
        sweep_min_round_interval_seconds=(
            execution_settings().sweep_min_round_interval_seconds
        ),
        coordinator_leadership=coordinator_leadership,
    )


__all__ = ["build_execution_runtime"]
