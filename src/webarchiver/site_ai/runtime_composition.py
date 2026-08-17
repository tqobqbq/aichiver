"""Single production composition root for Site-AI and routed crawling."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from sqlalchemy.orm import Session

from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.crawl_plans import PlanRunner
from webarchiver.application.frontier import FrontierRunner
from webarchiver.db.models import ApexDomain, FullDomain, GetUrl
from webarchiver.paths import DEFAULT_PROJECT_ROOT
from webarchiver.db.session import bind_data_transaction_fence
from webarchiver.route_packages.execution_context import (
    ExecutionScopeRequired,
    bind_execution_scope,
    current_execution_scope,
)
from webarchiver.route_packages.postgres_gates import GateBackendError
from webarchiver.route_packages.gates import DataTransactionFence
from webarchiver.site_ai.agent_workflow_adapter import (
    AgentWorkflowGenerator,
    TargetCatalogLimits,
)
from webarchiver.site_ai.candidate_store import CandidateStore
from webarchiver.site_ai.console_service import SiteAiConsoleService
from webarchiver.site_ai.delete_workflow import (
    DeleteDrainUnavailable,
    GatePackageDrainer,
    PackageDeleteCoordinator,
    ReleaseSnapshotVerifier,
    StoredPackageDeleteAssets,
)
from webarchiver.site_ai.db_broker import (
    BrokerLimitExceeded,
    SqlPolicyError,
    TransactionNotCommittable,
)
from webarchiver.site_ai.errors import SiteAiPlatformExecutionError
from webarchiver.site_ai.helper_rpc import HelperLimitExceeded, HelperSettlementError
from webarchiver.site_ai.invocation_supervisor import InvocationFailed
from webarchiver.site_ai.lifecycle_contract import LifecycleContractError
from webarchiver.site_ai.lifecycle_executor import (
    ValidationPlanEvidenceMissing,
    ValidationTargetEvidenceMissing,
)
from webarchiver.site_ai.limits import LifecycleLimits
from webarchiver.site_ai.package_execution import ProductionPackageExecution
from webarchiver.site_ai.package_layout import PackageLayout
from webarchiver.site_ai.package_releases import PackageReleaseStore
from webarchiver.site_ai.package_repository import PackageRepository
from webarchiver.site_ai.production_workflow import (
    PostgresWorkflowStore,
    ProductionWorkflowConfigurationError,
)
from webarchiver.site_ai.review_assets import ApprovedKnowledgeSnapshot
from webarchiver.site_ai.workflow_runner import (
    ActivationRuntime,
    ValidationRuntime,
    WorkflowReconciler,
    WorkflowRunner,
)
from webarchiver.url_identity import reconstruct_persisted_url

SessionFactory = Callable[[], Session]
SessionScope = Callable[[], AbstractContextManager[Session]]
LimitsProvider = Callable[[], LifecycleLimits | Mapping[str, object]]


def _validation_target_urls(
    session_scope: SessionScope,
    apex_domain_id: int,
) -> tuple[str, ...]:
    """Resolve a small, host-owned target set for the frozen validation pass."""

    with session_scope() as db:
        rows = (
            db.query(GetUrl, FullDomain, ApexDomain)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(
                FullDomain.apex_domain_id == int(apex_domain_id),
            )
            .order_by(GetUrl.id.asc())
            .limit(10)
            .all()
        )
    return tuple(
        reconstruct_persisted_url(
            apex_hostname=str(apex.apex_hostname),
            subdomain=full_domain.subdomain,
            is_https=bool(url.is_https),
            path=str(url.path),
        )
        for url, full_domain, apex in rows
    )


@dataclass(frozen=True, slots=True)
class ProductionSiteAiRuntime:
    """Every consumer of package code shares these exact boundary objects."""

    layout: PackageLayout
    repository: PackageRepository
    releases: PackageReleaseStore
    candidates: CandidateStore
    execution: ProductionPackageExecution
    validation: ValidationRuntime
    activation: ActivationRuntime
    runner: WorkflowRunner
    delete_coordinator: PackageDeleteCoordinator
    reconciler: WorkflowReconciler
    frontier_runner: FrontierRunner
    plan_runner: PlanRunner
    archive_service: ArchiveService
    console_service: SiteAiConsoleService
    session_scope: SessionScope


class ProductionPackageDrainer:
    """Drain package frames under the global-before-package lock order."""

    def __init__(
        self,
        execution: ProductionPackageExecution,
        *,
        timeout: float | None,
    ) -> None:
        self.execution = execution
        self.packages = GatePackageDrainer(
            execution.gate_backend,
            timeout=timeout,
            quarantine=execution.quarantine,
        )

    @contextmanager
    def drain(self, package_ids: Sequence[int]) -> Iterator[None]:
        data_fence = DataTransactionFence.package_write(package_ids)
        with self.execution.execution_scope() as global_scope:
            if not global_scope.can_execute:
                raise DeleteDrainUnavailable("global execution did not drain reliably")
            with bind_execution_scope(global_scope):
                try:
                    with self.packages.drain(package_ids):
                        global_scope.assert_active()
                        with bind_data_transaction_fence(data_fence):
                            yield
                        global_scope.assert_active()
                except DeleteDrainUnavailable:
                    raise
                except BaseException as failure:
                    if _contains(failure, (GateBackendError,)):
                        global_scope.quarantine(failure)
                    raise


def compose_production_site_ai_runtime(
    *,
    execution: ProductionPackageExecution,
    session_factory: SessionFactory,
    layout: PackageLayout,
    repository: PackageRepository,
    releases: PackageReleaseStore,
    candidates: CandidateStore,
    global_limits: LimitsProvider,
    agent_run_root: str | Path,
    authoring_cgroup_root: str | Path,
    authoring_cleanup_seconds: float,
    owner: str,
    claim_ttl: timedelta,
    gate_timeout: float | None,
    reconcile_interval: float,
    catalog_limits: TargetCatalogLimits,
    repo_root: str | Path = DEFAULT_PROJECT_ROOT,
    agent_reference_root: str | Path | None = None,
    agent_reference_sha256: str | None = None,
    approved_knowledge_snapshot: ApprovedKnowledgeSnapshot | None = None,
) -> ProductionSiteAiRuntime:
    """Compose workflow, routing, plan execution, and API services once."""

    for label, dependency in (
        ("session_factory", session_factory),
        ("global_limits", global_limits),
    ):
        if not callable(dependency):
            raise TypeError(f"{label} must be callable")
    if execution.releases is not releases:
        raise ProductionWorkflowConfigurationError(
            "package execution and workflow must share one release store"
        )
    if releases.repository is not repository or repository.layout != layout:
        raise ProductionWorkflowConfigurationError(
            "package repository, releases, and layout must agree"
        )
    if candidates.root != layout.candidates:
        raise ProductionWorkflowConfigurationError(
            "candidate store and package layout must agree"
        )

    session_scope = _gated_session_scope(execution, session_factory)
    workflow_limits = _gated_limits_provider(execution, global_limits)
    generator = AgentWorkflowGenerator(
        session_scope=session_scope,
        repository=repository,
        releases=releases,
        global_limits=workflow_limits,
        selection_root=layout.state_root / "target-selection",
        run_root=agent_run_root,
        authoring_cgroup_root=authoring_cgroup_root,
        repo_root=repo_root,
        catalog_limits=catalog_limits,
        agent_reference_root=agent_reference_root,
        agent_reference_sha256=agent_reference_sha256,
        approved_knowledge_snapshot=approved_knowledge_snapshot,
    )
    validation = ValidationRuntime(
        global_limits=workflow_limits,
        gate_backend=execution.gate_backend,
        quarantine=execution.quarantine,
        context_factory=execution.context_factory,
        supervisor=execution.supervisor,
        store_factory=PostgresWorkflowStore,
        transaction_scope=execution.validation_transaction_scope,
        gate_timeout=gate_timeout,
        target_urls=lambda apex_id: _validation_target_urls(session_scope, apex_id),
        failure_policy=_validation_failure_policy,
    )
    activation = ActivationRuntime(
        gate_backend=execution.gate_backend,
        quarantine=execution.quarantine,
        context_factory=execution.context_factory,
        supervisor=execution.supervisor,
        store_factory=PostgresWorkflowStore,
        transaction_scope=execution.activation_transaction_scope,
        gate_timeout=gate_timeout,
        failure_policy=_prepare_failure_policy,
    )
    runner = WorkflowRunner(
        session_scope=session_scope,
        candidate_store=candidates,
        repository=repository,
        release_store=releases,
        generator=generator,
        validation=validation,
        activation=activation,
        owner=owner,
        claim_ttl=claim_ttl,
    )
    delete_coordinator = PackageDeleteCoordinator(
        session_scope,
        drainer=ProductionPackageDrainer(
            execution,
            timeout=gate_timeout,
        ),
        snapshots=ReleaseSnapshotVerifier(releases),
        assets=StoredPackageDeleteAssets(
            repository=repository,
            releases=releases,
            candidates=candidates,
            authoring_cgroup_root=authoring_cgroup_root,
            authoring_cleanup_seconds=authoring_cleanup_seconds,
            authoring_cleanup_failed=execution.quarantine.poison,
        ),
    )
    reconciler = WorkflowReconciler(
        runner,
        deletion_reconciler=delete_coordinator,
        maintenance=repository.maybe_maintain,
        interval_seconds=reconcile_interval,
    )
    frontier_runner = FrontierRunner(package_execution=execution)
    plan_runner = PlanRunner(package_execution=execution)
    archive_service = ArchiveService(frontier_runner=frontier_runner)
    console_service = SiteAiConsoleService(
        layout=layout,
        repository=repository,
        releases=releases,
        candidates=candidates,
        command_provider=lambda: runner,
    )
    return ProductionSiteAiRuntime(
        layout=layout,
        repository=repository,
        releases=releases,
        candidates=candidates,
        execution=execution,
        validation=validation,
        activation=activation,
        runner=runner,
        delete_coordinator=delete_coordinator,
        reconciler=reconciler,
        frontier_runner=frontier_runner,
        plan_runner=plan_runner,
        archive_service=archive_service,
        console_service=console_service,
        session_scope=session_scope,
    )


def build_production_site_ai_runtime(
    *,
    agent_reference_root: str | Path | None = None,
    agent_reference_sha256: str | None = None,
    approved_knowledge_snapshot: ApprovedKnowledgeSnapshot | None = None,
) -> ProductionSiteAiRuntime:
    """Build the production boundary from active environment settings.

    The concrete connection/helper layer is imported lazily so API module
    import remains side-effect free.
    """

    from webarchiver.site_ai.runtime_dependencies import (
        build_production_runtime_dependencies,
    )

    dependencies = build_production_runtime_dependencies()
    dependencies["agent_reference_root"] = agent_reference_root
    dependencies["agent_reference_sha256"] = agent_reference_sha256
    dependencies["approved_knowledge_snapshot"] = approved_knowledge_snapshot
    return compose_production_site_ai_runtime(**dependencies)


def _gated_session_scope(
    execution: ProductionPackageExecution,
    session_factory: SessionFactory,
) -> SessionScope:
    @contextmanager
    def scope() -> Iterator[Session]:
        with execution.execution_scope() as global_scope:
            if not global_scope.can_execute:
                raise ProductionWorkflowConfigurationError(
                    "project database execution gate is unavailable"
                )
            with bind_execution_scope(global_scope):
                # ProjectSession revalidates the bound lease before it can
                # allocate a physical connection and again before COMMIT.
                with session_factory() as session:
                    yield session

    return scope


def _gated_limits_provider(
    execution: ProductionPackageExecution,
    provider: LimitsProvider,
) -> LimitsProvider:
    """Give short workflow reads a gate without nesting an existing scope."""

    def read() -> LifecycleLimits | Mapping[str, object]:
        try:
            scope = current_execution_scope()
        except ExecutionScopeRequired:
            pass
        else:
            scope.assert_active()
            value = provider()
            scope.assert_active()
            return value

        with execution.execution_scope() as global_scope:
            if not global_scope.can_execute:
                raise ProductionWorkflowConfigurationError(
                    "Site-AI lifecycle limits are unavailable"
                )
            with bind_execution_scope(global_scope):
                global_scope.assert_active()
                value = provider()
                global_scope.assert_active()
                return value

    return read


def _validation_failure_policy(error: BaseException) -> str:
    if _contains(error, (SiteAiPlatformExecutionError, GateBackendError)):
        return "retry"
    if _contains_transient_invocation_failure(error):
        return "retry"
    if _contains(
        error,
        (
            LifecycleContractError,
            ValidationPlanEvidenceMissing,
            ValidationTargetEvidenceMissing,
            InvocationFailed,
            SqlPolicyError,
            BrokerLimitExceeded,
            HelperLimitExceeded,
            HelperSettlementError,
            TransactionNotCommittable,
        ),
    ):
        return "revise"
    return "retry"


def _prepare_failure_policy(error: BaseException) -> str:
    if _contains(error, (SiteAiPlatformExecutionError, GateBackendError)):
        return "retry"
    if _contains(
        error,
        (
            InvocationFailed,
            SqlPolicyError,
            BrokerLimitExceeded,
            HelperLimitExceeded,
            HelperSettlementError,
            TransactionNotCommittable,
        ),
    ):
        return "revise"
    return "retry"


_TRANSIENT_INVOCATION_FAILURE_MARKERS = (
    ": timeout: HTTP helper timed out",
    ": network_error: HTTP helper failed",
    ": http_failed: HTTP helper failed",
)


def _contains_transient_invocation_failure(error: BaseException) -> bool:
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, InvocationFailed):
            message = str(current)
            if any(
                marker in message for marker in _TRANSIENT_INVOCATION_FAILURE_MARKERS
            ):
                return True
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)
    return False


def _contains(
    failure: BaseException,
    expected: tuple[type[BaseException], ...],
) -> bool:
    pending = [failure]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, expected):
            return True
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)
    return False


__all__ = [
    "ProductionPackageDrainer",
    "ProductionSiteAiRuntime",
    "build_production_site_ai_runtime",
    "compose_production_site_ai_runtime",
]
