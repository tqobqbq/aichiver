"""Production composition for immutable, admitted Site-AI execution frames."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
import hashlib
import json
import time
from uuid import uuid4

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, SiteAiPackage
from webarchiver.route_packages.gates import (
    DataTransactionFence,
    ExecutionGateQuarantine,
)
from webarchiver.route_packages.postgres_gates import PostgresAdvisoryGateBackend
from webarchiver.route_packages.routing import (
    ExecutionGateController,
    GlobalExecutionScope,
    RouteAdmission,
    RouteAdmissionController,
    RouteState,
)
from webarchiver.site_ai.db_broker import ExecutionBoundaryUnknown
from webarchiver.site_ai.db_broker_resources import (
    CgroupInvocationResourceRoot,
    bind_invocation_resources,
)
from webarchiver.site_ai.db_broker_transaction import (
    BrokeredTransaction,
    PsycopgConnectionSpec,
)
from webarchiver.site_ai.errors import SiteAiPlatformExecutionError
from webarchiver.site_ai.invocation_supervisor import (
    BrokerInvocationContextFactory,
    LinuxInvocationSupervisor,
    LinuxIsolationConfig,
)
from webarchiver.site_ai.workflow_state import PACKAGE_ACTIVE, PACKAGE_UPDATING
from webarchiver.site_ai.helper_rpc import (
    PlanInvocationBudget,
    TransactionHelperFactory,
)
from webarchiver.site_ai.lifecycle_contract import (
    LifecycleContractError,
    ResolvedPackageContract,
    validate_package_contract,
)
from webarchiver.site_ai.limits import LifecycleLimits
from webarchiver.site_ai.package_releases import (
    PackageReleaseError,
    PackageReleaseReadError,
    PackageReleaseStore,
    RuntimePointerConflict,
    RuntimeSnapshot,
)
from webarchiver.site_ai.package_repository import PackageRepositoryError
from webarchiver.site_ai.package_tree import (
    PackageTree,
    PackageTreeChanged,
    PackageTreeError,
)
from webarchiver.site_ai.router_runtime import (
    RouterContextFactory,
    RouterExecutionResult,
    RouterExecutor,
    RouterSettlement,
    RouterTransactionScope,
)


class PackageExecutionConfigurationError(SiteAiPlatformExecutionError):
    """Production execution dependencies do not satisfy the hard boundary."""


class RuntimeSnapshotUnavailable(PackageExecutionConfigurationError):
    """Stable storage proves that the active snapshot needs repair."""


class RuntimeSnapshotResolutionUnknown(SiteAiPlatformExecutionError):
    """The active snapshot could not be read with a reliable outcome."""


@dataclass(frozen=True, slots=True)
class ExecutableRuntimeSnapshot:
    runtime: RuntimeSnapshot
    contract: ResolvedPackageContract
    revision: str

    @property
    def package_id(self) -> int:
        return self.runtime.package_id


class ImmutableRuntimeResolver:
    """Reverify the accepted runtime export and freeze effective limits."""

    def __init__(
        self,
        releases: PackageReleaseStore,
        global_limits: Callable[[], LifecycleLimits | Mapping[str, object]],
    ) -> None:
        self._releases = releases
        self._global_limits = global_limits

    def __call__(self, package_id: int) -> ExecutableRuntimeSnapshot:
        try:
            runtime = self._releases.current(package_id)
        except (
            PackageReleaseReadError,
            RuntimePointerConflict,
            PackageRepositoryError,
        ):
            raise RuntimeSnapshotResolutionUnknown(
                "active runtime snapshot read is indeterminate"
            ) from None
        except (FileNotFoundError, PackageReleaseError):
            raise RuntimeSnapshotUnavailable(
                "active runtime snapshot is unavailable"
            ) from None
        except OSError:
            raise RuntimeSnapshotResolutionUnknown(
                "active runtime snapshot read is indeterminate"
            ) from None

        try:
            tree = PackageTree.capture(runtime.source)
        except PackageTreeChanged:
            raise RuntimeSnapshotResolutionUnknown(
                "active runtime snapshot changed while being read"
            ) from None
        except PackageTreeError as exc:
            error_type = (
                RuntimeSnapshotResolutionUnknown
                if _contains_nonmissing_os_error(exc)
                else RuntimeSnapshotUnavailable
            )
            raise error_type("active runtime snapshot cannot be used") from None
        except OSError:
            raise RuntimeSnapshotResolutionUnknown(
                "active runtime snapshot read is indeterminate"
            ) from None

        if tree.digest != runtime.digest:
            raise RuntimeSnapshotUnavailable(
                "active runtime snapshot digest is invalid"
            )
        try:
            contract = validate_package_contract(
                tree,
                global_limits=self._global_limits(),
            )
        except LifecycleContractError:
            raise RuntimeSnapshotUnavailable(
                "active runtime snapshot contract is invalid"
            ) from None
        if contract.digest != runtime.digest:
            raise RuntimeSnapshotUnavailable(
                "immutable runtime digest differs from its package contract"
            )
        revision_payload = json.dumps(
            contract.effective_limits.as_dict(),
            sort_keys=True,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("ascii")
        limits_digest = hashlib.sha256(revision_payload).hexdigest()
        return ExecutableRuntimeSnapshot(
            runtime=runtime,
            contract=contract,
            revision=f"{runtime.digest}:{limits_digest}",
        )


class SqlAlchemyRouteStateReader:
    """Read the complete routing state without treating pending as a target."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        runtime_resolver: ImmutableRuntimeResolver,
    ) -> None:
        self._session_factory = session_factory
        self._runtime_resolver = runtime_resolver

    def read(self, apex_id: int) -> RouteState[ExecutableRuntimeSnapshot]:
        with self._session_factory() as db:
            apex = db.get(ApexDomain, apex_id)
            if apex is None or apex.is_deleted:
                raise LookupError(f"apex does not exist: {apex_id}")
            package_id = int(apex.site_ai_package_id)
            pending_package_id = (
                None
                if apex.pending_site_ai_package_id is None
                else int(apex.pending_site_ai_package_id)
            )
            waiting = bool(apex.site_ai_package_waiting)
            package = db.get(SiteAiPackage, package_id)
            if package is None:
                raise LookupError(f"route package does not exist: {package_id}")
            if package.is_active is True:
                status = PACKAGE_ACTIVE
            elif package.is_active is False:
                status = PACKAGE_UPDATING
            else:
                raise RuntimeError("route package has an invalid active flag")

        snapshot: ExecutableRuntimeSnapshot | None = None
        revision: str | None = None
        if not waiting and pending_package_id is None and status == PACKAGE_ACTIVE:
            try:
                snapshot = self._runtime_resolver(package_id)
            except RuntimeSnapshotUnavailable:
                pass
            else:
                revision = snapshot.revision
        return RouteState(
            apex_id=apex_id,
            current_package_id=package_id,
            pending_package_id=pending_package_id,
            waiting=waiting,
            package_status=status,
            runtime_revision=revision,
            runtime_snapshot=snapshot,
        )


@dataclass(frozen=True, slots=True)
class ProductionPackageExecution:
    gate_backend: PostgresAdvisoryGateBackend
    quarantine: ExecutionGateQuarantine
    releases: PackageReleaseStore
    execution: ExecutionGateController
    admissions: RouteAdmissionController[ExecutableRuntimeSnapshot]
    runtime_resolver: ImmutableRuntimeResolver
    supervisor: LinuxInvocationSupervisor
    router: RouterExecutor
    runtime_transaction_scope: RouterTransactionScope
    validation_transaction_scope: Callable[
        [Mapping[str, object]],
        AbstractContextManager[BrokeredTransaction],
    ]
    activation_transaction_scope: Callable[
        [Mapping[str, object], int],
        AbstractContextManager[BrokeredTransaction],
    ]
    context_factory: RouterContextFactory

    def execution_scope(self) -> GlobalExecutionScope:
        """Hold the global shared gate around non-routing project DB work."""

        return self.execution.execution_scope()

    def execute_admitted(
        self,
        admission: RouteAdmission[ExecutableRuntimeSnapshot],
        request: Mapping[str, object],
        *,
        before_commit: RouterSettlement | None = None,
        on_plan_budget_exhausted: RouterSettlement | None = None,
        plan_budget: PlanInvocationBudget | None = None,
    ) -> RouterExecutionResult:
        if not isinstance(admission, RouteAdmission):
            raise TypeError("router execution requires a route admission")
        if not admission.should_run or admission.state is None:
            raise ValueError("router execution requires a runnable admission")
        _validate_plan_budget_disclosure(request, plan_budget)
        try:
            with admission.execution_frame():
                snapshot = admission.state.runtime_snapshot
                if not isinstance(snapshot, ExecutableRuntimeSnapshot):
                    raise PackageExecutionConfigurationError(
                        "route admission lacks an executable immutable snapshot"
                    )

                def guarded_settlement(transaction: object, value: object) -> None:
                    # A lost control connection releases its advisory lock. Recheck
                    # both leases immediately before any platform CAS and COMMIT.
                    admission.assert_active()
                    if before_commit is not None:
                        before_commit(transaction, value)
                    admission.assert_active()

                def guarded_budget_settlement(
                    transaction: object,
                    value: object,
                ) -> None:
                    admission.assert_active()
                    if on_plan_budget_exhausted is not None:
                        on_plan_budget_exhausted(transaction, value)
                    admission.assert_active()

                return self.router.execute(
                    package_id=snapshot.package_id,
                    contract=snapshot.contract,
                    request=request,
                    authorization=admission,
                    apex_domain_id=admission.state.apex_id,
                    before_commit=guarded_settlement,
                    on_plan_budget_exhausted=(
                        None
                        if on_plan_budget_exhausted is None
                        else guarded_budget_settlement
                    ),
                    plan_budget=plan_budget,
                )
        except BaseException as failure:
            if self.quarantine.poisoned or _exception_contains(
                failure,
                ExecutionBoundaryUnknown,
            ):
                try:
                    admission.quarantine(failure)
                except BaseException as quarantine_failure:
                    failure.add_note(
                        "route admission quarantine also failed: "
                        f"{quarantine_failure!r}"
                    )
            raise


def _validate_plan_budget_disclosure(
    request: Mapping[str, object],
    plan_budget: PlanInvocationBudget | None,
) -> None:
    """Pair a plan request with its separate, host-created budget authority."""

    is_plan = request.get("kind") == "plan"
    if is_plan != (plan_budget is not None):
        raise ValueError("plan requests require a host-owned invocation budget")
    if plan_budget is None:
        return
    if type(plan_budget) is not PlanInvocationBudget:
        raise TypeError("plan budget authority must be host-created")
    disclosure = request.get("budget")
    if not isinstance(disclosure, Mapping) or dict(disclosure) != plan_budget.as_dict():
        raise ValueError("plan request budget differs from its host authority")


def _exception_contains(
    failure: BaseException,
    expected: type[BaseException],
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


def _contains_nonmissing_os_error(error: BaseException) -> bool:
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, OSError) and not isinstance(
            current,
            FileNotFoundError,
        ):
            return True
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)
    return False


def build_production_package_execution(
    *,
    gate_backend: PostgresAdvisoryGateBackend,
    quarantine: ExecutionGateQuarantine,
    connection_spec: PsycopgConnectionSpec,
    backend_control_connect: Callable[[], object],
    session_factory: Callable[[], Session],
    releases: PackageReleaseStore,
    global_limits: Callable[[], LifecycleLimits | Mapping[str, object]],
    isolation: LinuxIsolationConfig,
    helper_factory: TransactionHelperFactory,
) -> ProductionPackageExecution:
    """Build the production chain or fail before accepting package work.

    ``gate_backend`` and ``quarantine`` are the process-wide instances already
    installed around startup DB access. The data credential is delivered only
    after the spawned broker has entered its dedicated cgroup.
    """

    if not isinstance(gate_backend, PostgresAdvisoryGateBackend):
        raise TypeError("gate_backend must be a PostgresAdvisoryGateBackend")
    if not isinstance(quarantine, ExecutionGateQuarantine):
        raise TypeError("quarantine must be an ExecutionGateQuarantine")
    if not isinstance(connection_spec, PsycopgConnectionSpec):
        raise TypeError("connection_spec must be a PsycopgConnectionSpec")
    for label, factory in (
        ("backend_control_connect", backend_control_connect),
        ("session_factory", session_factory),
        ("global_limits", global_limits),
        ("helper_factory", helper_factory),
    ):
        if not callable(factory):
            raise TypeError(f"{label} must be callable")

    runtime_resolver = ImmutableRuntimeResolver(releases, global_limits)
    reader = SqlAlchemyRouteStateReader(session_factory, runtime_resolver)
    admissions = RouteAdmissionController(
        backend=gate_backend,
        reader=reader,
        quarantine=quarantine,
    )
    execution = ExecutionGateController(
        gate_backend,
        quarantine=quarantine,
    )
    supervisor = LinuxInvocationSupervisor(
        isolation,
        helper_factory=helper_factory,
    )
    invocation_resources = CgroupInvocationResourceRoot(isolation.delegated_cgroup_root)
    context_factory = BrokerInvocationContextFactory()

    @contextmanager
    def fenced_transaction_scope(
        limits: Mapping[str, object],
        fence: DataTransactionFence,
    ) -> Iterator[BrokeredTransaction]:
        wall = limits.get("wall_seconds")
        memory = limits.get("memory_bytes")
        pids = limits.get("pids")
        rpc = limits.get("rpc_bytes")
        if (
            isinstance(wall, bool)
            or not isinstance(wall, (int, float))
            or isinstance(memory, bool)
            or not isinstance(memory, int)
            or isinstance(pids, bool)
            or not isinstance(pids, int)
            or isinstance(rpc, bool)
            or not isinstance(rpc, int)
        ):
            raise PackageExecutionConfigurationError(
                "effective wall_seconds/memory_bytes/pids/rpc_bytes are invalid"
            )
        resources = invocation_resources.create(
            uuid4().hex,
            memory_bytes=memory,
            pids=pids,
        )
        failure: BaseException | None = None
        try:
            with bind_invocation_resources(resources):
                with BrokeredTransaction(
                    connection_spec,
                    data_transaction_fence=fence,
                    backend_control_connect=backend_control_connect,
                    resource_controller=resources.controller("db-"),
                    memory_bytes=memory,
                    pids=pids,
                    wall_seconds=float(wall),
                    cleanup_seconds=isolation.cleanup_seconds,
                    rpc_bytes=rpc,
                    maintenance_callback=quarantine.poison,
                ) as transaction:
                    yield transaction
        except BaseException as exc:
            failure = exc

        resource_failure: BaseException | None = None
        try:
            resources.close()
        except BaseException as exc:
            cleanup_failures: list[BaseException] = [exc]
            try:
                resources.kill()
                resources.wait_empty(
                    deadline=time.monotonic() + isolation.cleanup_seconds
                )
                resources.close()
            except BaseException as cleanup_exc:
                cleanup_failures.append(cleanup_exc)
            resource_failure = ExecutionBoundaryUnknown(
                "invocation aggregate cgroup cleanup failed"
            )
            resource_failure.__cause__ = (
                cleanup_failures[0]
                if len(cleanup_failures) == 1
                else BaseExceptionGroup(
                    "invocation aggregate cleanup failures",
                    cleanup_failures,
                )
            )
            try:
                quarantine.poison(resource_failure)
            except BaseException as quarantine_failure:
                resource_failure.add_note(
                    "aggregate cgroup quarantine also failed: "
                    f"{quarantine_failure!r}"
                )
        if failure is not None and resource_failure is not None:
            raise BaseExceptionGroup(
                "package transaction and aggregate cleanup failed",
                [failure, resource_failure],
            )
        if resource_failure is not None:
            raise resource_failure
        if failure is not None:
            raise failure.with_traceback(failure.__traceback__)

    @contextmanager
    def runtime_transaction_scope(
        limits: Mapping[str, object],
        package_id: int,
    ) -> Iterator[BrokeredTransaction]:
        with fenced_transaction_scope(
            limits,
            DataTransactionFence.router(package_id),
        ) as transaction:
            yield transaction

    @contextmanager
    def validation_transaction_scope(
        limits: Mapping[str, object],
    ) -> Iterator[BrokeredTransaction]:
        with fenced_transaction_scope(
            limits,
            DataTransactionFence.validation(),
        ) as transaction:
            yield transaction

    @contextmanager
    def activation_transaction_scope(
        limits: Mapping[str, object],
        package_id: int,
    ) -> Iterator[BrokeredTransaction]:
        with fenced_transaction_scope(
            limits,
            DataTransactionFence.activation(package_id),
        ) as transaction:
            yield transaction

    router = RouterExecutor(
        transaction_scope=runtime_transaction_scope,
        context_factory=context_factory,
        supervisor=supervisor,
    )
    return ProductionPackageExecution(
        gate_backend=gate_backend,
        quarantine=quarantine,
        releases=releases,
        execution=execution,
        admissions=admissions,
        runtime_resolver=runtime_resolver,
        supervisor=supervisor,
        router=router,
        runtime_transaction_scope=runtime_transaction_scope,
        validation_transaction_scope=validation_transaction_scope,
        activation_transaction_scope=activation_transaction_scope,
        context_factory=context_factory,
    )


__all__ = [
    "ExecutableRuntimeSnapshot",
    "ImmutableRuntimeResolver",
    "PackageExecutionConfigurationError",
    "ProductionPackageExecution",
    "RuntimeSnapshotResolutionUnknown",
    "RuntimeSnapshotUnavailable",
    "SqlAlchemyRouteStateReader",
    "build_production_package_execution",
]
