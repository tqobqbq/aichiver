from __future__ import annotations

from dataclasses import dataclass, field

from aichiver.application.archive.service import ArchiveService
from aichiver.application.execution.coordination.leadership import CoordinatorLeadership
from aichiver.application.execution.periodic.runner import PeriodicTaskRunner
from aichiver.application.execution.frontier.runner import FrontierRunner
from aichiver.composition.status import RuntimeStatus
from aichiver.db.direct_execution import DirectExecutionController
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.runtime.frontend import (
    FrontendReleaseRepository,
    FrontendReleaseStorage,
    FrontendRuntime,
)
from aichiver.site_ai.runtime.render import PackageRenderService
from aichiver.site_ai.runtime.recovery import hold_process_url_rollover_fence
from aichiver.site_ai.runtime.snapshots import CurrentPackageSnapshots
from aichiver.site_ai.runtime.worker import TrustedPackageWorker


@dataclass(slots=True)
class ProductionExecutionRuntime:
    _execution_controller: DirectExecutionController
    frontier_runner: FrontierRunner
    periodic_runner: PeriodicTaskRunner
    frontend_runtime: FrontendRuntime
    package_render_service: PackageRenderService
    archive_service: ArchiveService
    _coordinator_leadership: CoordinatorLeadership | None = None
    _closed: bool = field(default=False, init=False, repr=False)

    def execution_scope(self):
        return self._execution_controller.execution_scope()

    def status_snapshot(self) -> RuntimeStatus:
        return RuntimeStatus(
            plane="execution",
            state="stopped" if self._closed else "ready",
            available=not self._closed,
            ready=not self._closed,
        )

    def close(self) -> None:
        if self._closed:
            return
        if self._coordinator_leadership is not None:
            self._coordinator_leadership.close()
        self._closed = True


def compose_execution_runtime(
    *,
    layout: PackageLayout,
    current_packages: CurrentPackageSnapshots,
    sweep_min_round_interval_seconds: float,
    coordinator_leadership: CoordinatorLeadership | None = None,
    operation_worker: TrustedPackageWorker | None = None,
    frontend_repository: FrontendReleaseRepository | None = None,
) -> ProductionExecutionRuntime:
    if not isinstance(layout, PackageLayout):
        raise TypeError("layout must be PackageLayout")
    if type(current_packages) is not CurrentPackageSnapshots:
        raise TypeError("current_packages must be CurrentPackageSnapshots")

    worker = (
        TrustedPackageWorker() if operation_worker is None else operation_worker
    )
    frontier_runner = FrontierRunner(
        operation_executor=worker,
        rollover_fence=hold_process_url_rollover_fence,
        leadership=coordinator_leadership,
        min_sweep_interval_seconds=sweep_min_round_interval_seconds,
    )
    periodic_runner = PeriodicTaskRunner(
        operation_executor=worker,
        leadership=coordinator_leadership,
    )
    frontend_repository = (
        FrontendReleaseRepository()
        if frontend_repository is None
        else frontend_repository
    )
    frontend_runtime = FrontendRuntime(
        releases=current_packages,
        storage=FrontendReleaseStorage(
            layout.state_root / "runtime" / "frontend" / "releases"
        ),
        repository=frontend_repository,
        worker=worker,
    )
    return ProductionExecutionRuntime(
        _execution_controller=DirectExecutionController(),
        frontier_runner=frontier_runner,
        periodic_runner=periodic_runner,
        frontend_runtime=frontend_runtime,
        package_render_service=PackageRenderService(worker),
        archive_service=ArchiveService(),
        _coordinator_leadership=coordinator_leadership,
    )

__all__ = [
    "ProductionExecutionRuntime",
    "compose_execution_runtime",
]
