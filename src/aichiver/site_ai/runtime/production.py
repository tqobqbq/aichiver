"""Accepted-package production operation composition."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.orm import Session

from aichiver.db.session import DirectSessionLocal
from aichiver.page_reward import AuthoritativePageRewardResolver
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

    __slots__ = (
        "__page_reward_resolver",
        "__session_factory",
        "__url_blacklist",
        "current_packages",
    )

    def __init__(
        self,
        current_packages: CurrentPackageSnapshots,
        *,
        session_factory: SessionFactory = DirectSessionLocal,
        page_reward_resolver: AuthoritativePageRewardResolver | None = None,
        url_blacklist: object,
    ) -> None:
        if type(current_packages) is not CurrentPackageSnapshots:
            raise TypeError("current_packages must be CurrentPackageSnapshots")
        if not callable(session_factory):
            raise TypeError("session_factory must be callable")
        if page_reward_resolver is not None and not callable(
            getattr(
                page_reward_resolver,
                "resolve_authoritative_page_rewards",
                None,
            )
        ):
            raise TypeError("page_reward_resolver does not implement its port")
        if not callable(getattr(url_blacklist, "matches", None)):
            raise TypeError("url_blacklist must define matches()")
        self.current_packages = current_packages
        self.__session_factory = session_factory
        self.__page_reward_resolver = page_reward_resolver
        self.__url_blacklist = url_blacklist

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
            url_blacklist=self.__url_blacklist,
            page_reward_resolver=self.__page_reward_resolver,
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
