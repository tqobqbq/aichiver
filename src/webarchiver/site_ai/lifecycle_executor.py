"""Rollback-only execution of a validated Site-AI lifecycle candidate."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
import math
from pathlib import Path
import re
from threading import Lock
from typing import Any, Literal, Protocol, TypeVar

from webarchiver.route_packages.execution_context import ExecutionFence
from webarchiver.route_packages.gates import (
    GLOBAL_EXECUTION_GATE,
    ExecutionGateQuarantine,
    GateBackend,
    GateKey,
    GateLease,
)
from webarchiver.site_ai.db_broker import (
    CommitOutcomeUnknown,
    CommittedBoundaryUnknown,
    ExecutionBoundaryUnknown,
)
from webarchiver.site_ai.lifecycle_contract import ResolvedPackageContract
from webarchiver.site_ai.limits import LimitValue
from webarchiver.url_identity import canonical_wire_url


LifecycleHook = Literal["prepare", "trial"]
_INVOCATION_TRACE_ATTRIBUTE = "site_ai_invocation_trace"
_TRACE_LIMIT = 64
_TRACE_EXCEPTION_LIMIT = 64
_TRACE_KEY_LIMIT = 64
_TRACE_METHODS = frozenset(
    {
        "http.get",
        "http.post",
        "browser.fetch",
        "submit_url",
        "store_artifact",
        "archive_capture",
        "trace.overflow",
    }
)
_TRACE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_TRACE_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_TRACE_ROUTE_RE = re.compile(
    r"^(?:direct|pool:auto|pool:[0-9a-f]{8,64}|browser:direct)$"
)
_TRACE_MIME_RE = re.compile(
    r"^[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+$"
)
_TRACE_KEYS = (
    "phase",
    "call_index",
    "method",
    "target_sha256",
    "target_class",
    "route_id",
    "requested_timeout_seconds",
    "effective_timeout_seconds",
    "started_ms",
    "finished_ms",
    "elapsed_ms",
    "result",
    "error_kind",
    "http_status",
    "content_type",
    "body_bytes",
)


class ValidationGateUnavailable(RuntimeError):
    """The global execution gate could not be acquired reliably."""


class ValidationTargetEvidenceMissing(RuntimeError):
    """The frozen trial did not fetch a code-supplied target through a helper."""


class AcceptedPrepareFailed(RuntimeError):
    """Formal prepare or its pre-commit cleanup failed and was rolled back."""


class ActivationCommitOutcomeUnknown(RuntimeError):
    """Activation COMMIT started, so durable state must be read to decide."""


class ValidationTransaction(Protocol):
    """Platform-owned transaction exposed only to the orchestration layer."""

    def rollback(self) -> None: ...


class ActivationTransaction(ValidationTransaction, Protocol):
    """A formal-prepare transaction settled explicitly by the platform."""

    def commit(self) -> None: ...


class ValidationInvocation(Protocol):
    """One supervised, killable lifecycle process and its helper backends."""

    def load(self) -> object: ...

    def invoke(self, loaded: object, hook: LifecycleHook, ctx: object) -> object: ...

    def invoke_router(self, request: Mapping[str, object]) -> object: ...

    @property
    def network_urls(self) -> tuple[str, ...]: ...

    @property
    def diagnostic_trace(self) -> tuple[dict[str, object], ...]: ...

    def reset_network_urls(self) -> None: ...

    def set_diagnostic_phase(self, phase: str) -> None: ...

    def close_ingress(self) -> None: ...

    def terminate_and_wait(self) -> None: ...

    def assert_settled(self) -> None: ...


class ValidationSupervisor(Protocol):
    def start(
        self,
        *,
        contract: ResolvedPackageContract,
        source: Path,
        limits: Mapping[str, LimitValue],
        authorization: ExecutionFence,
    ) -> ValidationInvocation: ...


@dataclass(slots=True)
class InvocationContext:
    """The package-visible ctx plus the platform-owned close operation."""

    value: object
    close: Callable[[], None]
    apex_domain_id: int | None = None
    apex_hostname: str | None = None
    _closed: bool = field(default=False, init=False, repr=False)

    def close_ingress(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.close()


TransactionScope = Callable[
    [Mapping[str, LimitValue]],
    AbstractContextManager[ValidationTransaction],
]
ActivationTransactionScope = Callable[
    [Mapping[str, LimitValue], int],
    AbstractContextManager[ActivationTransaction],
]
ContextFactory = Callable[..., InvocationContext]
FenceCheck = Callable[
    [ValidationTransaction, GateLease, ResolvedPackageContract],
    None,
]
ActivationFenceCheck = Callable[
    [ActivationTransaction, GateLease, GateLease, ResolvedPackageContract],
    None,
]
ActivationResult = TypeVar("ActivationResult")


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Proof that one digest completed one rollback-only validation pass."""

    digest: str
    effective_limits: Mapping[str, LimitValue]


class _LeaseExecutionFence:
    """Authorize one invocation and transfer uncertain leases to quarantine."""

    def __init__(
        self,
        quarantine: ExecutionGateQuarantine,
        *leases: GateLease,
    ) -> None:
        if not leases:
            raise ValueError("an execution fence requires at least one gate lease")
        unique: list[GateLease] = []
        for lease in leases:
            if all(existing is not lease for existing in unique):
                unique.append(lease)
        self._quarantine = quarantine
        self._leases = tuple(unique)
        self._lock = Lock()
        self._adopted = False

    def assert_active(self) -> None:
        with self._lock:
            adopted = self._adopted
            leases = self._leases
        if adopted or self._quarantine.poisoned:
            self.quarantine()
            raise ValidationGateUnavailable("execution authorization is quarantined")
        try:
            for lease in leases:
                lease.assert_held()
        except BaseException as failure:
            self.quarantine(failure)
            raise
        if self._quarantine.poisoned:
            self.quarantine()
            raise ValidationGateUnavailable("execution authorization is quarantined")

    def quarantine(self, cause: BaseException | None = None) -> None:
        with self._lock:
            self._adopted = True
            leases = self._leases
        self._quarantine.poison_and_hold(cause, *leases)


def validate_lifecycle(
    contract: ResolvedPackageContract,
    *,
    source: Path,
    apex_domain_id: int | None = None,
    gate_backend: GateBackend,
    quarantine: ExecutionGateQuarantine,
    fence_check: FenceCheck,
    transaction_scope: TransactionScope,
    context_factory: ContextFactory,
    supervisor: ValidationSupervisor,
    gate_timeout: float | None = None,
    required_target_urls: Sequence[str] = (),
) -> ValidationResult:
    """Run exactly one ``prepare`` followed by one ``trial`` and roll back.

    The caller supplies all effectful boundaries.  Candidate code receives only
    ``InvocationContext.value``; it never receives the platform transaction.
    ``prepare`` may use every capability deliberately exposed on that context,
    including networking and arbitrary project-table operations through its DB
    broker.  This function neither retries hooks nor invokes ``router.run``.

    Cleanup order is part of the contract: ctx ingress, helper/broker ingress,
    cgroup/process cleanup, backend settlement proof, then database rollback.
    Each cleanup step is attempted even when an earlier step fails.
    """

    if not isinstance(contract, ResolvedPackageContract):
        raise TypeError("contract must be a ResolvedPackageContract")
    apex_domain_id = _optional_apex_domain_id(apex_domain_id)
    if quarantine.poisoned:
        raise ValidationGateUnavailable("global execution is quarantined")
    lease = gate_backend.acquire_exclusive(
        GLOBAL_EXECUTION_GATE,
        timeout=gate_timeout,
    )
    if lease is None:
        raise ValidationGateUnavailable(
            "global execution gate is unavailable for validation"
        )

    validation_limits = contract.effective_limits.validation
    with _exclusive_lease_scope(lease, quarantine):
        authorization = _LeaseExecutionFence(quarantine, lease)
        failures: list[BaseException] = []
        try:
            with transaction_scope(validation_limits) as transaction:
                # The fence read and lifecycle hooks share one physical
                # transaction.  This avoids opening a global-shared ORM
                # session while the global-exclusive gate is held.
                try:
                    authorization.assert_active()
                    fence_check(transaction, lease, contract)
                    authorization.assert_active()
                except BaseException as exc:
                    failures.append(exc)
                if failures:
                    _capture_failure(failures, transaction.rollback)
                else:
                    _run_validation_pass(
                        contract=contract,
                        source=source,
                        transaction=transaction,
                        limits=validation_limits,
                        authorization=authorization,
                    context_factory=context_factory,
                    supervisor=supervisor,
                    failures=failures,
                    required_target_urls=required_target_urls,
                    apex_domain_id=apex_domain_id,
                )
                    _capture_failure(failures, authorization.assert_active)
        except BaseException as exc:
            failures.append(exc)
        _raise_failures(failures)

    return ValidationResult(
        digest=contract.digest,
        effective_limits=validation_limits,
    )


def execute_accepted_prepare(
    contract: ResolvedPackageContract,
    *,
    package_id: int,
    source: Path,
    apex_domain_id: int | None = None,
    gate_backend: GateBackend,
    quarantine: ExecutionGateQuarantine,
    fence_check: ActivationFenceCheck,
    transaction_scope: ActivationTransactionScope,
    context_factory: ContextFactory,
    supervisor: ValidationSupervisor,
    activate: Callable[[ActivationTransaction], ActivationResult],
    gate_timeout: float | None = None,
) -> ActivationResult:
    """Run accepted ``prepare`` and activation in one committing transaction.

    The global exclusive gate is acquired before the package exclusive gate.
    After ``prepare`` returns, all ctx/helper/broker ingress and child processes
    are settled before ``activate`` performs the caller's status/binding CAS.
    The executor calls ``transaction.commit()`` explicitly after activation.
    A COMMIT exception is intentionally not followed by rollback because its
    outcome may be indeterminate and must be reconciled from durable workflow
    state.  ``transaction_scope`` owns only physical connection close and the
    corresponding backend-absence proof, not transaction settlement.

    ``trial`` is never invoked on this path.
    """

    if not isinstance(contract, ResolvedPackageContract):
        raise TypeError("contract must be a ResolvedPackageContract")
    apex_domain_id = _optional_apex_domain_id(apex_domain_id)
    if quarantine.poisoned:
        raise ValidationGateUnavailable("global execution is quarantined")
    if isinstance(package_id, bool) or not isinstance(package_id, int) or package_id <= 0:
        raise ValueError("accepted Site-AI prepare requires a positive package id")
    package_key = GateKey.package_generation(package_id)
    global_lease = gate_backend.acquire_exclusive(
        GLOBAL_EXECUTION_GATE,
        timeout=gate_timeout,
    )
    if global_lease is None:
        raise ValidationGateUnavailable(
            "global execution gate is unavailable for accepted prepare"
        )

    limits = contract.effective_limits.validation
    with _exclusive_lease_scope(global_lease, quarantine):
        package_lease = gate_backend.acquire_exclusive(
            package_key,
            timeout=gate_timeout,
        )
        if package_lease is None:
            raise ValidationGateUnavailable(
                f"package generation gate is unavailable: {package_id}"
            )
        with _exclusive_lease_scope(package_lease, quarantine):
            authorization = _LeaseExecutionFence(
                quarantine,
                global_lease,
                package_lease,
            )
            failures: list[BaseException] = []
            activation_result: ActivationResult | None = None
            activated = False
            committed = False
            commit_outcome_unknown = False
            try:
                with transaction_scope(limits, package_id) as transaction:
                    try:
                        authorization.assert_active()
                        fence_check(
                            transaction,
                            global_lease,
                            package_lease,
                            contract,
                        )
                        authorization.assert_active()
                    except BaseException as exc:
                        failures.append(exc)
                    if not failures:
                        _run_hooks(
                            contract=contract,
                            source=source,
                            transaction=transaction,
                            limits=limits,
                            authorization=authorization,
                            context_factory=context_factory,
                            supervisor=supervisor,
                            hooks=("prepare",),
                            failures=failures,
                            apex_domain_id=apex_domain_id,
                        )
                    if failures:
                        _capture_failure(failures, transaction.rollback)
                    else:
                        try:
                            authorization.assert_active()
                            activation_result = activate(transaction)
                            activated = True
                            authorization.assert_active()
                        except BaseException as exc:
                            failures.append(exc)
                            _capture_failure(failures, transaction.rollback)
                    if not failures:
                        try:
                            transaction.commit()
                            committed = True
                        except BaseException as exc:
                            failures.append(exc)
                            if _contains_failure(
                                exc,
                                (CommitOutcomeUnknown, CommittedBoundaryUnknown),
                            ):
                                # The durable outcome is unknown, or the
                                # COMMIT ACK is known but capability cleanup
                                # is not. Never issue ROLLBACK in either case.
                                commit_outcome_unknown = True
                            else:
                                # Production commit() reports every error
                                # before sending COMMIT as deterministic.
                                _capture_failure(failures, transaction.rollback)
            except BaseException as exc:
                failures.append(exc)
            if failures:
                try:
                    _raise_failures(failures)
                except BaseException as failure:
                    if commit_outcome_unknown:
                        raise ActivationCommitOutcomeUnknown(
                            "activation COMMIT outcome must be reconciled"
                        ) from failure
                    raise AcceptedPrepareFailed(
                        "accepted prepare failed before COMMIT"
                    ) from failure
            if not activated or not committed:
                raise RuntimeError(
                    "accepted prepare finished without committed activation"
                )
            return activation_result  # type: ignore[return-value]


def _run_validation_pass(
    *,
    contract: ResolvedPackageContract,
    source: Path,
    transaction: ValidationTransaction,
    limits: Mapping[str, LimitValue],
    authorization: ExecutionFence,
    context_factory: ContextFactory,
    supervisor: ValidationSupervisor,
    failures: list[BaseException],
    required_target_urls: Sequence[str],
    apex_domain_id: int | None,
) -> None:
    _run_hooks(
        contract=contract,
        source=source,
        transaction=transaction,
        limits=limits,
        authorization=authorization,
        context_factory=context_factory,
        supervisor=supervisor,
        hooks=("prepare", "trial"),
        failures=failures,
        required_target_urls=required_target_urls,
        apex_domain_id=apex_domain_id,
    )
    _capture_failure(failures, transaction.rollback)


def _run_hooks(
    *,
    contract: ResolvedPackageContract,
    source: Path,
    transaction: ValidationTransaction,
    limits: Mapping[str, LimitValue],
    authorization: ExecutionFence,
    context_factory: ContextFactory,
    supervisor: ValidationSupervisor,
    hooks: tuple[LifecycleHook, ...],
    failures: list[BaseException],
    required_target_urls: Sequence[str] = (),
    apex_domain_id: int | None = None,
) -> None:
    invocation: ValidationInvocation | None = None
    context: InvocationContext | None = None
    try:
        invocation = supervisor.start(
            contract=contract,
            source=Path(source),
            limits=limits,
            authorization=authorization,
        )
        context_kwargs: dict[str, object] = {
            "transaction": transaction,
            "invocation": invocation,
            "limits": limits,
        }
        if apex_domain_id is not None:
            context_kwargs["apex_domain_id"] = apex_domain_id
        context = context_factory(**context_kwargs)
        if not isinstance(context, InvocationContext):
            raise TypeError("context_factory must return an InvocationContext")
        _set_diagnostic_phase(invocation, "load")
        loaded = invocation.load()
        for hook in hooks:
            _set_diagnostic_phase(invocation, hook)
            invocation.invoke(loaded, hook, context.value)
            if hook == "prepare":
                reset = getattr(invocation, "reset_network_urls", None)
                if callable(reset):
                    reset()
            elif hook == "trial" and required_target_urls:
                observed = getattr(invocation, "network_urls", ())
                if not _target_url_was_observed(
                    required_target_urls,
                    observed if isinstance(observed, tuple) else (),
                ):
                    raise ValidationTargetEvidenceMissing(
                        "trial did not fetch a required target through a platform helper"
                    )
        if "trial" in hooks:
            _set_diagnostic_phase(invocation, "registered_plan_probe")
            _probe_registered_plan_routes(
                transaction=transaction,
                invocation=invocation,
                context=context,
            )
    except BaseException as exc:
        _attach_invocation_trace(exc, invocation)
        failures.append(exc)
    finally:
        if context is not None:
            _capture_failure(failures, context.close_ingress)
        if invocation is not None:
            _capture_failure(failures, invocation.close_ingress)
            _capture_failure(failures, invocation.terminate_and_wait)
            _capture_failure(failures, invocation.assert_settled)
            for failure in failures:
                _attach_invocation_trace(failure, invocation)


def _set_diagnostic_phase(invocation: object, phase: str) -> None:
    setter = getattr(invocation, "set_diagnostic_phase", None)
    if callable(setter):
        setter(phase)


def _attach_invocation_trace(
    failure: BaseException,
    invocation: object | None,
) -> None:
    if invocation is None:
        return
    try:
        value = getattr(invocation, "diagnostic_trace", ())
    except BaseException:
        return
    rows = _sanitize_invocation_trace(value)
    if not rows:
        return
    try:
        existing = getattr(failure, _INVOCATION_TRACE_ATTRIBUTE, ())
        existing_rows = _sanitize_invocation_trace(existing)
        if len(rows) >= len(existing_rows):
            setattr(failure, _INVOCATION_TRACE_ATTRIBUTE, rows)
    except BaseException:
        return


def invocation_trace_from_failure(
    failure: BaseException,
) -> tuple[dict[str, object], ...]:
    """Extract host-only helper diagnostics from a validation failure tree."""

    pending = [failure]
    seen: set[int] = set()
    best: tuple[dict[str, object], ...] = ()
    while pending and len(seen) < _TRACE_EXCEPTION_LIMIT:
        current = pending.pop()
        identity = id(current)
        if identity in seen:
            continue
        seen.add(identity)
        try:
            value = getattr(current, _INVOCATION_TRACE_ATTRIBUTE, ())
        except BaseException:
            value = ()
        rows = _sanitize_invocation_trace(value)
        if len(rows) > len(best):
            best = rows
        remaining = max(0, _TRACE_EXCEPTION_LIMIT - len(seen) - len(pending))
        if remaining:
            pending.extend(_trace_exception_children(current, remaining))
    return best


def _trace_exception_children(
    failure: BaseException,
    limit: int,
) -> tuple[BaseException, ...]:
    """Return a bounded exception edge set without trusting custom getters."""

    if limit <= 0:
        return ()
    children: list[BaseException] = []
    for attribute in ("__cause__", "__context__"):
        try:
            child = getattr(failure, attribute, None)
        except BaseException:
            continue
        if isinstance(child, BaseException):
            children.append(child)
            if len(children) >= limit:
                return tuple(children)
    try:
        nested = getattr(failure, "exceptions", ())
    except BaseException:
        nested = ()
    if type(nested) is tuple:
        for child in nested[: max(0, limit - len(children))]:
            if isinstance(child, BaseException):
                children.append(child)
    return tuple(children)


def _sanitize_invocation_trace(value: object) -> tuple[dict[str, object], ...]:
    """Accept only the fixed, bounded host diagnostic trace shape."""

    if type(value) not in (tuple, list):
        return ()
    raw_rows = tuple(value[:_TRACE_LIMIT])
    sanitized: list[dict[str, object]] = []
    for raw in raw_rows:
        try:
            if type(raw) is not dict:
                continue
            if len(raw) > _TRACE_KEY_LIMIT:
                continue
            if any(type(key) is not str for key in raw):
                continue
            phase = _trace_token(raw.get("phase"))
            method = raw.get("method")
            if type(method) is not str or method not in _TRACE_METHODS or phase is None:
                continue
            call_index = _trace_nonnegative_int(raw.get("call_index"), maximum=10**9)
            if call_index is None:
                continue
            row: dict[str, object] = {key: None for key in _TRACE_KEYS}
            row["phase"] = phase
            row["call_index"] = call_index
            row["method"] = method
            row["target_sha256"] = _trace_digest(raw.get("target_sha256"))
            row["target_class"] = _trace_token(raw.get("target_class"))
            route_id = raw.get("route_id")
            row["route_id"] = (
                route_id
                if type(route_id) is str
                and _TRACE_ROUTE_RE.fullmatch(route_id)
                else None
            )
            row["requested_timeout_seconds"] = _trace_positive_float(
                raw.get("requested_timeout_seconds"), maximum=3600.0
            )
            row["effective_timeout_seconds"] = _trace_positive_float(
                raw.get("effective_timeout_seconds"), maximum=3600.0
            )
            row["started_ms"] = _trace_nonnegative_int(
                raw.get("started_ms"), maximum=10**12
            )
            row["finished_ms"] = _trace_nonnegative_int(
                raw.get("finished_ms"), maximum=10**12
            )
            row["elapsed_ms"] = _trace_nonnegative_int(
                raw.get("elapsed_ms"), maximum=10**9
            )
            row["result"] = _trace_token(raw.get("result"))
            error_kind = raw.get("error_kind")
            row["error_kind"] = (
                error_kind
                if type(error_kind) is str
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,99}", error_kind)
                else None
            )
            status = _trace_nonnegative_int(raw.get("http_status"), maximum=999)
            row["http_status"] = (
                status if status is not None and 100 <= status <= 599 else None
            )
            content_type = raw.get("content_type")
            if type(content_type) is str:
                content_type = content_type.split(";", 1)[0].strip().casefold()
            row["content_type"] = (
                content_type
                if type(content_type) is str
                and len(content_type) <= 127
                and _TRACE_MIME_RE.fullmatch(content_type)
                else None
            )
            row["body_bytes"] = _trace_nonnegative_int(
                raw.get("body_bytes"), maximum=10**12
            )
        except BaseException:
            # A malformed diagnostic row must never mask the real failure.
            continue
        sanitized.append(row)
    return tuple(sanitized)


def _trace_token(value: object) -> str | None:
    return value if type(value) is str and _TRACE_TOKEN_RE.fullmatch(value) else None


def _trace_digest(value: object) -> str | None:
    return value if type(value) is str and _TRACE_DIGEST_RE.fullmatch(value) else None


def _trace_nonnegative_int(value: object, *, maximum: int) -> int | None:
    if type(value) is not int or value < 0 or value > maximum:
        return None
    return value


def _trace_positive_float(value: object, *, maximum: float) -> float | None:
    if type(value) not in (int, float):
        return None
    parsed = float(value)
    if not math.isfinite(parsed) or parsed <= 0 or parsed > maximum:
        return None
    return round(parsed, 6)


def _capture_failure(
    failures: list[BaseException],
    operation: Callable[[], Any],
) -> None:
    try:
        operation()
    except BaseException as exc:
        failures.append(exc)


def _probe_registered_plan_routes(
    *,
    transaction: ValidationTransaction,
    invocation: ValidationInvocation,
    context: InvocationContext,
) -> None:
    """Exercise every bounded active plan through the production request shape."""

    execute = getattr(transaction, "helper_execute", None)
    invoke_router = getattr(invocation, "invoke_router", None)
    if not callable(execute) and not callable(invoke_router):
        # Lightweight protocol fakes need not model the production broker.
        return
    if not callable(execute) or not callable(invoke_router):
        raise TypeError("plan validation requires broker SQL and router invocation")
    apex_id = context.apex_domain_id
    apex_hostname = context.apex_hostname
    if apex_id is None and apex_hostname is None:
        return
    if (
        isinstance(apex_id, bool)
        or not isinstance(apex_id, int)
        or apex_id <= 0
        or not isinstance(apex_hostname, str)
        or not apex_hostname
    ):
        raise TypeError("plan validation requires host-bound apex identity")
    result = execute(
        "SELECT id, entrypoint FROM ONLY public.crawl_plans "
        "WHERE apex_domain_id = %s AND status = 'active' ORDER BY id",
        (apex_id,),
        max_rows=16,
    )
    if getattr(result, "columns", None) != ("id", "entrypoint"):
        raise RuntimeError("active plan validation returned invalid columns")
    rows = getattr(result, "rows", None)
    if not isinstance(rows, tuple):
        raise RuntimeError("active plan validation returned invalid rows")
    for row in rows:
        if (
            not isinstance(row, tuple)
            or len(row) != 2
            or isinstance(row[0], bool)
            or not isinstance(row[0], int)
            or row[0] <= 0
            or not isinstance(row[1], str)
            or not row[1]
        ):
            raise RuntimeError("active plan validation returned an invalid plan")
        invoke_router(
            {
                "kind": "plan",
                "entrypoint": row[1],
                "plan_id": row[0],
                "apex_domain_id": apex_id,
                "apex_hostname": apex_hostname,
                # One fetch is deliberately enough for the host probe, but a
                # five-second envelope can collapse a candidate's fair-share
                # timeout to one second after its cleanup reserve. Keep the
                # probe bounded while allowing ordinary public HTTP latency.
                "budget": {"max_fetches": 1, "max_seconds": 15.0},
            }
        )


def _optional_apex_domain_id(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("apex_domain_id must be a positive integer or None")
    return value


def _target_url_was_observed(
    required_target_urls: Sequence[str],
    observed_urls: Sequence[str],
) -> bool:
    required = {
        normalized
        for value in required_target_urls
        if (normalized := _canonical_target_url(value)) is not None
    }
    if not required:
        return True
    observed = {
        normalized
        for value in observed_urls
        if (normalized := _canonical_target_url(value)) is not None
    }
    # Every distinct supplied entry is part of the frozen target contract.
    # Requiring the complete set prevents a trial from proving only one easy
    # listing while silently skipping the other entry shapes.
    return required <= observed


def _canonical_target_url(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return canonical_wire_url(value.strip())
    except (TypeError, ValueError):
        return None


def _contains_failure(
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


class _ExclusiveLeaseScope:
    def __init__(
        self,
        lease: GateLease,
        quarantine: ExecutionGateQuarantine,
    ) -> None:
        self._lease = lease
        self._quarantine = quarantine

    def __enter__(self) -> GateLease:
        if self._quarantine.poisoned:
            self._quarantine.poison_and_hold(None, self._lease)
            raise ValidationGateUnavailable("global execution is quarantined")
        try:
            return self._lease.__enter__()
        except BaseException as failure:
            self._quarantine.poison_and_hold(failure, self._lease)
            raise

    def __exit__(
        self,
        exc_type: object,
        exc: BaseException | None,
        traceback: object,
    ) -> None:
        if self._quarantine.poisoned or (
            exc is not None and _exception_contains(exc, ExecutionBoundaryUnknown)
        ):
            self._quarantine.poison_and_hold(exc, self._lease)
            return
        try:
            self._lease.release()
        except BaseException as failure:
            self._quarantine.poison_and_hold(failure, self._lease)
            raise


def _exclusive_lease_scope(
    lease: GateLease,
    quarantine: ExecutionGateQuarantine,
) -> _ExclusiveLeaseScope:
    return _ExclusiveLeaseScope(lease, quarantine)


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


def _raise_failures(failures: list[BaseException]) -> None:
    if not failures:
        return
    if len(failures) == 1:
        failure = failures[0]
        raise failure.with_traceback(failure.__traceback__)
    if all(isinstance(failure, Exception) for failure in failures):
        group: BaseException = ExceptionGroup(
            "Site-AI lifecycle validation and cleanup failed",
            [failure for failure in failures if isinstance(failure, Exception)],
        )
    else:
        group = BaseExceptionGroup(
            "Site-AI lifecycle validation and cleanup failed",
            failures,
        )
    for failure in failures:
        trace = invocation_trace_from_failure(failure)
        if trace:
            try:
                setattr(group, _INVOCATION_TRACE_ATTRIBUTE, trace)
            except BaseException:
                pass
            break
    raise group


__all__ = [
    "AcceptedPrepareFailed",
    "ActivationCommitOutcomeUnknown",
    "ActivationFenceCheck",
    "ActivationTransaction",
    "ActivationTransactionScope",
    "ContextFactory",
    "FenceCheck",
    "InvocationContext",
    "LifecycleHook",
    "TransactionScope",
    "ValidationGateUnavailable",
    "ValidationInvocation",
    "ValidationResult",
    "ValidationTargetEvidenceMissing",
    "ValidationSupervisor",
    "ValidationTransaction",
    "execute_accepted_prepare",
    "invocation_trace_from_failure",
    "validate_lifecycle",
]
