"""Apex-owned crawl plans routed through the current package.

Plan identity is ``(apex_domain_id, logical entrypoint)``.  An entrypoint is
request data for the fixed ``router.run(ctx, request)`` contract; it never
selects a Python file or function.

Automated execution is fail closed:

* the global shared execution gate is acquired before due selection;
* waiting/updating routes cancel the selection without touching plan attempt
  fields, then advance the scheduler's completed prefix;
* routing or database uncertainty retries the same scheduler selection and
  does not advance that prefix;
* a runnable admission retains both global and package shared leases through
  authored transaction settlement.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import math
from types import MappingProxyType

from sqlalchemy import update
from sqlalchemy.orm import Session

from webarchiver.application.plan_scheduler import ActivePlanScheduler, PlanSelection
from webarchiver.application.platform_failures import (
    exception_graph_contains,
    is_non_durable_platform_failure,
)
from webarchiver.application.routed_execution import AdmittedPackageExecution
from webarchiver.capture.politeness import RateLimitDeferred
from webarchiver.db.enums import CrawlPlanStatus
from webarchiver.db.models import ApexDomain, CrawlPlan
from webarchiver.integer_limits import (
    saturating_increment_nonnegative_signed_int16,
    validate_positive_signed_int16,
    validate_positive_signed_int32,
)
from webarchiver.route_packages.routing import (
    GlobalExecutionScope,
    RouteAdmission,
    RouteDecision,
)
from webarchiver.settings import get_settings
from webarchiver.site_ai.db_broker import PlatformResult
from webarchiver.site_ai.helper_rpc import PlanInvocationBudget

ENTRYPOINT_MAX_CHARACTERS = 200

# Scheduler-owned cooperative limits.  They are request data, not a candidate
# override: the runner validates and copies them before every invocation.
DEFAULT_PLAN_BUDGET: Mapping[str, int | float] = MappingProxyType(
    {"max_fetches": 200, "max_seconds": 300.0}
)
_PLAN_BUDGET_MAX_FETCHES = 10_000
_PLAN_BUDGET_MAX_SECONDS = 86_400.0


class PlanEntrypointError(ValueError):
    """A logical router entrypoint is empty, ambiguous, or too large."""


class PlanRoutingUnavailable(RuntimeError):
    """No reliable routing/gate decision can be made."""


class PlanMaintenance(RuntimeError):
    """The global execution gate prevented pre-selection work."""


class PlanSettlementIndeterminate(RuntimeError):
    """Database settlement is not known to be durable."""


class _PlanScheduleChanged(RuntimeError):
    """The selected plan changed before authored effects could commit."""


@dataclass(frozen=True, slots=True)
class PlanSnapshot:
    plan_id: int
    apex_domain_id: int
    entrypoint: str
    interval_seconds: int | None
    status: CrawlPlanStatus
    next_run_at: datetime
    consecutive_failures: int

    @classmethod
    def from_selection(cls, selection: PlanSelection) -> "PlanSnapshot":
        return cls(
            plan_id=selection.plan_id,
            apex_domain_id=selection.apex_domain_id,
            entrypoint=selection.entrypoint,
            interval_seconds=selection.interval_seconds,
            status=selection.status,
            next_run_at=selection.next_run_at,
            consecutive_failures=selection.consecutive_failures,
        )

    @classmethod
    def from_plan(cls, plan: CrawlPlan) -> "PlanSnapshot":
        return cls(
            plan_id=int(plan.id),
            apex_domain_id=int(plan.apex_domain_id),
            entrypoint=str(plan.entrypoint),
            interval_seconds=(
                int(plan.interval_seconds)
                if plan.interval_seconds is not None
                else None
            ),
            status=plan.status,
            next_run_at=_as_utc(plan.next_run_at),
            consecutive_failures=int(plan.consecutive_failures or 0),
        )


@dataclass(frozen=True, slots=True)
class PlanOutcome:
    plan_id: int
    apex_domain_id: int
    entrypoint: str
    package_id: int | None
    status: str
    error: str | None = None


def normalize_entrypoint(entrypoint: object) -> str:
    """Return one canonical, bounded logical router name."""

    if not isinstance(entrypoint, str):
        raise PlanEntrypointError("plan entrypoint must be text")
    if entrypoint != entrypoint.strip() or not entrypoint:
        raise PlanEntrypointError("plan entrypoint must be non-empty canonical text")
    if len(entrypoint) > ENTRYPOINT_MAX_CHARACTERS:
        raise PlanEntrypointError(
            f"plan entrypoint exceeds {ENTRYPOINT_MAX_CHARACTERS} characters"
        )
    if not entrypoint.isprintable():
        raise PlanEntrypointError("plan entrypoint cannot contain control characters")
    return entrypoint


def register_plan(
    db: Session,
    *,
    apex_domain_id: int,
    entrypoint: str,
    interval_seconds: int | None = None,
    now: datetime | None = None,
    rng: random.Random | None = None,
) -> CrawlPlan:
    """Idempotently register or re-arm one apex-owned logical plan."""

    apex_id = _positive_identifier(apex_domain_id, label="apex_domain_id")
    logical_name = normalize_entrypoint(entrypoint)
    interval = _interval(interval_seconds)
    current_time = _as_utc(now or datetime.now(UTC))
    row = (
        db.query(CrawlPlan)
        .filter(
            CrawlPlan.apex_domain_id == apex_id,
            CrawlPlan.entrypoint == logical_name,
        )
        .one_or_none()
    )
    if (
        row is not None
        and row.status is CrawlPlanStatus.ACTIVE
        and row.interval_seconds == interval
    ):
        return row
    if row is None:
        row = CrawlPlan(apex_domain_id=apex_id, entrypoint=logical_name)
        db.add(row)
    row.interval_seconds = interval
    row.status = CrawlPlanStatus.ACTIVE
    row.consecutive_failures = 0
    row.last_error = None
    row.next_run_at = (
        current_time
        if interval is None
        else current_time + timedelta(seconds=interval * (rng or random).random())
    )
    db.flush()
    return row


def pause_plans(db: Session, *, apex_domain_id: int) -> int:
    """Pause currently runnable plans for one apex."""

    apex_id = _positive_identifier(apex_domain_id, label="apex_domain_id")
    rows = (
        db.query(CrawlPlan)
        .filter(
            CrawlPlan.apex_domain_id == apex_id,
            CrawlPlan.status == CrawlPlanStatus.ACTIVE,
        )
        .all()
    )
    for row in rows:
        row.status = CrawlPlanStatus.PAUSED
    db.flush()
    return len(rows)


def due_plans(
    db: Session,
    *,
    now: datetime | None = None,
    limit: int = 1,
    exclude_ids: set[int] | frozenset[int] = frozenset(),
) -> list[CrawlPlan]:
    """Read a bounded, id-ordered due-plan page without claiming it."""

    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        return []
    query = (
        db.query(CrawlPlan)
        .populate_existing()
        .filter(
            CrawlPlan.status == CrawlPlanStatus.ACTIVE,
            CrawlPlan.next_run_at <= _as_utc(now or datetime.now(UTC)),
        )
    )
    excluded = {int(plan_id) for plan_id in exclude_ids}
    if excluded:
        query = query.filter(CrawlPlan.id.notin_(sorted(excluded)))
    return query.order_by(CrawlPlan.id.asc()).limit(limit).all()


class PlanRunner:
    """Route and transactionally settle one active-plan invocation."""

    def __init__(
        self,
        *,
        package_execution: AdmittedPackageExecution,
        scheduler: ActivePlanScheduler | None = None,
        settings_provider: Callable[[], object] = get_settings,
        rng: random.Random | None = None,
        plan_budget: Mapping[str, object] | None = None,
    ) -> None:
        if package_execution is None:
            raise TypeError("package_execution is required")
        self._package_execution = package_execution
        self.scheduler = scheduler or ActivePlanScheduler()
        self._settings = settings_provider
        self._rng = rng or random.Random()
        self._plan_budget = _normalize_plan_budget(
            DEFAULT_PLAN_BUDGET if plan_budget is None else plan_budget
        )

    @property
    def package_execution(self) -> AdmittedPackageExecution:
        return self._package_execution

    def run_next_due(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        exclude_ids: set[int] | frozenset[int] = frozenset(),
        scheduler: ActivePlanScheduler | None = None,
        global_scope: GlobalExecutionScope | None = None,
    ) -> PlanOutcome | None:
        """Select only inside the global gate, then run or reliably cancel."""

        active_scheduler = scheduler or self.scheduler
        controller = self._package_execution.admissions
        effective_now = _as_utc(now or datetime.now(UTC))
        with controller.selection_scope(global_scope=global_scope) as scope:
            if not scope.can_select:
                if scope.decision is RouteDecision.MAINTENANCE:
                    active_scheduler.note_blocked("maintenance")
                    return None
                active_scheduler.note_blocked("indeterminate")
                return None

            selection = active_scheduler.select(
                db,
                now=effective_now,
                exclude_ids=exclude_ids,
            )
            if selection is None:
                return None
            snapshot = PlanSnapshot.from_selection(selection)
            try:
                admission = scope.admit(snapshot.apex_domain_id)
                if admission.decision is RouteDecision.CANCELLED:
                    _rollback_reliably(db, "crawl-plan cancellation")
                    outcome = _cancelled_outcome(
                        snapshot,
                        package_id=admission.package_id,
                        reason=admission.reason.value,
                    )
                    _assert_cancellation_scope_active(scope)
                elif admission.decision is RouteDecision.RUN:
                    outcome = self._run_admitted(
                        db,
                        snapshot,
                        admission,
                        require_due=True,
                        now=effective_now,
                    )
                else:
                    _rollback_reliably(db, "indeterminate crawl-plan admission")
                    active_scheduler.retry(selection)
                    active_scheduler.note_blocked("indeterminate")
                    return None
                active_scheduler.complete(selection)
            except BaseException:
                active_scheduler.retry(selection)
                raise
            return outcome

    def run_plan_id(
        self,
        db: Session,
        plan_id: int,
        *,
        require_due: bool = False,
        now: datetime | None = None,
        global_scope: GlobalExecutionScope | None = None,
    ) -> PlanOutcome:
        """Run an explicit plan while preserving the same routing gates."""

        identifier = _positive_identifier(plan_id, label="plan_id")
        controller = self._package_execution.admissions
        effective_now = _as_utc(now or datetime.now(UTC))
        with controller.selection_scope(global_scope=global_scope) as scope:
            if scope.decision is RouteDecision.MAINTENANCE:
                raise PlanMaintenance("global execution gate is in maintenance")
            if not scope.can_select:
                raise PlanRoutingUnavailable("global execution gate is unavailable")
            snapshot = _read_plan_snapshot(db, identifier)
            if snapshot is None:
                raise ValueError(f"crawl plan not found: {identifier}")
            admission = scope.admit(snapshot.apex_domain_id)
            if admission.decision is RouteDecision.CANCELLED:
                _rollback_reliably(db, "crawl-plan cancellation")
                _assert_cancellation_scope_active(scope)
                return _cancelled_outcome(
                    snapshot,
                    package_id=admission.package_id,
                    reason=admission.reason.value,
                )
            if admission.decision is not RouteDecision.RUN:
                _rollback_reliably(db, "indeterminate crawl-plan admission")
                raise PlanRoutingUnavailable(admission.reason.value)
            return self._run_admitted(
                db,
                snapshot,
                admission,
                require_due=require_due,
                now=effective_now,
            )

    def _run_admitted(
        self,
        db: Session,
        snapshot: PlanSnapshot,
        admission: RouteAdmission[object],
        *,
        require_due: bool,
        now: datetime,
    ) -> PlanOutcome:
        # Start the host-owned elapsed budget at the plan router boundary,
        # before the identity/schedule recheck or any package setup work.
        plan_budget = PlanInvocationBudget.from_mapping(self._plan_budget)
        package_id = int(admission.package_id)
        current = _current_plan_with_apex(db, snapshot.plan_id)
        if current is None:
            _rollback_reliably(db, "stale crawl-plan selection")
            return _cancelled_outcome(
                snapshot,
                package_id=package_id,
                reason="plan_or_apex_missing",
            )
        plan, apex_hostname = current
        if not _same_schedule(plan, snapshot):
            _rollback_reliably(db, "changed crawl-plan selection")
            return _cancelled_outcome(
                snapshot,
                package_id=package_id,
                reason="plan_changed",
            )
        if require_due and (
            plan.status is not CrawlPlanStatus.ACTIVE or _as_utc(plan.next_run_at) > now
        ):
            _rollback_reliably(db, "no-longer-due crawl plan")
            return _cancelled_outcome(
                snapshot,
                package_id=package_id,
                reason="plan_no_longer_due",
            )
        if plan.status is not CrawlPlanStatus.ACTIVE:
            _rollback_reliably(db, "inactive crawl plan")
            raise ValueError(f"crawl plan {plan.id} is not active")

        request = {
            "kind": "plan",
            "entrypoint": snapshot.entrypoint,
            "plan_id": snapshot.plan_id,
            "apex_domain_id": snapshot.apex_domain_id,
            "apex_hostname": str(apex_hostname),
            # Copy on every dispatch so candidate code and callers cannot
            # mutate the host-owned budget across invocations.
            "budget": plan_budget.as_dict(),
        }
        # The isolated RouterExecutor owns the authored root transaction.
        # Close this scheduling read before starting it; the package/global
        # leases remain held by ``admission`` and its selection scope.
        _rollback_reliably(db, "crawl-plan pre-invocation read")
        success_status = (
            "completed" if snapshot.interval_seconds is None else "rescheduled"
        )

        def settle_in_router_transaction(transaction: object, _value: object) -> None:
            values, status = self._success_values(snapshot)
            if not _broker_compare_and_swap(transaction, snapshot, values):
                raise _PlanScheduleChanged("crawl plan changed during router execution")
            if status != success_status:
                raise AssertionError("crawl-plan success status is inconsistent")

        def continue_in_router_transaction(
            transaction: object,
            _value: object,
        ) -> None:
            if not _broker_continue_compare_and_swap(transaction, snapshot):
                raise _PlanScheduleChanged("crawl plan changed during router execution")

        try:
            result = self._package_execution.execute_admitted(
                admission,
                request,
                before_commit=settle_in_router_transaction,
                on_plan_budget_exhausted=continue_in_router_transaction,
                plan_budget=plan_budget,
            )
        except RateLimitDeferred as deferred:
            _rollback_reliably(db, "rate-limited crawl plan")
            return self._settle_rate_limit(
                db,
                snapshot,
                admission=admission,
                package_id=package_id,
                deferred=deferred,
            )
        except Exception as failure:
            _rollback_reliably(db, "failed crawl plan")
            if exception_graph_contains(failure, PlanSettlementIndeterminate):
                raise PlanSettlementIndeterminate(
                    "crawl-plan router settlement is indeterminate"
                ) from failure
            if is_non_durable_platform_failure(failure):
                raise PlanSettlementIndeterminate(
                    "crawl-plan platform execution is indeterminate"
                ) from failure
            if exception_graph_contains(failure, _PlanScheduleChanged):
                return _cancelled_outcome(
                    snapshot,
                    package_id=package_id,
                    reason="plan_changed_during_run",
                )
            return self._settle_failure(
                db,
                snapshot,
                admission=admission,
                package_id=package_id,
                failure=failure,
            )
        except BaseException as failure:
            try:
                db.rollback()
            except BaseException as rollback_failure:
                raise BaseExceptionGroup(
                    "crawl-plan execution and rollback both failed",
                    [failure, rollback_failure],
                ) from None
            raise
        else:
            return _outcome(
                snapshot,
                package_id=package_id,
                status=(
                    "continued" if result.plan_budget_exhausted else success_status
                ),
            )

    def _success_values(
        self,
        snapshot: PlanSnapshot,
    ) -> tuple[dict[str, object], str]:
        finished_at = datetime.now(UTC)
        values: dict[str, object] = {
            "last_run_at": finished_at,
            "consecutive_failures": 0,
            "last_error": None,
        }
        if snapshot.interval_seconds is None:
            values["status"] = CrawlPlanStatus.DONE
            status = "completed"
        else:
            interval = float(snapshot.interval_seconds)
            values["next_run_at"] = finished_at + timedelta(
                seconds=interval * (1.0 + 0.1 * self._rng.random())
            )
            status = "rescheduled"
        return values, status

    def _settle_rate_limit(
        self,
        db: Session,
        snapshot: PlanSnapshot,
        *,
        admission: RouteAdmission[object],
        package_id: int,
        deferred: RateLimitDeferred,
    ) -> PlanOutcome:
        finished_at = datetime.now(UTC)
        retry_after = max(0.0, float(deferred.decision.retry_after_seconds))
        _assert_admission_before_settlement(db, admission)
        if not _compare_and_swap(
            db,
            snapshot,
            {
                "last_run_at": finished_at,
                "next_run_at": finished_at + timedelta(seconds=retry_after),
            },
        ):
            _rollback_reliably(db, "changed rate-limited plan settlement")
            return _cancelled_outcome(
                snapshot,
                package_id=package_id,
                reason="plan_changed_during_run",
            )
        _assert_admission_before_settlement(db, admission)
        _commit_reliably(db)
        return _outcome(
            snapshot,
            package_id=package_id,
            status="rate_limited",
            error=_bounded_error(deferred),
        )

    def _settle_failure(
        self,
        db: Session,
        snapshot: PlanSnapshot,
        *,
        admission: RouteAdmission[object],
        package_id: int,
        failure: Exception,
    ) -> PlanOutcome:
        settings = self._settings()
        finished_at = datetime.now(UTC)
        failure_count = saturating_increment_nonnegative_signed_int16(
            snapshot.consecutive_failures,
            label="crawl plan consecutive_failures",
        )
        degraded_after = validate_positive_signed_int16(
            getattr(settings, "plan_degraded_after", 5),
            label="plan_degraded_after",
        )
        retry_seconds = float(
            snapshot.interval_seconds
            or getattr(settings, "plan_failure_retry_seconds", 3600.0)
        )
        error = _bounded_error(failure)
        values: dict[str, object] = {
            "last_run_at": finished_at,
            "next_run_at": finished_at + timedelta(seconds=max(0.0, retry_seconds)),
            "consecutive_failures": failure_count,
            "last_error": error,
        }
        status = "failed"
        if failure_count >= degraded_after:
            values["status"] = CrawlPlanStatus.DEGRADED
            status = "degraded"
        _assert_admission_before_settlement(db, admission)
        if not _compare_and_swap(db, snapshot, values):
            _rollback_reliably(db, "changed failed-plan settlement")
            return _cancelled_outcome(
                snapshot,
                package_id=package_id,
                reason="plan_changed_during_run",
            )
        _assert_admission_before_settlement(db, admission)
        _commit_reliably(db)
        return _outcome(
            snapshot,
            package_id=package_id,
            status=status,
            error=error,
        )


def _read_plan_snapshot(db: Session, plan_id: int) -> PlanSnapshot | None:
    try:
        row = (
            db.query(CrawlPlan)
            .populate_existing()
            .filter(CrawlPlan.id == plan_id)
            .one_or_none()
        )
        snapshot = PlanSnapshot.from_plan(row) if row is not None else None
        db.rollback()
        return snapshot
    except BaseException as failure:
        try:
            db.rollback()
        except BaseException as rollback_failure:
            raise BaseExceptionGroup(
                "crawl-plan read and rollback both failed",
                [failure, rollback_failure],
            ) from None
        raise


def _current_plan_with_apex(
    db: Session,
    plan_id: int,
) -> tuple[CrawlPlan, str] | None:
    row = (
        db.query(CrawlPlan, ApexDomain.apex_hostname)
        .join(ApexDomain, ApexDomain.id == CrawlPlan.apex_domain_id)
        .filter(
            CrawlPlan.id == plan_id,
            ApexDomain.is_deleted.is_(False),
        )
        .populate_existing()
        .one_or_none()
    )
    return (row[0], str(row[1])) if row is not None else None


def _same_schedule(plan: CrawlPlan, snapshot: PlanSnapshot) -> bool:
    return (
        int(plan.id) == snapshot.plan_id
        and int(plan.apex_domain_id) == snapshot.apex_domain_id
        and str(plan.entrypoint) == snapshot.entrypoint
        and plan.status is snapshot.status
        and _as_utc(plan.next_run_at) == snapshot.next_run_at
        and (int(plan.interval_seconds) if plan.interval_seconds is not None else None)
        == snapshot.interval_seconds
    )


def _broker_compare_and_swap(
    transaction: object,
    snapshot: PlanSnapshot,
    values: Mapping[str, object],
) -> bool:
    """Settle success through the router's trusted control lane."""

    execute = getattr(transaction, "control_execute", None)
    if not callable(execute):
        raise RuntimeError("router transaction has no platform settlement lane")
    result = execute(
        """
        UPDATE ONLY public.crawl_plans
        SET status = %(new_status)s,
            next_run_at = %(new_next_run_at)s,
            last_run_at = %(last_run_at)s,
            consecutive_failures = 0,
            last_error = NULL
        WHERE id = %(plan_id)s
          AND apex_domain_id = %(apex_domain_id)s
          AND entrypoint = %(entrypoint)s
          AND status = %(expected_status)s
          AND next_run_at = %(expected_next_run_at)s
          AND interval_seconds IS NOT DISTINCT FROM %(interval_seconds)s
          AND consecutive_failures = %(consecutive_failures)s
        """,
        {
            "new_status": _crawl_plan_status_code(
                values.get("status", snapshot.status)
            ),
            "new_next_run_at": values.get("next_run_at", snapshot.next_run_at),
            "last_run_at": values["last_run_at"],
            "plan_id": snapshot.plan_id,
            "apex_domain_id": snapshot.apex_domain_id,
            "entrypoint": snapshot.entrypoint,
            "expected_status": _crawl_plan_status_code(snapshot.status),
            "expected_next_run_at": snapshot.next_run_at,
            "interval_seconds": snapshot.interval_seconds,
            "consecutive_failures": snapshot.consecutive_failures,
        },
    )
    if type(result) is not PlatformResult:
        raise RuntimeError("router transaction returned an invalid settlement result")
    return result.rowcount == 1


def _broker_continue_compare_and_swap(
    transaction: object,
    snapshot: PlanSnapshot,
) -> bool:
    """Atomically retain candidate checkpoints and make the plan due next tick."""

    execute = getattr(transaction, "control_execute", None)
    if not callable(execute):
        raise RuntimeError("router transaction has no platform settlement lane")
    result = execute(
        """
        UPDATE ONLY public.crawl_plans
        SET last_run_at = %(last_run_at)s,
            next_run_at = %(next_run_at)s
        WHERE id = %(plan_id)s
          AND apex_domain_id = %(apex_domain_id)s
          AND entrypoint = %(entrypoint)s
          AND status = %(expected_status)s
          AND next_run_at = %(expected_next_run_at)s
          AND interval_seconds IS NOT DISTINCT FROM %(interval_seconds)s
          AND consecutive_failures = %(consecutive_failures)s
        """,
        {
            "last_run_at": datetime.now(UTC),
            "next_run_at": datetime.now(UTC),
            "plan_id": snapshot.plan_id,
            "apex_domain_id": snapshot.apex_domain_id,
            "entrypoint": snapshot.entrypoint,
            "expected_status": _crawl_plan_status_code(snapshot.status),
            "expected_next_run_at": snapshot.next_run_at,
            "interval_seconds": snapshot.interval_seconds,
            "consecutive_failures": snapshot.consecutive_failures,
        },
    )
    if type(result) is not PlatformResult:
        raise RuntimeError("router transaction returned an invalid settlement result")
    return result.rowcount == 1


def _compare_and_swap(
    db: Session,
    snapshot: PlanSnapshot,
    values: Mapping[str, object],
) -> bool:
    result = db.execute(
        update(CrawlPlan)
        .where(
            CrawlPlan.id == snapshot.plan_id,
            CrawlPlan.apex_domain_id == snapshot.apex_domain_id,
            CrawlPlan.entrypoint == snapshot.entrypoint,
            CrawlPlan.status == snapshot.status,
            CrawlPlan.next_run_at == snapshot.next_run_at,
            CrawlPlan.interval_seconds == snapshot.interval_seconds,
            CrawlPlan.consecutive_failures == snapshot.consecutive_failures,
        )
        .values(**dict(values))
    )
    return result.rowcount == 1


def _crawl_plan_status_code(value: CrawlPlanStatus) -> int:
    """Return the persisted SMALLINT code for trusted broker SQL."""

    return value.code


def _commit_reliably(db: Session) -> None:
    try:
        db.commit()
    except BaseException as failure:
        try:
            db.rollback()
        except BaseException as rollback_failure:
            raise BaseExceptionGroup(
                "crawl-plan commit and rollback both failed",
                [failure, rollback_failure],
            ) from None
        raise PlanSettlementIndeterminate(
            "crawl-plan commit did not produce a reliable result"
        ) from failure


def _assert_admission_before_settlement(
    db: Session,
    admission: RouteAdmission[object],
) -> None:
    """Fail closed before a plan CAS can outlive its package authorization."""

    try:
        admission.assert_active()
    except BaseException as failure:
        cause: BaseException = failure
        try:
            db.rollback()
        except BaseException as rollback_failure:
            cause = BaseExceptionGroup(
                "crawl-plan authorization and rollback both failed",
                [failure, rollback_failure],
            )
        raise PlanSettlementIndeterminate(
            "crawl-plan package authorization was lost before settlement"
        ) from cause


def _assert_cancellation_scope_active(scope: GlobalExecutionScope) -> None:
    """A cancellation is reliable only while its global read lease survives."""

    try:
        scope.assert_active()
    except BaseException as failure:
        raise PlanRoutingUnavailable(
            "crawl-plan cancellation lost its global execution authorization"
        ) from failure


def _rollback_reliably(db: Session, operation: str) -> None:
    try:
        db.rollback()
    except BaseException as failure:
        raise PlanSettlementIndeterminate(
            f"{operation} could not end its database transaction"
        ) from failure


def _cancelled_outcome(
    snapshot: PlanSnapshot,
    *,
    package_id: int | None,
    reason: str,
) -> PlanOutcome:
    return _outcome(
        snapshot,
        package_id=package_id,
        status="cancelled",
        error=reason,
    )


def _outcome(
    snapshot: PlanSnapshot,
    *,
    package_id: int | None,
    status: str,
    error: str | None = None,
) -> PlanOutcome:
    return PlanOutcome(
        plan_id=snapshot.plan_id,
        apex_domain_id=snapshot.apex_domain_id,
        entrypoint=snapshot.entrypoint,
        package_id=package_id,
        status=status,
        error=error,
    )


def _bounded_error(failure: BaseException) -> str:
    return f"{type(failure).__name__}: {failure}"[:500]


def _normalize_plan_budget(value: Mapping[str, object]) -> Mapping[str, int | float]:
    """Validate one immutable scheduler budget before exposing it to a package."""

    if not isinstance(value, Mapping) or set(value) != {
        "max_fetches",
        "max_seconds",
    }:
        raise ValueError("plan_budget must contain max_fetches and max_seconds only")
    fetches = value["max_fetches"]
    seconds = value["max_seconds"]
    if (
        isinstance(fetches, bool)
        or not isinstance(fetches, int)
        or fetches < 1
        or fetches > _PLAN_BUDGET_MAX_FETCHES
    ):
        raise ValueError(
            f"plan_budget.max_fetches must be an integer in 1..{_PLAN_BUDGET_MAX_FETCHES}"
        )
    if (
        isinstance(seconds, bool)
        or not isinstance(seconds, (int, float))
        or not math.isfinite(float(seconds))
        or seconds <= 0
        or float(seconds) > _PLAN_BUDGET_MAX_SECONDS
    ):
        raise ValueError(
            "plan_budget.max_seconds must be finite and in "
            f"(0, {int(_PLAN_BUDGET_MAX_SECONDS)}]"
        )
    return MappingProxyType(
        {"max_fetches": int(fetches), "max_seconds": float(seconds)}
    )


def _interval(value: int | None) -> int | None:
    if value is None:
        return None
    return validate_positive_signed_int32(value, label="interval_seconds")


def _positive_identifier(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


__all__ = [
    "CrawlPlan",
    "DEFAULT_PLAN_BUDGET",
    "PlanEntrypointError",
    "PlanMaintenance",
    "PlanOutcome",
    "PlanRoutingUnavailable",
    "PlanRunner",
    "PlanSettlementIndeterminate",
    "PlanSnapshot",
    "due_plans",
    "normalize_entrypoint",
    "pause_plans",
    "register_plan",
]
