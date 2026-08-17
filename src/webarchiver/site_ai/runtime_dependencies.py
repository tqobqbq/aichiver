"""Concrete dependencies for the one production Site-AI runtime.

Construction deliberately starts with the PostgreSQL execution gate.  The
database overlay is read through that same gate before any package store,
runner, helper, browser, or cgroup boundary is created.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
import math
import os
from pathlib import Path
import re
import shutil
import time
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from webarchiver.application.runtime_settings import (
    apply_runtime_overrides,
    clear_overlay_cache,
)
from webarchiver.db.bootstrap import (
    ArtifactBootstrapStorage,
    require_empty_artifact,
)
from webarchiver.db.model_site_ai import ApexDomain, ProxyEndpoint
from webarchiver.db.enums import ProxyHealth
from webarchiver.db.session import (
    SessionLocal,
    bind_data_transaction_fence,
    engine,
)
from webarchiver.db.postgres_target import canonical_postgres_target
from webarchiver.paths import DEFAULT_PROJECT_ROOT
from webarchiver.route_packages.execution_context import bind_execution_scope
from webarchiver.route_packages.gates import (
    DataTransactionFence,
    ExecutionGateQuarantine,
    GateLease,
)
from webarchiver.route_packages.postgres_gates import (
    ControlPlaneRolePolicy,
    PostgresAdvisoryGateBackend,
    acquire_dbapi_data_transaction_fence,
)
from webarchiver.route_packages.routing import ExecutionGateController
from webarchiver.settings import Settings, get_settings
from webarchiver.site_ai.agent_workflow_adapter import TargetCatalogLimits
from webarchiver.site_ai.authoring_process_resources import (
    AuthoringProcessResourceError,
    authoring_cgroup_package_id,
    is_runtime_invocation_cgroup_name,
    settle_all_authoring_cgroups,
)
from webarchiver.site_ai.candidate_store import CandidateStore
from webarchiver.site_ai.db_broker_transaction import PsycopgConnectionSpec
from webarchiver.site_ai.invocation_supervisor import (
    InvocationStartupUnavailable,
    LinuxIsolationConfig,
)
from webarchiver.site_ai.lifecycle_executor import validate_lifecycle
from webarchiver.site_ai.http_worker import CgroupHttpTransportFactory
from webarchiver.site_ai.limits import (
    LifecycleLimits,
    LimitConfigurationError,
    global_lifecycle_limits,
)
from webarchiver.site_ai.package_execution import (
    ProductionPackageExecution,
    build_production_package_execution,
)
from webarchiver.site_ai.package_layout import default_package_layout
from webarchiver.site_ai.package_releases import PackageReleaseStore
from webarchiver.site_ai.package_repository import PackageRepository
from webarchiver.site_ai.platform_helpers import ProductionHelperFactory
from webarchiver.site_ai.playwright_browser import PlaywrightBrowserFactory
from webarchiver.site_ai.runtime_limits import DatabaseLifecycleLimitsProvider
from webarchiver.site_ai.transaction_helper_store import (
    build_transaction_helper_store,
)
from webarchiver.storage.local_backend import LocalArtifactStorage

SessionFactory = Callable[..., Session]
PhysicalConnectionFactory = Callable[[], object]
ArtifactBootstrapStorageFactory = Callable[[], ArtifactBootstrapStorage]


class ProductionRuntimeDependencyError(RuntimeError):
    """The promised production boundary could not be constructed."""


class ProductionRuntimeLimitsInvalid(ProductionRuntimeDependencyError):
    """Persisted Site-AI lifecycle defaults are present but invalid."""


class ProductionRuntimeQuarantined(ProductionRuntimeDependencyError):
    """Startup lost proof of cleanup and must retain its poisoned boundary."""

    def __init__(self, quarantine: ExecutionGateQuarantine) -> None:
        super().__init__("Site-AI startup cleanup is uncertain; restart is required")
        self.quarantine = quarantine


def build_production_runtime_dependencies() -> dict[str, Any]:
    """Build arguments for :func:`compose_production_site_ai_runtime`.

    There is no SQLite, in-process gate, host execution, browser, or helper
    fallback.  Any missing production prerequisite makes the runtime manager
    unavailable while the process liveness endpoint remains usable.
    """

    settings = get_settings()
    control_url = settings.site_ai_backend_control_database_url
    data_url = settings.site_ai_data_database_url
    if not control_url or not data_url:
        raise ProductionRuntimeDependencyError(
            "distinct Site-AI data and backend-control roles are required"
        )
    _require_distinct_execution_roles(
        settings.database_url,
        control_url,
        data_url,
    )
    _require_same_database_target(
        application_url=settings.database_url,
        control_url=control_url,
        data_url=data_url,
    )
    control_conninfo = _postgres_conninfo(
        control_url,
        label="Site-AI control database",
    )
    control_connect = _physical_connection_factory(control_conninfo)
    gate_backend = PostgresAdvisoryGateBackend(
        control_connect,
        role_policy=ControlPlaneRolePolicy(
            owner_role=_database_role(control_url),
            denied_roles=(
                _database_role(settings.database_url),
                _database_role(data_url),
                settings.database_owner_role,
            ),
        ),
    )
    quarantine = ExecutionGateQuarantine(durable_poison=gate_backend.poison)

    environment_limits = _environment_limit_baseline()
    isolation = _isolation(settings)
    try:
        _recover_startup_boundary(
            gate_backend=gate_backend,
            quarantine=quarantine,
            control_connect=control_connect,
            isolation=isolation,
            data_role=_database_role(data_url),
            session_factory=SessionLocal,
            artifact_storage_factory=lambda: LocalArtifactStorage(
                settings.local_artifact_root,
                packfile_max_bytes=settings.local_artifact_packfile_max_bytes,
            ),
        )
        return _build_guarded_dependencies(
            data_url=data_url,
            control_connect=control_connect,
            gate_backend=gate_backend,
            quarantine=quarantine,
            environment_limits=environment_limits,
            isolation=isolation,
        )
    except ProductionRuntimeQuarantined:
        raise
    except BaseException:
        if quarantine.poisoned:
            raise ProductionRuntimeQuarantined(quarantine) from None
        raise


def _build_guarded_dependencies(
    *,
    data_url: str,
    control_connect: PhysicalConnectionFactory,
    gate_backend: PostgresAdvisoryGateBackend,
    quarantine: ExecutionGateQuarantine,
    environment_limits: LifecycleLimits,
    isolation: LinuxIsolationConfig,
) -> dict[str, Any]:
    """Construct everything that shares the already-created gate boundary."""

    _apply_startup_overlay(
        gate_backend=gate_backend,
        quarantine=quarantine,
        session_factory=SessionLocal,
    )

    # ``apply_runtime_overrides`` still activates general restart-bound
    # settings. Site-AI lifecycle defaults deliberately bypass that singleton:
    # every operation reads fresh DB overrides over the pre-overlay environment
    # snapshot captured by ``build_production_runtime_dependencies``.
    settings = get_settings()
    limits = DatabaseLifecycleLimitsProvider(SessionLocal, environment_limits)

    layout = default_package_layout()
    layout.ensure_directories()
    repository = PackageRepository(layout)
    repository.ensure()
    releases = PackageReleaseStore(layout, repository)
    candidates = CandidateStore(layout.candidates)
    candidates.ensure()

    helper_factory = ProductionHelperFactory(
        store_factory=build_transaction_helper_store,
        http_factory=CgroupHttpTransportFactory(
            cleanup_seconds=isolation.cleanup_seconds,
            proxy_url=_runtime_http_proxy_url(settings),
        ),
        browser_factory=PlaywrightBrowserFactory(
            bubblewrap=isolation.bubblewrap,
            cleanup_seconds=isolation.cleanup_seconds,
        ),
    )
    connection_spec = PsycopgConnectionSpec(
        _postgres_conninfo(
            data_url,
            label="Site-AI data database",
        ),
        owner_role=settings.database_owner_role,
    )
    execution = build_production_package_execution(
        gate_backend=gate_backend,
        quarantine=quarantine,
        connection_spec=connection_spec,
        backend_control_connect=control_connect,
        session_factory=SessionLocal,
        releases=releases,
        global_limits=limits,
        isolation=isolation,
        helper_factory=helper_factory,
    )
    preflight_apex_id = _preflight_apex_domain_id(
        gate_backend=gate_backend,
        quarantine=quarantine,
        session_factory=SessionLocal,
    )
    _preflight_execution_boundary(execution, limits, preflight_apex_id)

    return {
        "execution": execution,
        "session_factory": SessionLocal,
        "layout": layout,
        "repository": repository,
        "releases": releases,
        "candidates": candidates,
        "global_limits": limits,
        "agent_run_root": Path(settings.site_ai_agent_run_root),
        # Host-only containment authority.  It is passed as an object argument
        # through production composition and never enters model environment,
        # prompt, report, or argv values other than the trusted guardian.
        "authoring_cgroup_root": Path(settings.site_ai_delegated_cgroup_root),
        "authoring_cleanup_seconds": isolation.cleanup_seconds,
        "owner": settings.site_ai_worker_owner,
        "claim_ttl": timedelta(seconds=settings.site_ai_workflow_claim_ttl_seconds),
        "gate_timeout": settings.site_ai_workflow_gate_timeout_seconds,
        "reconcile_interval": (settings.site_ai_workflow_reconcile_interval_seconds),
        "catalog_limits": TargetCatalogLimits(
            max_packages=settings.site_ai_target_catalog_max_packages,
            max_files=settings.site_ai_target_catalog_max_files,
            max_source_bytes=settings.site_ai_target_catalog_max_source_bytes,
            max_index_bytes=settings.site_ai_target_catalog_max_index_bytes,
        ),
        "repo_root": DEFAULT_PROJECT_ROOT,
    }


def _runtime_http_proxy_url(settings: Settings) -> str | None:
    """Resolve one host-owned pool endpoint without exposing it to a package."""

    if not settings.proxy_pool_enabled:
        return None
    now = datetime.now(UTC)
    with Session(bind=engine, autoflush=False, expire_on_commit=False) as db:
        statement = (
            select(ProxyEndpoint.proxy_url)
            .where(
                ProxyEndpoint.enabled.is_(True),
                ProxyEndpoint.health != ProxyHealth.DEAD,
                or_(
                    ProxyEndpoint.cooldown_until.is_(None),
                    ProxyEndpoint.cooldown_until <= now,
                ),
            )
            .order_by(ProxyEndpoint.weight.desc(), ProxyEndpoint.id)
            .limit(1)
        )
        value = db.execute(statement).scalar_one_or_none()
    return value if isinstance(value, str) and value else None


def _recover_startup_boundary(
    *,
    gate_backend: PostgresAdvisoryGateBackend,
    quarantine: ExecutionGateQuarantine,
    control_connect: PhysicalConnectionFactory,
    isolation: LinuxIsolationConfig,
    data_role: str,
    session_factory: SessionFactory,
    artifact_storage_factory: ArtifactBootstrapStorageFactory,
) -> None:
    """Open admission only after execution cleanup and bootstrap proof."""

    lease = gate_backend.acquire_bootstrap_exclusive(
        timeout=isolation.cleanup_seconds,
    )
    if lease is None:
        raise ProductionRuntimeDependencyError(
            "startup could not acquire exclusive project execution"
        )
    try:
        deadline = time.monotonic() + isolation.cleanup_seconds
        state_roots = _recover_startup_resources(
            isolation,
            control_connect=control_connect,
            data_role=data_role,
            deadline=deadline,
        )
        state_parent = _state_root(isolation)
        for root in state_roots:
            _remove_recovered_state_root(root, expected_parent=state_parent)
        _require_startup_artifact_sentinel(
            lease=lease,
            quarantine=quarantine,
            session_factory=session_factory,
            storage_factory=artifact_storage_factory,
        )
        connection = control_connect()
        if connection is None:
            raise ProductionRuntimeDependencyError(
                "startup data-fence connection is unavailable"
            )
        try:
            setattr(connection, "autocommit", False)
            cursor = connection.cursor()
            try:
                cursor.execute(
                    "SELECT set_config('lock_timeout', %s, true)",
                    (f"{_remaining_milliseconds(deadline)}ms",),
                )
            finally:
                cursor.close()
            acquire_dbapi_data_transaction_fence(
                connection,
                DataTransactionFence.validation(),
            )
            lease.recover_latch()
            connection.rollback()
        except BaseException:
            try:
                connection.rollback()
            except BaseException:
                pass
            raise
        finally:
            connection.close()
        lease.release()
    except BaseException as failure:
        quarantine.poison_and_hold(failure, lease)
        raise ProductionRuntimeQuarantined(quarantine) from None


class _StartupArtifactValidationScope:
    """Bind the bootstrap-exclusive lease to one read-only project Session."""

    def __init__(self, lease: GateLease, quarantine: ExecutionGateQuarantine) -> None:
        self._lease = lease
        self._quarantine = quarantine

    @property
    def can_execute(self) -> bool:
        return not self._quarantine.poisoned

    def assert_active(self) -> None:
        if self._quarantine.poisoned:
            raise RuntimeError("startup Artifact validation is quarantined")
        try:
            self._lease.assert_held()
        except BaseException as failure:
            self.quarantine(failure)
            raise

    def quarantine(self, cause: BaseException | None = None) -> None:
        self._quarantine.poison_and_hold(cause, self._lease)


def _require_startup_artifact_sentinel(
    *,
    lease: GateLease,
    quarantine: ExecutionGateQuarantine,
    session_factory: SessionFactory,
    storage_factory: ArtifactBootstrapStorageFactory,
) -> None:
    """Prove ArtifactFile 0, Artifact 0, and pack 0 before latch recovery."""

    scope = _StartupArtifactValidationScope(lease, quarantine)
    storage = storage_factory()
    with bind_execution_scope(scope):
        with bind_data_transaction_fence(DataTransactionFence.validation()):
            with session_factory(execution_scope=scope) as db:
                require_empty_artifact(db, storage=storage)
                # End the validation transaction before the final independent
                # data-fence probe opens ordinary writer admission.
                db.rollback()
                scope.assert_active()


_MANAGED_STATE_NAME = re.compile(r"[0-9a-f]{32}").fullmatch
_MANAGED_CGROUP_CHILD = re.compile(
    r"(?:package|db|http|browser)-[0-9a-f]{32}"
).fullmatch


def _recover_startup_resources(
    isolation: LinuxIsolationConfig,
    *,
    control_connect: PhysicalConnectionFactory,
    data_role: str,
    deadline: float,
) -> tuple[Path, ...]:
    """Reclaim only strictly identified resources, then prove their absence."""

    state_root = _state_root(isolation)
    state_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if state_root.is_symlink() or not state_root.is_dir():
        raise ProductionRuntimeDependencyError(
            "invocation state root is not a plain directory"
        )
    states: list[Path] = []
    for path in state_root.iterdir():
        if (
            path.is_symlink()
            or not path.is_dir()
            or _MANAGED_STATE_NAME(path.name) is None
        ):
            raise ProductionRuntimeDependencyError(
                "invocation state root contains an unknown durable identity"
            )
        states.append(path)

    requested = Path(
        os.path.abspath(os.fspath(isolation.delegated_cgroup_root.expanduser()))
    )
    try:
        cgroup_root = requested.resolve(strict=True)
    except OSError as exc:
        raise ProductionRuntimeDependencyError(
            "delegated execution cgroup root is unavailable"
        ) from exc
    if cgroup_root != requested or cgroup_root == Path("/sys/fs/cgroup"):
        raise ProductionRuntimeDependencyError(
            "delegated execution cgroup root is not an anchored subtree"
        )
    cgroups: list[Path] = []
    for path in cgroup_root.iterdir():
        try:
            path.lstat()
        except OSError as exc:
            raise ProductionRuntimeDependencyError(
                "execution cgroup root contains an unreadable entry"
            ) from exc
        if path.is_symlink():
            raise ProductionRuntimeDependencyError(
                "execution cgroup root contains an unknown durable identity"
            )
        if not path.is_dir():
            # The cgroup root's own controller pseudo-files are expected.  A
            # non-control regular entry is never a managed identity.
            if re.fullmatch(
                r"(?:cgroup|cpu|cpuset|io|memory|pids|hugetlb|rdma|misc)"
                r"(?:\.[A-Za-z0-9_.-]+)+",
                path.name,
            ) is None:
                raise ProductionRuntimeDependencyError(
                    "execution cgroup root contains an unknown durable identity"
                )
            continue
        if authoring_cgroup_package_id(path.name) is not None:
            continue
        if not is_runtime_invocation_cgroup_name(path.name):
            raise ProductionRuntimeDependencyError(
                "execution cgroup root contains an unknown durable identity"
            )
        cgroups.append(path)

    try:
        settle_all_authoring_cgroups(cgroup_root, deadline=deadline)
    except AuthoringProcessResourceError as exc:
        raise ProductionRuntimeDependencyError(
            "startup could not settle authoring cgroups"
        ) from exc
    for cgroup in cgroups:
        children = tuple(path for path in cgroup.iterdir() if path.is_dir())
        for child in children:
            if child.is_symlink() or _MANAGED_CGROUP_CHILD(child.name) is None:
                raise ProductionRuntimeDependencyError(
                    "invocation cgroup contains an unknown worker leaf"
                )
        if _cgroup_populated(cgroup):
            (cgroup / "cgroup.kill").write_text("1", encoding="ascii")
        while _cgroup_populated(cgroup):
            if time.monotonic() >= deadline:
                raise ProductionRuntimeDependencyError(
                    "startup cgroup recovery exceeded its deadline"
                )
            time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
        for child in children:
            if _cgroup_populated(child):
                raise ProductionRuntimeDependencyError(
                    "startup could not prove worker cgroup empty"
                )
            child.rmdir()
        cgroup.rmdir()
    if any(path.is_dir() for path in cgroup_root.iterdir()):
        raise ProductionRuntimeDependencyError(
            "startup could not prove all execution cgroups absent"
        )

    _terminate_data_backends(
        control_connect,
        data_role=data_role,
        deadline=deadline,
    )
    return tuple(states)


def _terminate_data_backends(
    control_connect: PhysicalConnectionFactory,
    *,
    data_role: str,
    deadline: float,
) -> None:
    connection = control_connect()
    if connection is None:
        raise ProductionRuntimeDependencyError(
            "backend recovery control connection is unavailable"
        )
    cursor: object | None = None
    try:
        setattr(connection, "autocommit", True)
        cursor = connection.cursor()
        while True:
            cursor.execute(
                "SELECT set_config('statement_timeout', %s, false)",
                (f"{_remaining_milliseconds(deadline)}ms",),
            )
            cursor.execute(
                "SELECT pid, backend_start FROM pg_stat_activity "
                "WHERE usename = %s AND pid <> pg_backend_pid() "
                "ORDER BY pid, backend_start",
                (data_role,),
            )
            rows = cursor.fetchall()
            if not rows:
                return
            identities: list[tuple[int, object]] = []
            for row in rows:
                if (
                    not isinstance(row, (tuple, list))
                    or len(row) != 2
                    or isinstance(row[0], bool)
                    or not isinstance(row[0], int)
                    or row[0] <= 0
                    or row[1] is None
                ):
                    raise ProductionRuntimeDependencyError(
                        "data backend identity is malformed"
                    )
                identities.append((row[0], row[1]))
            for pid, backend_start in identities:
                cursor.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE pid = %s AND backend_start = %s AND usename = %s",
                    (pid, backend_start, data_role),
                )
                cursor.fetchall()
            if time.monotonic() >= deadline:
                raise ProductionRuntimeDependencyError(
                    "data backend recovery exceeded its deadline"
                )
            time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
    except ProductionRuntimeDependencyError:
        raise
    except BaseException as exc:
        raise ProductionRuntimeDependencyError(
            "data backend termination could not be proved"
        ) from exc
    finally:
        if cursor is not None:
            cursor.close()
        connection.close()


def _cgroup_populated(path: Path) -> bool:
    try:
        values: dict[str, str] = {}
        for line in (path / "cgroup.events").read_text(encoding="ascii").splitlines():
            parts = line.split()
            if len(parts) != 2 or parts[0] in values:
                raise ValueError("malformed cgroup event")
            values[parts[0]] = parts[1]
    except (OSError, UnicodeError, ValueError) as exc:
        raise ProductionRuntimeDependencyError(
            "execution cgroup state is unreadable"
        ) from exc
    if values.get("populated") not in {"0", "1"}:
        raise ProductionRuntimeDependencyError(
            "execution cgroup populated state is malformed"
        )
    return values["populated"] == "1"


def _state_root(isolation: LinuxIsolationConfig) -> Path:
    return Path(
        os.path.abspath(os.fspath(isolation.invocation_state_root.expanduser()))
    )


def _remove_recovered_state_root(root: Path, *, expected_parent: Path) -> None:
    if root.parent != expected_parent or _MANAGED_STATE_NAME(root.name) is None:
        raise ProductionRuntimeDependencyError(
            "refusing to remove an unanchored invocation state"
        )
    if root.is_symlink() or not root.is_dir():
        raise ProductionRuntimeDependencyError(
            "invocation state identity changed during recovery"
        )
    for path in sorted(
        (item for item in root.rglob("*") if item.is_dir() and not item.is_symlink()),
        key=lambda value: len(value.parts),
        reverse=True,
    ):
        path.chmod(0o700)
    root.chmod(0o700)
    shutil.rmtree(root)


def _remaining_milliseconds(deadline: float) -> int:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ProductionRuntimeDependencyError("startup recovery exceeded its deadline")
    return max(1, min(2_147_483_647, math.ceil(remaining * 1000)))


def _apply_startup_overlay(
    *,
    gate_backend: PostgresAdvisoryGateBackend,
    quarantine: ExecutionGateQuarantine,
    session_factory: SessionFactory,
) -> None:
    """Read runtime settings before constructing any setting-bound service."""

    execution = ExecutionGateController(
        gate_backend,
        quarantine=quarantine,
    )
    try:
        with execution.execution_scope() as scope:
            if not scope.can_execute:
                raise ProductionRuntimeDependencyError(
                    "project database execution is unavailable during startup"
                )
            with bind_execution_scope(scope):
                with session_factory(execution_scope=scope) as db:
                    clear_overlay_cache()
                    apply_runtime_overrides(
                        db,
                        activate_restart_required=True,
                    )
                    scope.assert_active()
    except ProductionRuntimeDependencyError:
        raise
    except BaseException:
        # Environment DSNs, credentials, and database error text must not cross
        # the composition boundary through exception values or chaining.
        raise ProductionRuntimeDependencyError(
            "runtime settings could not be loaded from PostgreSQL"
        ) from None


def _preflight_execution_boundary(
    execution: ProductionPackageExecution,
    limits: Callable[[], LifecycleLimits],
    apex_domain_id: int | None,
) -> None:
    """Prove the real data role, broker, cgroup, rollback, and cleanup lane."""

    if not callable(limits):
        raise TypeError("runtime lifecycle limits provider must be callable")
    if apex_domain_id is not None and (
        type(apex_domain_id) is not int
        or not -(1 << 31) <= apex_domain_id <= (1 << 31) - 1
    ):
        raise ProductionRuntimeDependencyError(
            "Site-AI execution boundary preflight requires an active apex"
        )
    try:
        snapshot = None
        with execution.execution_scope() as scope:
            if not scope.can_execute:
                raise ProductionRuntimeDependencyError(
                    "project database execution is unavailable during preflight"
                )
            with bind_execution_scope(scope):
                scope.assert_active()
                runtime_limits = limits().runtime
                # First prove the restricted role and broker without opening an
                # authored endpoint; package zero below then exercises the full
                # sandbox, helper, lifecycle, rollback, and cleanup lane.
                with execution.runtime_transaction_scope(runtime_limits, 0):
                    scope.assert_active()
                # Package zero is application source and has no Git publication
                # workflow, but it must satisfy the same immutable contract.
                snapshot = execution.runtime_resolver(0)
                scope.assert_active()
        if snapshot is None:
            raise ProductionRuntimeDependencyError(
                "default package snapshot is unavailable during preflight"
            )
        # A fresh database intentionally contains only package zero.  Its
        # transaction/snapshot canary above must remain usable so the normal
        # archive path can create the first apex.  The helper lifecycle is
        # apex-bound and is exercised only with an existing authenticated row;
        # never synthesize an identifier or loosen the production helper.
        if apex_domain_id is None:
            return
        for attempt in range(2):
            try:
                validate_lifecycle(
                    snapshot.contract,
                    source=snapshot.runtime.source,
                    apex_domain_id=apex_domain_id,
                    gate_backend=execution.gate_backend,
                    quarantine=execution.quarantine,
                    fence_check=lambda _transaction, _lease, _contract: None,
                    transaction_scope=execution.validation_transaction_scope,
                    context_factory=execution.context_factory,
                    supervisor=execution.supervisor,
                )
                break
            except InvocationStartupUnavailable as exc:
                if (
                    attempt == 0
                    and type(exc) is InvocationStartupUnavailable
                    and execution.quarantine.poisoned is False
                ):
                    continue
                raise
    except ProductionRuntimeDependencyError:
        raise
    except LimitConfigurationError as exc:
        raise ProductionRuntimeLimitsInvalid(str(exc)) from None
    except BaseException:
        raise ProductionRuntimeDependencyError(
            "Site-AI execution boundary preflight failed"
        ) from None


def _preflight_apex_domain_id(
    *,
    gate_backend: PostgresAdvisoryGateBackend,
    quarantine: ExecutionGateQuarantine,
    session_factory: SessionFactory,
) -> int | None:
    """Choose one real active apex while holding the production DB gate."""

    execution = ExecutionGateController(
        gate_backend,
        quarantine=quarantine,
    )
    try:
        with execution.execution_scope() as scope:
            if not scope.can_execute:
                raise ProductionRuntimeDependencyError(
                    "project database execution is unavailable during preflight"
                )
            with bind_execution_scope(scope):
                with session_factory(execution_scope=scope) as db:
                    value = db.execute(
                        select(ApexDomain.id).order_by(ApexDomain.id)
                        .limit(1)
                    ).scalar_one_or_none()
                    scope.assert_active()
    except ProductionRuntimeDependencyError:
        raise
    except BaseException:
        raise ProductionRuntimeDependencyError(
            "Site-AI preflight apex could not be read from PostgreSQL"
        ) from None
    if value is None:
        return None
    if type(value) is not int or not -(1 << 31) <= value <= (1 << 31) - 1:
        raise ProductionRuntimeDependencyError(
            "Site-AI preflight apex identity is invalid"
        )
    return value


def _isolation(settings: Settings) -> LinuxIsolationConfig:
    return LinuxIsolationConfig(
        delegated_cgroup_root=Path(settings.site_ai_delegated_cgroup_root),
        invocation_state_root=Path(settings.site_ai_invocation_state_root),
        runtime_uid=settings.site_ai_runtime_uid,
        runtime_gid=settings.site_ai_runtime_gid,
        bubblewrap=Path(settings.site_ai_bubblewrap_path),
        privilege_launcher=Path(settings.site_ai_privilege_launcher_path),
        cleanup_seconds=settings.site_ai_invocation_cleanup_seconds,
    )


def _environment_limit_baseline() -> LifecycleLimits:
    """Re-read environment defaults without consulting the mutable singleton."""

    return global_lifecycle_limits(Settings())


def _postgres_conninfo(value: str, *, label: str) -> str:
    """Convert a SQLAlchemy PostgreSQL URL into a psycopg URI safely."""

    try:
        url = make_url(value)
        if url.get_backend_name() != "postgresql":
            raise ValueError("not PostgreSQL")
        rendered = url.set(drivername="postgresql").render_as_string(
            hide_password=False
        )
        if not rendered:
            raise ValueError("empty PostgreSQL URL")
        return rendered
    except BaseException:
        raise ProductionRuntimeDependencyError(
            f"{label} must be a valid PostgreSQL URL"
        ) from None


def _database_role(value: str) -> str:
    try:
        role = make_url(value).username
    except BaseException:
        role = None
    if not role:
        raise ProductionRuntimeDependencyError(
            "Site-AI PostgreSQL roles require explicit login names"
        )
    return role


def _require_same_database_target(
    *,
    application_url: str,
    control_url: str,
    data_url: str,
) -> None:
    """Reject credentials that can silently fence or mutate another database.

    Roles and TLS options may differ.  The configured server/database target,
    including libpq multi-host routing inputs, may not.
    """

    targets = tuple(
        _database_target(value) for value in (application_url, control_url, data_url)
    )
    if len(set(targets)) != 1:
        raise ProductionRuntimeDependencyError(
            "application, control, and data roles must target one PostgreSQL database"
        )


def _require_distinct_execution_roles(
    application_url: str,
    control_url: str,
    data_url: str,
) -> None:
    try:
        roles = tuple(
            make_url(value).username
            for value in (application_url, control_url, data_url)
        )
    except BaseException:
        raise ProductionRuntimeDependencyError(
            "Site-AI execution roles require valid PostgreSQL URLs"
        ) from None
    if any(not role for role in roles) or len(set(roles)) != len(roles):
        raise ProductionRuntimeDependencyError(
            "application, control, and Site-AI data login roles must be distinct"
        )


def _database_target(value: str) -> tuple[object, ...]:
    try:
        return canonical_postgres_target(value)
    except BaseException:
        raise ProductionRuntimeDependencyError(
            "Site-AI database roles require valid PostgreSQL URLs"
        ) from None


def _physical_connection_factory(conninfo: str) -> PhysicalConnectionFactory:
    """Return a fresh psycopg connection without pooling or value leakage."""

    def connect() -> object:
        try:
            import psycopg

            return psycopg.connect(conninfo, target_session_attrs="read-write")
        except BaseException:
            raise ProductionRuntimeDependencyError(
                "Site-AI PostgreSQL control connection is unavailable"
            ) from None

    return connect


__all__ = [
    "ProductionRuntimeDependencyError",
    "ProductionRuntimeQuarantined",
    "build_production_runtime_dependencies",
]
