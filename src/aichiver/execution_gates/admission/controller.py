"""Factories for global and route-selection execution scopes."""

from __future__ import annotations

from typing import Generic, TypeVar

from aichiver.execution_gates.admission.scope import GlobalExecutionScope
from aichiver.execution_gates.admission.selection import RouteSelectionScope
from aichiver.execution_gates.gates.contracts import GateBackend
from aichiver.execution_gates.gates.quarantine import ExecutionGateQuarantine
from aichiver.execution_gates.models import RouteStateReader


RuntimeSnapshotT_co = TypeVar("RuntimeSnapshotT_co", covariant=True)


class ExecutionGateController:
    """Create global shared scopes for non-routing project operations."""

    def __init__(
        self,
        backend: GateBackend,
        *,
        quarantine: ExecutionGateQuarantine,
    ) -> None:
        self._backend = backend
        self._quarantine = quarantine

    def execution_scope(self) -> GlobalExecutionScope:
        return GlobalExecutionScope(self._backend, self._quarantine)


class RouteAdmissionController(Generic[RuntimeSnapshotT_co]):
    """Create global-before-selection routing scopes with injected I/O."""

    def __init__(
        self,
        *,
        backend: GateBackend,
        reader: RouteStateReader[RuntimeSnapshotT_co],
        quarantine: ExecutionGateQuarantine,
    ) -> None:
        self._backend = backend
        self._reader = reader
        self._quarantine = quarantine

    def selection_scope(
        self,
        *,
        global_scope: GlobalExecutionScope | None = None,
    ) -> RouteSelectionScope[RuntimeSnapshotT_co]:
        return RouteSelectionScope(
            backend=self._backend,
            reader=self._reader,
            global_scope=global_scope,
            quarantine=self._quarantine,
        )


__all__ = ["ExecutionGateController", "RouteAdmissionController"]
