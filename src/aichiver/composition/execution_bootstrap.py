"""Standalone execution construction with an explicit package bootstrap."""

from __future__ import annotations

from aichiver.application.execution.coordination.leadership import (
    CoordinatorLeadership,
)
from aichiver.composition.coordinator_learning import CoordinatorLearningRuntime
from aichiver.composition.execution import (
    ExecutionAuxiliary,
    ProductionExecutionRuntime,
    compose_execution_runtime,
)
from aichiver.composition.package_bootstrap import build_execution_package_sources


def build_execution_runtime(
    *,
    coordinator_leadership: CoordinatorLeadership | None = None,
    learning_runtime: CoordinatorLearningRuntime | None = None,
    auxiliary_resources: tuple[ExecutionAuxiliary, ...] = (),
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
        learning_runtime=learning_runtime,
        auxiliary_resources=auxiliary_resources,
    )


__all__ = ["build_execution_runtime"]
