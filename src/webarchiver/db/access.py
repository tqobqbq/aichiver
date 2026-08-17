"""Fail-closed project database scopes shared by CLI and worker entrypoints."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol, Self

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from webarchiver.db.session import SessionLocal, bind_data_transaction_fence
from webarchiver.db.postgres_target import require_same_postgres_target
from webarchiver.route_packages.gates import (
    DataTransactionFence,
    ExecutionGateQuarantine,
    GateLease,
)
from webarchiver.route_packages.execution_context import bind_execution_scope
from webarchiver.route_packages.postgres_gates import (
    ControlPlaneRolePolicy,
    PostgresAdvisoryGateBackend,
)
from webarchiver.route_packages.routing import (
    ExecutionGateController,
    GlobalExecutionScope,
    RouteDecision,
)
from webarchiver.settings import get_settings


class ProjectDatabaseUnavailable(RuntimeError):
    """No reliable global shared lease is available for project DB work."""

    def __init__(self, decision: RouteDecision | None) -> None:
        self.decision = decision
        message = (
            "project database is in maintenance"
            if decision is RouteDecision.MAINTENANCE
            else "project database execution is indeterminate"
        )
        super().__init__(message)


class ProjectExecution(Protocol):
    def execution_scope(self) -> GlobalExecutionScope: ...


class ProjectDatabaseConfigurationError(RuntimeError):
    """The cross-process project database boundary cannot be constructed."""


class _ExclusiveProjectScope:
    """A minimal exclusive scope used only by explicit schema maintenance."""

    def __init__(
        self,
        lease: GateLease,
        quarantine: ExecutionGateQuarantine,
    ) -> None:
        self._lease: GateLease | None = lease
        self._quarantine = quarantine
        self._closed = False
        self._quarantined = False

    @property
    def can_execute(self) -> bool:
        return (
            not self._closed
            and not self._quarantined
            and self._lease is not None
            and not self._quarantine.poisoned
        )

    def assert_active(self) -> None:
        if not self.can_execute or self._lease is None:
            raise RuntimeError("exclusive project database scope is not active")
        try:
            self._lease.assert_held()
        except BaseException as failure:
            self.quarantine(failure)
            raise

    def quarantine(self, cause: BaseException | None = None) -> None:
        lease, self._lease = self._lease, None
        self._quarantined = True
        if lease is not None:
            self._quarantine.poison_and_hold(cause, lease)
        else:
            self._quarantine.poison(cause)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        lease, self._lease = self._lease, None
        if lease is None:
            return
        try:
            lease.release()
        except BaseException as failure:
            self._quarantine.poison_and_hold(failure, lease)
            self._quarantined = True
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()


@dataclass(slots=True)
class ProjectDatabaseRuntime:
    """Schema-independent PostgreSQL gate access for CLI diagnostics/admin."""

    execution: ExecutionGateController
    gate_backend: PostgresAdvisoryGateBackend
    quarantine: ExecutionGateQuarantine
    control_engine: Engine

    @contextmanager
    def maintenance_scope(
        self,
        *,
        timeout: float | None = None,
        recover_on_success: bool = True,
    ) -> Iterator[_ExclusiveProjectScope]:
        """Close writer admission for maintenance and optionally reopen it.

        Schema reset without project bootstrap deliberately sets
        ``recover_on_success=False``.  The exclusive lease is then released,
        but the durable latch stays poisoned until a later successful bootstrap.
        """

        if not isinstance(recover_on_success, bool):
            raise TypeError("recover_on_success must be a boolean")
        try:
            lease = self.gate_backend.acquire_bootstrap_exclusive(
                timeout=timeout,
            )
        except Exception as exc:
            raise ProjectDatabaseUnavailable(RouteDecision.INDETERMINATE) from exc
        if lease is None:
            raise ProjectDatabaseUnavailable(RouteDecision.MAINTENANCE)
        with _ExclusiveProjectScope(lease, self.quarantine) as scope:
            with bind_execution_scope(scope):
                with bind_data_transaction_fence(DataTransactionFence.validation()):
                    try:
                        yield scope
                        scope.assert_active()
                        if recover_on_success:
                            lease.recover_latch()
                    except BaseException as failure:
                        scope.quarantine(failure)
                        raise

    def close(self) -> None:
        self.control_engine.dispose()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()


def build_project_database_runtime(
    database_url: str | None = None,
) -> ProjectDatabaseRuntime:
    """Build a gate-only control lane without requiring application schema."""

    settings = get_settings()
    url = database_url or settings.site_ai_backend_control_database_url
    data_url = settings.site_ai_data_database_url
    if not url or not data_url:
        raise ProjectDatabaseConfigurationError(
            "project database gates require control and data PostgreSQL roles"
        )
    try:
        require_same_postgres_target(settings.database_url, url, data_url)
    except ValueError as exc:
        raise ProjectDatabaseConfigurationError(
            "application, control, and data roles must target one writable PostgreSQL"
        ) from exc
    control_engine = create_engine(
        url,
        future=True,
        poolclass=NullPool,
        connect_args={"target_session_attrs": "read-write"},
    )
    if control_engine.dialect.name != "postgresql":
        control_engine.dispose()
        raise ProjectDatabaseConfigurationError(
            "project database execution gates require PostgreSQL"
        )
    try:
        role_policy = ControlPlaneRolePolicy(
            owner_role=_url_role(url),
            denied_roles=(
                _url_role(settings.database_url),
                _url_role(data_url),
                settings.database_owner_role,
            ),
        )
    except (TypeError, ValueError) as exc:
        control_engine.dispose()
        raise ProjectDatabaseConfigurationError(
            "project database execution roles are invalid"
        ) from exc
    gate_backend = PostgresAdvisoryGateBackend.from_engine(
        control_engine,
        role_policy=role_policy,
    )
    quarantine = ExecutionGateQuarantine(durable_poison=gate_backend.poison)
    execution = ExecutionGateController(
        gate_backend,
        quarantine=quarantine,
    )
    return ProjectDatabaseRuntime(
        execution=execution,
        gate_backend=gate_backend,
        quarantine=quarantine,
        control_engine=control_engine,
    )


def _url_role(value: str) -> str:
    role = make_url(value).username
    if not role:
        raise ValueError("PostgreSQL URL must include a login role")
    return role


@contextmanager
def project_execution_scope(
    execution: ProjectExecution,
) -> Iterator[GlobalExecutionScope]:
    """Bind one acquired shared lease around a DB-dependent operation."""

    with execution.execution_scope() as scope:
        if not scope.can_execute:
            raise ProjectDatabaseUnavailable(scope.decision)
        with bind_execution_scope(scope):
            try:
                yield scope
            except BaseException:
                raise
            else:
                try:
                    scope.assert_active()
                except BaseException as failure:
                    scope.quarantine(failure)
                    raise


@contextmanager
def project_session_scope(
    execution: ProjectExecution,
) -> Iterator[tuple[Session, GlobalExecutionScope]]:
    """Create and settle one production Session entirely inside the gate."""

    with project_execution_scope(execution) as scope:
        session = SessionLocal(execution_scope=scope)
        try:
            yield session, scope
        finally:
            session.close()


__all__ = [
    "ProjectDatabaseConfigurationError",
    "ProjectDatabaseRuntime",
    "ProjectDatabaseUnavailable",
    "ProjectExecution",
    "build_project_database_runtime",
    "project_execution_scope",
    "project_session_scope",
]
