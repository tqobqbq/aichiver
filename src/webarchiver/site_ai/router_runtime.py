"""Transactional execution of the fixed ``router.py:run`` entrypoint.

Authored code is never imported in the host process.  The injected supervisor
owns the isolated child; the injected transaction owns the out-of-process
``ctx.db`` broker.  A result becomes successful only after ingress closure,
cgroup/RPC settlement proof, validation, and confirmed COMMIT.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
import json
from typing import Protocol

from webarchiver.integer_limits import validate_signed_int32
from webarchiver.route_packages.execution_context import ExecutionFence
from webarchiver.site_ai.db_broker import PlatformResult, SqlParameters
from webarchiver.site_ai.lifecycle_contract import ResolvedPackageContract
from webarchiver.site_ai.lifecycle_executor import InvocationContext
from webarchiver.site_ai.helper_rpc import (
    PlanInvocationBudget,
    PlanInvocationBudgetExhausted,
)


class RouterTransaction(Protocol):
    def control_execute(
        self,
        statement: str,
        parameters: SqlParameters = None,
        *,
        max_rows: int = 1,
    ) -> PlatformResult: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


class RouterInvocation(Protocol):
    def load(self) -> object: ...

    def invoke_router(self, request: Mapping[str, object]) -> object: ...

    def close_ingress(self) -> None: ...

    def terminate_and_wait(self) -> None: ...

    def assert_settled(self) -> None: ...


class RouterSupervisor(Protocol):
    def start(
        self,
        *,
        contract: ResolvedPackageContract,
        limits: Mapping[str, object],
        authorization: ExecutionFence,
        plan_budget: PlanInvocationBudget | None = None,
    ) -> RouterInvocation: ...


RouterTransactionScope = Callable[
    [Mapping[str, object], int],
    AbstractContextManager[RouterTransaction],
]
RouterContextFactory = Callable[..., InvocationContext]
RouterSettlement = Callable[[RouterTransaction, object], None]


@dataclass(frozen=True, slots=True)
class RouterExecutionResult:
    package_id: int
    value: object
    plan_budget_exhausted: bool = False


class RouterExecutor:
    """Run one already-admitted immutable package frame."""

    def __init__(
        self,
        *,
        transaction_scope: RouterTransactionScope,
        context_factory: RouterContextFactory,
        supervisor: RouterSupervisor,
    ) -> None:
        self._transaction_scope = transaction_scope
        self._context_factory = context_factory
        self._supervisor = supervisor

    def execute(
        self,
        *,
        package_id: int,
        contract: ResolvedPackageContract,
        request: Mapping[str, object],
        authorization: ExecutionFence,
        apex_domain_id: int | None = None,
        before_commit: RouterSettlement | None = None,
        on_plan_budget_exhausted: RouterSettlement | None = None,
        plan_budget: PlanInvocationBudget | None = None,
    ) -> RouterExecutionResult:
        package_id = validate_signed_int32(package_id, label="package_id")
        if not isinstance(contract, ResolvedPackageContract):
            raise TypeError("router execution requires a resolved package contract")
        if not isinstance(request, Mapping):
            raise TypeError("router request must be a mapping")
        if plan_budget is not None and type(plan_budget) is not PlanInvocationBudget:
            raise TypeError("router plan budget must be host-created")
        if plan_budget is not None and on_plan_budget_exhausted is None:
            raise ValueError("router plan budget requires a continuation settlement")
        if plan_budget is None and on_plan_budget_exhausted is not None:
            raise ValueError("router continuation settlement requires a plan budget")
        authorization.assert_active()

        limits = contract.effective_limits.runtime
        failures: list[BaseException] = []
        value: object = None
        returned = False
        budget_terminal = False
        try:
            with self._transaction_scope(limits, package_id) as transaction:
                invocation: RouterInvocation | None = None
                context: InvocationContext | None = None
                try:
                    invocation = self._supervisor.start(
                        contract=contract,
                        limits=limits,
                        authorization=authorization,
                        plan_budget=plan_budget,
                    )
                    context_kwargs: dict[str, object] = {
                        "transaction": transaction,
                        "invocation": invocation,
                        "limits": limits,
                    }
                    if apex_domain_id is not None:
                        context_kwargs["apex_domain_id"] = apex_domain_id
                    context = self._context_factory(
                        **context_kwargs,
                    )
                    if not isinstance(context, InvocationContext):
                        raise TypeError(
                            "router context_factory must return InvocationContext"
                        )
                    invocation.load()
                    routed_request = _bind_request_identity(
                        request,
                        context,
                        apex_domain_id=apex_domain_id,
                    )
                    value = invocation.invoke_router(routed_request)
                    _validate_router_result(
                        value,
                        max_bytes=_result_limit(limits),
                    )
                    returned = True
                except BaseException as exc:
                    failures.append(exc)
                finally:
                    if context is not None:
                        _capture(failures, context.close_ingress)
                    if invocation is not None:
                        _capture(failures, invocation.close_ingress)
                        _capture(failures, invocation.terminate_and_wait)
                        _capture(failures, invocation.assert_settled)

                if plan_budget is not None:
                    budget_terminal = plan_budget.exhausted
                if budget_terminal:
                    failures = [
                        failure
                        for failure in failures
                        if not _only_plan_budget_exhaustion(failure)
                    ]

                if not failures and (returned or budget_terminal):
                    _capture(failures, authorization.assert_active)
                settlement = (
                    on_plan_budget_exhausted if budget_terminal else before_commit
                )
                if not failures and settlement is not None:
                    try:
                        settlement(transaction, value)
                    except BaseException as exc:
                        failures.append(exc)
                if not failures and (returned or budget_terminal):
                    _capture(failures, authorization.assert_active)
                if failures or (not returned and not budget_terminal):
                    _capture(failures, transaction.rollback)
                else:
                    # A COMMIT exception may be indeterminate.  Never call
                    # rollback after it; the transaction implementation
                    # closes/discards its physical connection and raises a
                    # distinct outcome error for durable reconciliation.
                    try:
                        transaction.commit()
                    except BaseException as exc:
                        failures.append(exc)
        except BaseException as exc:
            failures.append(exc)
        _raise_failures(failures)
        if not returned and not budget_terminal:
            raise RuntimeError("router invocation completed without a result")
        return RouterExecutionResult(
            package_id=package_id,
            value=value,
            plan_budget_exhausted=budget_terminal,
        )


def _bind_request_identity(
    request: Mapping[str, object],
    context: InvocationContext,
    *,
    apex_domain_id: int | None,
) -> dict[str, object]:
    """Bind scheduler input to the host-admitted apex before child execution."""

    bound = dict(request)
    if apex_domain_id is None:
        return bound
    try:
        apex_domain_id = validate_signed_int32(
            apex_domain_id,
            label="router apex_domain_id",
        )
    except ValueError as exc:
        raise ValueError(
            "router apex_domain_id must be a PostgreSQL INTEGER"
        ) from exc
    if (
        type(context.apex_domain_id) is not int
        or context.apex_domain_id != apex_domain_id
    ):
        raise RuntimeError("router context lacks host-bound apex identity")
    if "apex_domain_id" in bound:
        requested_id = bound["apex_domain_id"]
        if (
            type(requested_id) is not int
            or requested_id != apex_domain_id
        ):
            raise ValueError("router request apex identity does not match admission")
    hostname = context.apex_hostname
    if not isinstance(hostname, str) or not hostname:
        raise RuntimeError("router context lacks host-bound apex identity")
    try:
        host_key = _hostname_key(hostname)
    except ValueError:
        raise RuntimeError("router context lacks host-bound apex identity") from None
    if "apex_hostname" in bound:
        requested_hostname = bound["apex_hostname"]
        try:
            matches = (
                isinstance(requested_hostname, str)
                and _hostname_key(requested_hostname) == host_key
            )
        except ValueError:
            matches = False
        if not matches:
            raise ValueError("router request apex identity does not match admission")
    bound["apex_domain_id"] = apex_domain_id
    bound["apex_hostname"] = hostname
    return bound


def _hostname_key(value: str) -> str:
    if (
        not value
        or value != value.strip()
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise ValueError("apex hostname is invalid")
    return value.rstrip(".").casefold()


def _result_limit(limits: Mapping[str, object]) -> int:
    value = limits.get("result_bytes")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("effective runtime result_bytes must be a positive integer")
    return value


def _validate_router_result(value: object, *, max_bytes: int) -> None:
    if value is None:
        return
    if isinstance(value, bytes):
        if len(value) > max_bytes:
            raise ValueError("router result exceeds result_bytes")
        return
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise TypeError("router result must be None, bytes, or valid JSON") from exc
    if len(encoded) > max_bytes:
        raise ValueError("router result exceeds result_bytes")


def _capture(failures: list[BaseException], operation: Callable[[], object]) -> None:
    try:
        operation()
    except BaseException as exc:
        failures.append(exc)


def _only_plan_budget_exhaustion(failure: BaseException) -> bool:
    """Accept only host-typed exhaustion leaves, never a mixed cleanup failure."""

    if isinstance(failure, BaseExceptionGroup):
        return bool(failure.exceptions) and all(
            _only_plan_budget_exhaustion(item) for item in failure.exceptions
        )
    return type(failure) is PlanInvocationBudgetExhausted


def _raise_failures(failures: list[BaseException]) -> None:
    if not failures:
        return
    if len(failures) == 1:
        failure = failures[0]
        raise failure.with_traceback(failure.__traceback__)
    if all(isinstance(failure, Exception) for failure in failures):
        raise ExceptionGroup(
            "Site-AI router execution and cleanup failed",
            [failure for failure in failures if isinstance(failure, Exception)],
        )
    raise BaseExceptionGroup("Site-AI router execution and cleanup failed", failures)


__all__ = [
    "RouterContextFactory",
    "RouterExecutionResult",
    "RouterExecutor",
    "RouterInvocation",
    "RouterSettlement",
    "RouterSupervisor",
    "RouterTransaction",
    "RouterTransactionScope",
]
