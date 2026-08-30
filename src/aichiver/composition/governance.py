from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
import math
from pathlib import Path
from time import monotonic

from aichiver.composition.package_inputs import PackageCompositionInputs
from aichiver.composition.status import RuntimeStatus, safe_error_kind
from aichiver.site_ai.console.service import SiteAiConsoleService
from aichiver.site_ai.authoring.feedback_redaction import (
    redact_model_visible_credential_assignment_values,
)
from aichiver.site_ai.authoring.process.resources import settle_package_authoring_cgroups
from aichiver.site_ai.runtime.frontend import (
    FrontendReleaseRepository,
    FrontendReleaseStorage,
)
from aichiver.site_ai.runtime.recovery import (
    activation_backend_terminated,
    validation_backend_terminated,
)
from aichiver.site_ai.runtime.worker import TrustedPackageWorker, WorkerExecutionError
from aichiver.site_ai.workflow.delete.assets import (
    CurrentRevisionVerifier,
    StoredPackageDeleteAssets,
)
from aichiver.site_ai.workflow.delete.coordinator import PackageDeleteCoordinator
from aichiver.site_ai.workflow.runner import (
    ActivationRuntime,
    GenerationDisposition,
    GenerationRequest,
    PackageGenerator,
    TargetDecision,
    ValidationRuntime,
    WorkflowReconciler,
    WorkflowRunner,
)
from aichiver.site_ai.workflow.state import JobSnapshot
from aichiver.site_ai.source.current import CurrentReleaseReader

_GOVERNANCE_WORKER_TARGET = (
    "aichiver.composition.governance_worker_entrypoint:"
    "dispatch_governance_envelope"
)


class PackageGenerationUnavailable(RuntimeError):
    """No authoring implementation is available for a generation step."""


@dataclass(frozen=True, slots=True)
class UnavailablePackageGenerator:
    reason: str = "Site-AI package generation is unavailable"

    def __post_init__(self) -> None:
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("unavailable generator reason must be non-empty text")

    def select_target(self, job: JobSnapshot) -> TargetDecision:
        del job
        raise PackageGenerationUnavailable(self.reason)

    def generate(self, request: GenerationRequest) -> GenerationDisposition:
        del request
        raise PackageGenerationUnavailable(self.reason)


@dataclass(frozen=True, slots=True)
class GovernanceConfig:
    owner: str
    claim_ttl: timedelta
    reconcile_interval_seconds: float
    authoring_cgroup_root: str | Path | None
    authoring_cleanup_seconds: float
    application_deployment_revision: str

    def __post_init__(self) -> None:
        revision = self.application_deployment_revision
        if (
            type(revision) is not str
            or not revision
            or revision != revision.strip()
            or len(revision.encode("utf-8")) > 128
        ):
            raise ValueError(
                "application_deployment_revision must be normalized non-empty "
                "text of at most 128 bytes"
            )


def build_governance_worker() -> TrustedPackageWorker:
    """Build a worker pinned to the governance operation profile."""

    return TrustedPackageWorker(target=_GOVERNANCE_WORKER_TARGET)


@dataclass(slots=True)
class ProductionGovernanceRuntime:
    workflow: WorkflowRunner
    console: SiteAiConsoleService
    delete_coordinator: PackageDeleteCoordinator
    reconciler: WorkflowReconciler
    _started: bool = field(default=False, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    async def start(self) -> None:
        if self._closed:
            raise RuntimeError("governance runtime is closed")
        if self._started:
            return
        try:
            report = await asyncio.to_thread(self.reconciler.reconcile_once)
        except Exception as error:
            self.reconciler.last_error = error
        else:
            self.reconciler.last_report = report
            self.reconciler.last_error = None
        self.reconciler.start()
        self._started = True

    async def stop(self) -> None:
        if self._closed:
            return
        await self.reconciler.stop()
        self._started = False
        self._closed = True

    def status_snapshot(self) -> RuntimeStatus:
        if self._closed:
            return RuntimeStatus(
                plane="governance",
                state="stopped",
                available=False,
                ready=False,
            )
        error = self.reconciler.last_error
        report = self.reconciler.last_report
        failures = () if report is None else tuple(report.failures)
        maintenance_error = (
            None if report is None else getattr(report, "maintenance_error", None)
        )
        degraded = error is not None or bool(failures) or maintenance_error is not None
        return RuntimeStatus(
            plane="governance",
            state="ready",
            available=True,
            ready=not degraded,
            degraded=degraded,
            error_kind=safe_error_kind(error or maintenance_error),
        )

    def close(self) -> None:
        if self._closed:
            return
        task = getattr(self.reconciler, "_task", None)
        if self._started or (task is not None and not task.done()):
            raise RuntimeError("stop the governance runtime before closing it")
        self._closed = True


def compose_governance_runtime(
    *,
    inputs: PackageCompositionInputs,
    operation_worker: object,
    config: GovernanceConfig,
    generator: PackageGenerator | None = None,
    frontend_repository: FrontendReleaseRepository | None = None,
) -> ProductionGovernanceRuntime:
    if not isinstance(inputs, PackageCompositionInputs):
        raise TypeError("inputs must be PackageCompositionInputs")
    if not callable(getattr(operation_worker, "execute", None)):
        raise TypeError("operation_worker must define execute(envelope)")
    if not isinstance(config, GovernanceConfig):
        raise TypeError("config must be GovernanceConfig")
    package_generator = (
        UnavailablePackageGenerator() if generator is None else generator
    )
    if not callable(getattr(package_generator, "select_target", None)) or not callable(
        getattr(package_generator, "generate", None)
    ):
        raise TypeError("generator must implement PackageGenerator")
    if (
        isinstance(config.authoring_cleanup_seconds, bool)
        or not isinstance(config.authoring_cleanup_seconds, (int, float))
        or not math.isfinite(float(config.authoring_cleanup_seconds))
        or config.authoring_cleanup_seconds <= 0
    ):
        raise ValueError("authoring cleanup seconds must be positive")

    def settle_authoring(package_id: int) -> None:
        root = config.authoring_cgroup_root
        if root is None:
            return
        settle_package_authoring_cgroups(
            root,
            package_id,
            deadline=monotonic() + float(config.authoring_cleanup_seconds),
        )

    validation = ValidationRuntime(
        operation_executor=operation_worker,
        backend_probe=validation_backend_terminated,
        failure_policy=_validation_failure_policy,
    )
    activation = ActivationRuntime(
        operation_executor=operation_worker,
        backend_probe=activation_backend_terminated,
        failure_policy=_activation_failure_policy,
    )
    frontend_storage = FrontendReleaseStorage(
        inputs.layout.state_root / "runtime" / "frontend" / "releases"
    )
    workflow = WorkflowRunner(
        session_scope=inputs.session_scope,
        workspaces=inputs.workspaces,
        repository=inputs.repository,
        exports=inputs.exports,
        frontend_storage=frontend_storage,
        generator=package_generator,
        validation=validation,
        activation=activation,
        knowledge_proposals=inputs.knowledge_proposals,
        feedback_credential_redactor=(
            redact_model_visible_credential_assignment_values
        ),
        owner=config.owner,
        claim_ttl=config.claim_ttl,
    )
    delete_coordinator = PackageDeleteCoordinator(
        inputs.session_scope,
        revisions=CurrentRevisionVerifier(
            CurrentReleaseReader(
                inputs.layout,
                inputs.exports,
                inputs.session_factory,
                application_deployment_revision=(
                    config.application_deployment_revision
                ),
            )
        ),
        assets=StoredPackageDeleteAssets(
            repository=inputs.repository,
            exports=inputs.exports,
            frontend_storage=frontend_storage,
            workspaces=inputs.workspaces,
            knowledge_proposals=inputs.knowledge_proposals,
            authoring_cleanup=settle_authoring,
        ),
    )
    frontend_repository = (
        FrontendReleaseRepository()
        if frontend_repository is None
        else frontend_repository
    )

    def maintain() -> dict[str, object]:
        repository_result = inputs.repository.maybe_maintain()
        with inputs.session_scope() as session:
            pruned_frontend_revisions = frontend_repository.prune_expired(session)
            session.commit()
        return {
            "package_repository": repository_result,
            "pruned_frontend_revisions": pruned_frontend_revisions,
        }

    reconciler = WorkflowReconciler(
        workflow,
        deletion_reconciler=delete_coordinator,
        maintenance=maintain,
        interval_seconds=config.reconcile_interval_seconds,
    )
    console = SiteAiConsoleService(
        layout=inputs.layout,
        repository=inputs.repository,
        exports=inputs.exports,
        knowledge_proposals=inputs.knowledge_proposals,
        command_provider=lambda: workflow,
    )
    return ProductionGovernanceRuntime(
        workflow=workflow,
        console=console,
        delete_coordinator=delete_coordinator,
        reconciler=reconciler,
    )


def build_governance_runtime(
    *,
    inputs: PackageCompositionInputs,
    operation_worker: object,
    generator: PackageGenerator | None = None,
    frontend_repository: FrontendReleaseRepository | None = None,
) -> ProductionGovernanceRuntime:
    from aichiver.settings import authoring_settings, execution_settings

    settings = authoring_settings()
    return compose_governance_runtime(
        inputs=inputs,
        operation_worker=operation_worker,
        generator=generator,
        frontend_repository=frontend_repository,
        config=GovernanceConfig(
            owner=settings.site_ai_worker_owner,
            claim_ttl=timedelta(
                seconds=settings.site_ai_workflow_claim_ttl_seconds
            ),
            reconcile_interval_seconds=(
                settings.site_ai_workflow_reconcile_interval_seconds
            ),
            authoring_cgroup_root=settings.site_ai_authoring_cgroup_root,
            authoring_cleanup_seconds=(
                settings.site_ai_authoring_cleanup_seconds
            ),
            application_deployment_revision=(
                execution_settings().application_deployment_revision
            ),
        ),
    )


def _validation_failure_policy(error: BaseException) -> str:
    if isinstance(error, WorkerExecutionError):
        return (
            "revise"
            if error.error_kind
            in {
                "LifecycleContractError",
                "PackageContractError",
                "PackageReturnContractError",
            }
            else "retry"
        )
    return "retry"


def _activation_failure_policy(error: BaseException) -> str:
    if isinstance(error, WorkerExecutionError) and error.error_kind in {
        "PackageContractError",
        "PackageReturnContractError",
        "LifecycleContractError",
    }:
        return "revise"
    return "retry"


__all__ = [
    "GovernanceConfig",
    "PackageGenerationUnavailable",
    "ProductionGovernanceRuntime",
    "UnavailablePackageGenerator",
    "build_governance_worker",
    "build_governance_runtime",
    "compose_governance_runtime",
]
