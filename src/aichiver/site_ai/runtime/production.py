"""Accepted-package production operation composition."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.orm import Session

from aichiver.db.session import DirectSessionLocal
from aichiver.site_ai.runtime.context.controls import PeriodicMutationOverlay
from aichiver.site_ai.runtime.context.urls import DirectUrls
from aichiver.site_ai.runtime.operation_graph import (
    SessionFactory,
    build_operation_service_graph,
)
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    FrontendActionOperation,
    OperationEnvelope,
    PeriodicOperation,
    ProcessUrlOperation,
    RenderOperation,
    ValidationOperation,
)
from aichiver.site_ai.runtime.protocol.services import OperationServices
from aichiver.site_ai.runtime.settlement.driver import (
    PostgresSettlementDriver,
    SettlementDriver,
)
from aichiver.site_ai.runtime.snapshots import (
    CurrentPackageSnapshots,
    ExecutionSnapshotResolver,
)


_EXECUTION_OPERATIONS = {
    ProcessUrlOperation,
    RenderOperation,
    PeriodicOperation,
    FrontendActionOperation,
}
_GOVERNANCE_OPERATIONS = {
    ValidationOperation,
    ActivationPrepareOperation,
}


class ProductionExecutionOperationRuntime:
    """Execution graph with only the accepted/current source read capability."""

    __slots__ = ("__session_factory", "current_packages")

    def __init__(
        self,
        current_packages: CurrentPackageSnapshots,
        *,
        session_factory: SessionFactory = DirectSessionLocal,
    ) -> None:
        if type(current_packages) is not CurrentPackageSnapshots:
            raise TypeError("current_packages must be CurrentPackageSnapshots")
        if not callable(session_factory):
            raise TypeError("session_factory must be callable")
        self.current_packages = current_packages
        self.__session_factory = session_factory

    def services(self, envelope: OperationEnvelope) -> OperationServices:
        if type(envelope) is not OperationEnvelope:
            raise TypeError("envelope must be OperationEnvelope")
        operation_type = type(envelope.request)
        if operation_type in _GOVERNANCE_OPERATIONS:
            raise TypeError("governance operation requires governance composition")
        if operation_type not in _EXECUTION_OPERATIONS:
            raise TypeError("unsupported execution operation")
        return build_operation_service_graph(
            envelope,
            current_packages=self.current_packages,
            session_factory=self.__session_factory,
            snapshot_resolver=lambda _session, frontend: (
                ExecutionSnapshotResolver(frontend)
            ),
            settlement_driver=self._settlement_driver,
        )

    def _settlement_driver(
        self,
        session: Session,
        urls: DirectUrls,
        periodic_overlay: Callable[[], PeriodicMutationOverlay | None],
    ) -> SettlementDriver:
        return PostgresSettlementDriver(
            session,
            urls=urls,
            session_factory=self.__session_factory,
            periodic_overlay=periodic_overlay,
        )


__all__ = [
    "ProductionExecutionOperationRuntime",
]
