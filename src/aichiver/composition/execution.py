from __future__ import annotations

from dataclasses import dataclass, field
from threading import RLock
from typing import Protocol

from aichiver.application.archive.service import ArchiveService
from aichiver.application.execution.coordination.leadership import CoordinatorLeadership
from aichiver.application.execution.periodic.runner import PeriodicTaskRunner
from aichiver.application.execution.frontier.runner import FrontierRunner
from aichiver.composition.coordinator_learning import CoordinatorLearningRuntime
from aichiver.composition.status import RuntimeStatus
from aichiver.db.direct_execution import DirectExecutionController
from aichiver.learning.discovery.policy import TopicLearningPolicy
from aichiver.learning.scheduling import (
    RoundThresholdController,
    ThresholdParameters,
    UrgencyParameters,
    UrlUrgencyState,
    fetch_urgency,
)
from aichiver.site_ai.extensions.frontier import (
    URGENCY_MAX,
    FrontierRoundStats,
    FrontierSweepPolicy,
    FrontierUrgencyFacts,
)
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


_EXECUTION_WORKER_TARGET = (
    "aichiver.composition.execution_worker_entrypoint:"
    "dispatch_execution_envelope"
)


class ExecutionAuxiliary(Protocol):
    """Coordinator resource whose lifetime is bounded by execution."""

    def close(self) -> None: ...


def build_execution_worker(
    *,
    learning_handler: CoordinatorLearningRuntime | None = None,
) -> TrustedPackageWorker:
    """Build a worker pinned to the accepted-package execution profile."""

    return TrustedPackageWorker(
        target=_EXECUTION_WORKER_TARGET,
        learning_handler=learning_handler,
    )


@dataclass(slots=True)
class ProductionExecutionRuntime:
    _execution_controller: DirectExecutionController
    frontier_runner: FrontierRunner
    periodic_runner: PeriodicTaskRunner
    frontend_runtime: FrontendRuntime
    package_render_service: PackageRenderService
    archive_service: ArchiveService
    learning_runtime: CoordinatorLearningRuntime | None = None
    _auxiliary_resources: tuple[ExecutionAuxiliary, ...] = ()
    _coordinator_leadership: CoordinatorLeadership | None = None
    _closed: bool = field(default=False, init=False, repr=False)
    _shutdown_started: bool = field(default=False, init=False, repr=False)
    _runner_closed: bool = field(default=False, init=False, repr=False)
    _archive_closed: bool = field(default=False, init=False, repr=False)
    _auxiliary_close_index: int = field(default=0, init=False, repr=False)
    _learning_closed: bool = field(default=False, init=False, repr=False)
    _leadership_closed: bool = field(default=False, init=False, repr=False)
    _shutdown_failure: BaseException | None = field(
        default=None,
        init=False,
        repr=False,
    )
    _close_lock: RLock = field(
        default_factory=RLock,
        init=False,
        repr=False,
    )

    def execution_scope(self):
        return self._execution_controller.execution_scope()

    def status_snapshot(self) -> RuntimeStatus:
        with self._close_lock:
            if self._closed:
                return RuntimeStatus(
                    plane="execution",
                    state="stopped",
                    available=False,
                    ready=False,
                )
            if self._shutdown_started:
                failure = self._shutdown_failure
                return RuntimeStatus(
                    plane="execution",
                    state="stopping",
                    available=False,
                    ready=False,
                    degraded=failure is not None,
                    error_kind=(
                        None if failure is None else type(failure).__name__
                    ),
                )
            return RuntimeStatus(
                plane="execution",
                state="ready",
                available=True,
                ready=True,
            )

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._shutdown_started = True
            if not self._runner_closed:
                try:
                    self.frontier_runner.close()
                except BaseException as failure:
                    self._shutdown_failure = failure
                    raise BaseExceptionGroup(
                        "execution runtime shutdown failed",
                        [failure],
                    )
                self._runner_closed = True

            if not self._archive_closed:
                try:
                    self.archive_service.close()
                except BaseException as failure:
                    self._shutdown_failure = failure
                    raise BaseExceptionGroup(
                        "execution runtime shutdown failed",
                        [failure],
                    )
                self._archive_closed = True

            while self._auxiliary_close_index < len(self._auxiliary_resources):
                resource = self._auxiliary_resources[self._auxiliary_close_index]
                try:
                    resource.close()
                except BaseException as failure:
                    self._shutdown_failure = failure
                    raise BaseExceptionGroup(
                        "execution runtime shutdown failed",
                        [failure],
                    )
                self._auxiliary_close_index += 1

            if not self._learning_closed:
                try:
                    if self.learning_runtime is not None:
                        self.learning_runtime.close()
                except BaseException as failure:
                    self._shutdown_failure = failure
                    raise BaseExceptionGroup(
                        "execution runtime shutdown failed",
                        [failure],
                    )
                self._learning_closed = True
            if not self._leadership_closed:
                try:
                    if self._coordinator_leadership is not None:
                        self._coordinator_leadership.close()
                except BaseException as failure:
                    self._shutdown_failure = failure
                    raise BaseExceptionGroup(
                        "execution runtime shutdown failed",
                        [failure],
                    )
                self._leadership_closed = True
            self._shutdown_failure = None
            self._closed = True


def compose_execution_runtime(
    *,
    layout: PackageLayout,
    current_packages: CurrentPackageSnapshots,
    sweep_min_round_interval_seconds: float,
    coordinator_leadership: CoordinatorLeadership | None = None,
    operation_worker: TrustedPackageWorker | None = None,
    frontend_repository: FrontendReleaseRepository | None = None,
    learning_runtime: CoordinatorLearningRuntime | None = None,
    auxiliary_resources: tuple[ExecutionAuxiliary, ...] = (),
) -> ProductionExecutionRuntime:
    if not isinstance(layout, PackageLayout):
        raise TypeError("layout must be PackageLayout")
    if type(current_packages) is not CurrentPackageSnapshots:
        raise TypeError("current_packages must be CurrentPackageSnapshots")
    if not isinstance(auxiliary_resources, tuple) or any(
        not callable(getattr(resource, "close", None))
        for resource in auxiliary_resources
    ):
        raise TypeError("auxiliary_resources must be a tuple of closeable resources")

    if learning_runtime is not None and type(
        learning_runtime
    ) is not CoordinatorLearningRuntime:
        raise TypeError("learning_runtime must be CoordinatorLearningRuntime or None")
    if operation_worker is None:
        worker = build_execution_worker(
            learning_handler=learning_runtime,
        )
    else:
        worker = operation_worker
        if worker.learning_handler is not learning_runtime:
            raise ValueError(
                "an injected worker must use the coordinator learning runtime"
            )
    policy = None if learning_runtime is None else learning_runtime.policy
    frontier_runner = FrontierRunner(
        operation_executor=worker,
        rollover_fence=hold_process_url_rollover_fence,
        leadership=coordinator_leadership,
        min_sweep_interval_seconds=sweep_min_round_interval_seconds,
        sweep_policy=_frontier_sweep_policy(policy),
        fast_feedback=learning_runtime,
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
        learning_runtime=learning_runtime,
        _auxiliary_resources=auxiliary_resources,
        _coordinator_leadership=coordinator_leadership,
    )


def _frontier_sweep_policy(
    policy: TopicLearningPolicy | None,
) -> FrontierSweepPolicy | None:
    """Adapt strict v2 into the execution-neutral scheduling port."""

    if type(policy) is not TopicLearningPolicy or not policy.mode.gates_sweep:
        return None
    sweep = policy.sweep
    if sweep.urgency_max != URGENCY_MAX:
        return None
    try:
        urgency_parameters = UrgencyParameters(
            urgency_max=URGENCY_MAX,
            interest_floor=sweep.interest_floor,
            uncertainty_weight=sweep.uncertainty_weight,
            base_interval_seconds=sweep.base_interval_seconds,
            completion_exponent=sweep.completion_exponent,
            urgency_scale=sweep.urgency_scale,
        )
        threshold_parameters = ThresholdParameters(
            threshold_min=sweep.threshold_min,
            urgency_max=URGENCY_MAX,
            target_fraction=sweep.target_fraction,
            adapt_rate=sweep.adapt_rate,
            deadband=sweep.deadband,
            min_change_factor=sweep.min_change_factor,
            max_change_factor=sweep.max_change_factor,
        )

        def urgency(facts: FrontierUrgencyFacts) -> int:
            return fetch_urgency(
                UrlUrgencyState(
                    score=facts.score,
                    uncertainty=facts.uncertainty,
                    processing_completed_count=facts.processing_completed_count,
                    last_processing_attempted_at=(
                        facts.last_processing_attempted_at
                    ),
                    last_fetch_attempted_at=facts.last_fetch_attempted_at,
                    sweep_started_at=facts.sweep_started_at,
                ),
                urgency_parameters,
            )

        def next_threshold(stats: FrontierRoundStats) -> int:
            return RoundThresholdController(
                threshold_round=stats.threshold_round,
                recovered_round=stats.recovered_round,
                considered_count=stats.considered_count,
                selected_count=stats.selected_count,
            ).next_threshold(threshold_parameters)

        return FrontierSweepPolicy(
            urgency_policy_version=policy.urgency_policy_version,
            threshold_initial=sweep.threshold_initial,
            threshold_min=sweep.threshold_min,
            fetch_urgency=urgency,
            next_threshold=next_threshold,
        )
    except (TypeError, ValueError, ArithmeticError):
        return None
__all__ = [
    "ExecutionAuxiliary",
    "ProductionExecutionRuntime",
    "build_execution_worker",
    "compose_execution_runtime",
]
