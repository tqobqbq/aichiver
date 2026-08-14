"""Application-facing contract for an already-admitted package invocation."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Protocol

from webarchiver.route_packages.routing import (
    GlobalExecutionScope,
    RouteAdmission,
    RouteAdmissionController,
)
from webarchiver.site_ai.router_runtime import RouterExecutionResult
from webarchiver.site_ai.helper_rpc import PlanInvocationBudget


class AdmittedPackageExecution(Protocol):
    """Keep route admission and immutable execution in one composition object."""

    admissions: RouteAdmissionController[Any]

    def execution_scope(self) -> GlobalExecutionScope: ...

    def execute_admitted(
        self,
        admission: RouteAdmission[Any],
        request: Mapping[str, object],
        *,
        before_commit: Callable[[object, object], None] | None = None,
        on_plan_budget_exhausted: Callable[[object, object], None] | None = None,
        plan_budget: PlanInvocationBudget | None = None,
    ) -> RouterExecutionResult: ...


__all__ = ["AdmittedPackageExecution"]
