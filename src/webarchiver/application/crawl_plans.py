"""Active crawl plans: registration, due-selection, slice execution.

A site package may register 0..N plan entrypoints ("plans.py:incremental"),
each with its own period. Plan selection queries due active ids in bounded
ascending batches using a Python-supplied UTC cutoff.  The schema deliberately
has no due-time index, so sparse-due selection and the idle scheduler's
earliest-wakeup query may scan many active rows. Routed plan modules load from
disk only when selected (10^5–10^6
registered packages never sit in memory), and one **slice** runs under the
fetch/time budget.

Exception semantics are the whole platform contract (design D3):

- normal return   → one-shot plans complete (``done``); periodic plans
                    reschedule to ``now + interval (+ jitter)``
- BudgetExhausted → not a failure: commit the script's own cursor writes and
                    run again next tick (auto-continue)
- RateLimitDeferred → not a failure: commit prior cursor writes and defer the
                      next eligible time by the limiter retry duration
- other exception → roll back the slice, count toward ``degraded``
                    (``plan_degraded_after`` consecutive failures) — the
                    repair signal the rewrite flow consumes. Plan failures
                    never freeze the apex; passive archiving continues.

An in-flight frame settles through a status/schedule compare-and-swap.  If
governance paused or re-armed the row while the frame was running, the frame's
database writes are rolled back and the outcome is ``cancelled``.  Explicit
``force`` runs against non-active rows are diagnostic-only and report a
``diagnostic_*`` outcome without changing scheduler state.
"""

from __future__ import annotations

import inspect
import random
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable

from sqlalchemy import update
from sqlalchemy.orm import Session

from webarchiver.capture.budget import BudgetExhausted, slice_budget
from webarchiver.capture.politeness import RateLimitDeferred
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript, CrawlPlan
from webarchiver.script_runtime.binding import (
    ScriptRuntime,
    bind_runtime,
    commit_runtime_unit_of_work,
)
from webarchiver.script_runtime.context import ScriptContext
from webarchiver.script_runtime.loader import get_script_root, load_script_module
from webarchiver.settings import get_settings

_ENTRYPOINT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*\.py:[A-Za-z_][A-Za-z0-9_]*$")


class PlanEntrypointError(RuntimeError):
    pass


class PlanExecutionCancelled(RuntimeError):
    """An optional execution/commit guard cancelled the current plan slice."""


def _default_package_dir_for(script_id: int) -> Path:
    # Deferred: site_ai.package_paths sits above this module in the layering
    # (site_ai governance imports register/pause from here at module import).
    from webarchiver.site_ai.package_paths import site_package_dir

    return site_package_dir(script_id)


def parse_entrypoint(entrypoint: str) -> tuple[str, str]:
    """Split and validate '<module>.py:<function>' (no path separators)."""
    text = str(entrypoint or "").strip()
    if not _ENTRYPOINT_RE.fullmatch(text):
        raise PlanEntrypointError(f"invalid plan entrypoint: {entrypoint!r}")
    module_file, _, func_name = text.partition(":")
    return module_file, func_name


def register_plan(
    db: Session,
    *,
    route_script_id: int,
    entrypoint: str,
    interval_seconds: int | None = None,
    now: datetime | None = None,
    rng: random.Random | None = None,
) -> CrawlPlan:
    """Idempotent upsert of one plan registration.

    A new periodic registration is spread across its own interval
    (``now + interval × uniform(0,1)``) so a million same-interval plans
    never fire in one spike. Re-registering an unchanged active plan leaves
    its schedule alone; any other re-registration (interval change, or a
    paused/degraded/done row — e.g. a rewritten package re-promoting) re-arms
    the plan fresh.
    """
    parse_entrypoint(entrypoint)
    interval = int(interval_seconds) if interval_seconds is not None else None
    if interval is not None and interval <= 0:
        raise ValueError("interval_seconds must be positive or None")
    now = now or datetime.now(UTC)
    rng = rng or random.Random()
    row = (
        db.query(CrawlPlan)
        .filter(CrawlPlan.route_script_id == int(route_script_id), CrawlPlan.entrypoint == entrypoint)
        .one_or_none()
    )
    if row is not None and row.interval_seconds == interval and row.status == "active":
        return row
    if row is None:
        row = CrawlPlan(route_script_id=int(route_script_id), entrypoint=entrypoint)
        db.add(row)
    row.interval_seconds = interval
    row.status = "active"
    row.consecutive_failures = 0
    row.last_error = None
    row.next_run_at = now + timedelta(seconds=interval * rng.random()) if interval else now
    db.flush()
    return row


def pause_plans(db: Session, *, route_script_id: int) -> int:
    """Pause active plans for a package while preserving degraded repair evidence."""
    rows = (
        db.query(CrawlPlan)
        .filter(CrawlPlan.route_script_id == int(route_script_id), CrawlPlan.status == "active")
        .all()
    )
    for row in rows:
        row.status = "paused"
    db.flush()
    return len(rows)


def pause_plans_with_publication_barrier(
    db: Session,
    *,
    route_script_id: int,
    package_dir: Path | None = None,
) -> int:
    """Pause plans while new package code selections are gated.

    The barrier remains closed through the caller's root transaction.  This
    is used by freeze/rewrite governance; direct unit-level ``pause_plans``
    remains a database-only primitive for callers that do not own package
    publication lifecycle.
    """

    from webarchiver.application.plan_process import (
        begin_package_publication,
        clear_package_publication_owner,
        finish_package_publication,
        package_publication_state,
        register_package_publication_owner,
        release_package_publication_after_transaction,
        session_owns_package_publication,
    )

    target = Path(package_dir) if package_dir is not None else _default_package_dir_for(int(route_script_id))
    # An enclosing atomic promotion may already own the gate for this target.
    # Reuse it: replacing its token would make the outer rollback/finalizer
    # unable to keep the gate closed through the root transaction.
    state = package_publication_state(target, int(route_script_id))
    if state.publishing:
        if session_owns_package_publication(db, int(route_script_id), state.token):
            return pause_plans(db, route_script_id=int(route_script_id))
        raise RuntimeError(
            f"package publication already in progress for route script {int(route_script_id)}"
        )
    token = begin_package_publication(target, int(route_script_id))
    register_package_publication_owner(db, int(route_script_id), token)
    try:
        count = pause_plans(db, route_script_id=int(route_script_id))
        release_package_publication_after_transaction(
            db,
            target,
            int(route_script_id),
            token,
        )
        return count
    except BaseException:
        finish_package_publication(target, int(route_script_id), token)
        clear_package_publication_owner(db, int(route_script_id), token)
        raise


def pause_undeclared_plans(
    db: Session,
    *,
    route_script_id: int,
    declared_entrypoints: set[str] | frozenset[str],
) -> int:
    """Pause runnable/repair rows removed from the newly approved manifest."""
    query = db.query(CrawlPlan).filter(
        CrawlPlan.route_script_id == int(route_script_id),
        CrawlPlan.status.in_(("active", "degraded")),
    )
    if declared_entrypoints:
        query = query.filter(CrawlPlan.entrypoint.notin_(sorted(declared_entrypoints)))
    rows = query.all()
    for row in rows:
        row.status = "paused"
    db.flush()
    return len(rows)


def due_plans(
    db: Session,
    *,
    now: datetime | None = None,
    limit: int = 1,
    exclude_ids: set[int] | frozenset[int] = frozenset(),
) -> list[CrawlPlan]:
    """Select due plans by a bounded, ascending-id scan.

    Manual/single-threaded ticks intentionally use the same registration-order
    semantics as ``ActivePlanScheduler``. The SQL predicate binds a Python UTC
    cutoff but candidates remain ordered by id. ``populate_existing`` refreshes
    a long-lived Session's identity-map rows after worker settlement.
    """
    if isinstance(limit, bool) or int(limit) < 1:
        return []
    due_cutoff = _as_utc(now or datetime.now(UTC))
    excluded = {int(plan_id) for plan_id in exclude_ids}
    tail = (
        db.query(CrawlPlan.id)
        .filter(CrawlPlan.status == "active")
        .order_by(CrawlPlan.id.desc())
        .limit(1)
        .scalar()
    )
    if tail is None:
        return []
    selected: list[CrawlPlan] = []
    scan_id = 0
    # Keep one manual tick finite and deterministic under concurrent
    # registration. Rows appended after this snapshot belong to the next tick,
    # matching ActivePlanScheduler's fixed round tail.
    scan_tail = int(tail)
    scan_batch_size = 256
    while scan_id < scan_tail and len(selected) < int(limit):
        rows = (
            db.query(CrawlPlan)
            .populate_existing()
            .filter(
                CrawlPlan.status == "active",
                CrawlPlan.id > scan_id,
                CrawlPlan.id <= scan_tail,
                CrawlPlan.next_run_at <= due_cutoff,
            )
            .order_by(CrawlPlan.id.asc())
            .limit(scan_batch_size)
            .all()
        )
        if not rows:
            break
        for row in rows:
            scan_id = int(row.id)
            if scan_id in excluded:
                continue
            selected.append(row)
            if len(selected) >= int(limit):
                break
    return selected


@dataclass(slots=True)
class PlanOutcome:
    plan_id: int
    route_script_id: int
    entrypoint: str
    status: str  # completed | rescheduled | continued | rate_limited | failed | degraded | cancelled | diagnostic_*
    error: str | None = None
    fetches: int = 0


@dataclass(frozen=True, slots=True)
class _PlanSnapshot:
    """Immutable identity/schedule state captured before a plan starts.

    A package freeze or manifest promotion can change a plan while its Python
    frame is still running.  Settlement uses this snapshot as a lightweight
    compare-and-swap token; no schema migration is needed, and a changed row
    cannot be overwritten by the old frame.
    """

    plan_id: int
    route_script_id: int
    entrypoint: str
    status: str
    next_run_at: datetime

    @classmethod
    def from_plan(cls, plan: CrawlPlan) -> "_PlanSnapshot":
        return cls(
            plan_id=int(plan.id),
            route_script_id=int(plan.route_script_id),
            entrypoint=str(plan.entrypoint),
            status=str(plan.status),
            next_run_at=plan.next_run_at,
        )


class PlanRunner:
    """Run one due plan slice and classify script/runtime exceptions.

    Database settlement failures still propagate because no truthful outcome
    can be returned when the schedule itself could not be persisted.  Callers
    dispatching a scheduler-selected id should set ``require_due=True``;
    explicit plan-id runs intentionally retain immediate execution semantics.
    """

    def __init__(
        self,
        *,
        settings_provider: Callable[[], object] = get_settings,
        load_script_module_fn: Callable[[str], object] = load_script_module,
        package_dir_for: Callable[[int], Path] | None = None,
        script_root_provider: Callable[[], Path] = get_script_root,
        rng: random.Random | None = None,
        commit_guard: Callable[[], object] | None = None,
    ) -> None:
        self._settings = settings_provider
        self._load_script_module = load_script_module_fn
        self._package_dir_for = package_dir_for or _default_package_dir_for
        self._script_root = script_root_provider
        self._rng = rng or random.Random()
        self._commit_guard = commit_guard

    def _commit(self, db: Session, *, runtime: ScriptRuntime | None = None) -> None:
        guard = self._commit_guard

        def guarded_commit() -> None:
            if guard is None:
                db.commit()
                return
            with guard():
                db.commit()

        if runtime is None:
            guarded_commit()
        else:
            commit_runtime_unit_of_work(db, runtime, commit=guarded_commit)

    def run_next_due(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        exclude_ids: set[int] | frozenset[int] = frozenset(),
    ) -> PlanOutcome | None:
        effective_now = _as_utc(now or datetime.now(UTC))
        plans = due_plans(db, now=effective_now, limit=1, exclude_ids=exclude_ids)
        return (
            self.run_plan(db, plans[0], require_due=True, now=effective_now)
            if plans
            else None
        )

    def run_plan_id(
        self,
        db: Session,
        plan_id: int,
        *,
        force: bool = False,
        require_due: bool = False,
        now: datetime | None = None,
    ) -> PlanOutcome:
        plan = db.get(CrawlPlan, int(plan_id))
        if plan is None:
            raise ValueError(f"crawl plan not found: {plan_id}")
        return self.run_plan(
            db,
            plan,
            force=force,
            require_due=require_due,
            now=now,
        )

    def run_plan(
        self,
        db: Session,
        plan: CrawlPlan,
        *,
        force: bool = False,
        require_due: bool = False,
        now: datetime | None = None,
    ) -> PlanOutcome:
        if require_due:
            # A scheduler passes a detached ready id.  Refresh the row before
            # importing/running user code so a package re-arm or reschedule
            # that won the race turns into a cancellation instead of an
            # out-of-window execution.  Manual plan-id runs intentionally do
            # not set this flag and retain their immediate-run semantics.
            refreshed = self._current_plan(db, int(plan.id))
            if refreshed is None:
                snapshot = _PlanSnapshot.from_plan(plan)
                return self._cancelled_outcome(
                    snapshot,
                    reason="crawl plan was deleted before its due check",
                )
            plan = refreshed
            due_at = _as_utc(now or datetime.now(UTC))
            if plan.status != "active" or _as_utc(plan.next_run_at) > due_at:
                snapshot = _PlanSnapshot.from_plan(plan)
                return self._cancelled_outcome(
                    snapshot,
                    reason="crawl plan is no longer due",
                )
        if plan.status != "active" and not force:
            raise ValueError(
                f"crawl plan {plan.id} is {plan.status!r}; pass force=True for an explicit operator override"
            )
        settings = self._settings()
        snapshot = _PlanSnapshot.from_plan(plan)
        # ``--force`` on a non-active row is an operator diagnostic run, not a
        # resume.  It may exercise the old code and commit its own cursor/data
        # writes, but it must not rewrite the scheduler's durable state.
        diagnostic = force and snapshot.status != "active"
        budget = None
        runtime = None
        try:
            fn, runtime = self._resolve_entrypoint(db, plan, require_active=not diagnostic)
            with bind_runtime(runtime):
                with slice_budget(
                    max_fetches=settings.plan_max_fetches,
                    max_seconds=settings.plan_max_seconds,
                ) as budget:
                    result = fn(ScriptContext(db=db, script_id=runtime.script_id))
                    if inspect.isawaitable(result):
                        raise PlanEntrypointError(
                            f"plan entrypoint must be synchronous: {plan.entrypoint!r}"
                        )
                runtime.url_pool.flush(db)
            if diagnostic:
                self._commit(db, runtime=runtime)
                return self._diagnostic_outcome(snapshot, status="diagnostic_succeeded", budget=budget)
            outcome = self._settle(db, snapshot, continued=False, budget=budget, commit=False)
            # Script writes, cursor updates, and the schedule transition share
            # one commit. A crash cannot leave a completed slice looking due.
            self._commit(db, runtime=runtime)
            return outcome
        except PlanExecutionCancelled as cancellation:
            db.rollback()
            return self._cancelled_outcome(snapshot, budget=budget, reason=str(cancellation))
        except RateLimitDeferred as deferred:
            # A gateway or routed capture reached an operational admission bound.
            # Preserve cursor/data progress made before the denied send, but
            # do not count an operational wait toward package degradation.
            try:
                if runtime is not None:
                    runtime.url_pool.flush(db)
                if diagnostic:
                    self._commit(db, runtime=runtime)
                    return self._diagnostic_outcome(
                        snapshot,
                        status="diagnostic_rate_limited",
                        error=str(deferred),
                        budget=budget,
                    )
                outcome = self._settle_rate_limited(
                    db,
                    snapshot,
                    deferred,
                    budget=budget,
                    commit=False,
                )
                if outcome.status != "cancelled":
                    self._commit(db, runtime=runtime)
                return outcome
            except PlanExecutionCancelled as cancellation:
                db.rollback()
                return self._cancelled_outcome(snapshot, budget=budget, reason=str(cancellation))
            except Exception as exc:
                db.rollback()
                if diagnostic:
                    return self._diagnostic_outcome(
                        snapshot,
                        status="diagnostic_failed",
                        error=f"{type(exc).__name__}: {exc}",
                        budget=budget,
                    )
                return self._settle_failure(db, snapshot, exc, settings, budget=budget)
        except BudgetExhausted as budget_exc:
            # The slice spent its budget mid-run. The script's cursor lives in
            # its own custom table, so committing here is what makes the next
            # tick a continuation instead of a restart. A sentinel raised
            # while resolving/importing the module has no runtime and is
            # treated as a failure.
            if runtime is None:
                db.rollback()
                if diagnostic:
                    return self._diagnostic_outcome(
                        snapshot,
                        status="diagnostic_failed",
                        error=f"{type(budget_exc).__name__}: {budget_exc}",
                    )
                return self._settle_failure(db, snapshot, budget_exc, settings)
            try:
                runtime.url_pool.flush(db)
                if diagnostic:
                    self._commit(db, runtime=runtime)
                    return self._diagnostic_outcome(
                        snapshot,
                        status="diagnostic_budget_exhausted",
                        budget=budget,
                    )
                outcome = self._settle(db, snapshot, continued=True, budget=budget, commit=False)
                self._commit(db, runtime=runtime)
            except PlanExecutionCancelled as cancellation:
                db.rollback()
                return self._cancelled_outcome(snapshot, budget=budget, reason=str(cancellation))
            except Exception as exc:
                db.rollback()
                if diagnostic:
                    return self._diagnostic_outcome(
                        snapshot,
                        status="diagnostic_failed",
                        error=f"{type(exc).__name__}: {exc}",
                        budget=budget,
                    )
                return self._settle_failure(db, snapshot, exc, settings, budget=budget)
            return outcome
        except Exception as exc:
            db.rollback()
            if diagnostic:
                return self._diagnostic_outcome(
                    snapshot,
                    status="diagnostic_failed",
                    error=f"{type(exc).__name__}: {exc}",
                    budget=budget,
                )
            return self._settle_failure(db, snapshot, exc, settings, budget=budget)
        except BaseException as failure:
            try:
                db.rollback()
            except BaseException as rollback_failure:
                raise BaseExceptionGroup(
                    "crawl plan execution and rollback both failed",
                    [failure, rollback_failure],
                ) from None
            raise

    # -- internals ----------------------------------------------------------

    def _resolve_entrypoint(self, db: Session, plan: CrawlPlan, *, require_active: bool = True):
        module_file, func_name = parse_entrypoint(plan.entrypoint)
        package_dir = Path(self._package_dir_for(int(plan.route_script_id))).resolve(strict=False)
        plan_path = (package_dir / module_file).resolve(strict=False)
        try:
            plan_path.relative_to(package_dir)
        except ValueError:
            raise PlanEntrypointError(f"plan entrypoint escapes its package: {plan.entrypoint!r}")
        from webarchiver.application.plan_process import (
            PackagePublicationTimeout,
            package_route_read_guard,
        )

        try:
            with package_route_read_guard(
                package_dir,
                int(plan.route_script_id),
                db=db,
            ):
                script = (
                    db.query(CrawlerScript)
                    .filter(CrawlerScript.script_path == str(plan_path))
                    .one_or_none()
                )
                if script is None:
                    raise PlanEntrypointError(f"plan script is not registered: {plan_path}")
                if require_active and (script.status != ScriptStatus.ACTIVE or not script.is_active):
                    raise PlanEntrypointError(f"plan script is not active: {plan_path}")
                module = self._load_script_module(str(plan_path))
                fn = getattr(module, func_name, None)
                if not callable(fn):
                    raise PlanEntrypointError(f"plan entrypoint function not found: {plan.entrypoint!r}")
                if inspect.iscoroutinefunction(fn) or inspect.isgeneratorfunction(fn):
                    raise PlanEntrypointError(
                        f"plan entrypoint must be a synchronous normal function: {plan.entrypoint!r}"
                    )
        except PackagePublicationTimeout as exc:
            # Publication is an operational selection gate, not evidence that
            # the plan code failed. Leave schedule/failure state untouched so a
            # later scheduler round can retry cleanly.
            raise PlanExecutionCancelled(str(exc)) from exc
        from webarchiver.script_runtime.routing import RouteResolver

        scripts_root = self._script_root()
        runtime = ScriptRuntime(
            db=db,
            script_id=int(script.id),
            script_path=str(plan_path),
            scripts_root=scripts_root,
            route_resolver=RouteResolver(scripts_root),
            defer_commit=True,
        )
        return fn, runtime

    def _settle(
        self,
        db: Session,
        snapshot: _PlanSnapshot,
        *,
        continued: bool,
        budget,
        commit: bool = True,
    ) -> PlanOutcome:
        now = datetime.now(UTC)
        values: dict[str, object] = {"last_run_at": now}
        if continued:
            values["next_run_at"] = now
            status = "continued"
        else:
            values["consecutive_failures"] = 0
            values["last_error"] = None
            plan = self._current_plan(db, snapshot.plan_id)
            if plan is None:
                db.rollback()
                return self._cancelled_outcome(snapshot, budget=budget, reason="crawl plan was deleted")
            if plan.interval_seconds is None:
                values["status"] = "done"
                status = "completed"
            else:
                interval = float(plan.interval_seconds)
                values["next_run_at"] = now + timedelta(
                    seconds=interval + interval * 0.1 * self._rng.random()
                )
                status = "rescheduled"
        db.flush()
        if not self._compare_and_swap(db, snapshot, values=values):
            # Package freeze/rewrite or another scheduler settled first.  The
            # old frame must not publish its cursor/schedule transaction over
            # that newer state.
            db.rollback()
            return self._cancelled_outcome(
                snapshot,
                budget=budget,
                reason="crawl plan changed while its slice was running",
            )
        if commit:
            self._commit(db)
        plan = self._current_plan(db, snapshot.plan_id)
        return self._outcome(plan, status, budget=budget)

    def _settle_failure(
        self,
        db: Session,
        snapshot: _PlanSnapshot,
        exc: Exception,
        settings,
        *,
        budget=None,
    ) -> PlanOutcome:
        now = datetime.now(UTC)
        plan = self._current_plan(db, snapshot.plan_id)
        if plan is None:
            return self._cancelled_outcome(snapshot, budget=budget, reason="crawl plan was deleted")
        next_failures = int(plan.consecutive_failures or 0) + 1
        last_error = f"{type(exc).__name__}: {exc}"[:500]
        retry_seconds = plan.interval_seconds or getattr(settings, "plan_failure_retry_seconds", 3600.0)
        degraded_after = int(getattr(settings, "plan_degraded_after", 5))
        status = "failed"
        values: dict[str, object] = {
            "last_run_at": now,
            "consecutive_failures": next_failures,
            "last_error": last_error,
            "next_run_at": now + timedelta(seconds=float(retry_seconds)),
        }
        if next_failures >= degraded_after:
            values["status"] = "degraded"
            status = "degraded"
        if not self._compare_and_swap(db, snapshot, values=values):
            db.rollback()
            return self._cancelled_outcome(
                snapshot,
                budget=budget,
                reason="crawl plan changed while its slice was running",
            )
        try:
            self._commit(db)
        except PlanExecutionCancelled as cancellation:
            db.rollback()
            return self._cancelled_outcome(snapshot, budget=budget, reason=str(cancellation))
        plan = self._current_plan(db, snapshot.plan_id)
        return self._outcome(plan, status, error=last_error, budget=budget)

    def _settle_rate_limited(
        self,
        db: Session,
        snapshot: _PlanSnapshot,
        deferred: RateLimitDeferred,
        *,
        budget=None,
        commit: bool = True,
    ) -> PlanOutcome:
        now = datetime.now(UTC)
        retry_seconds = max(0.0, float(deferred.decision.retry_after_seconds))
        values: dict[str, object] = {
            "last_run_at": now,
            "next_run_at": now + timedelta(seconds=retry_seconds),
        }
        if not self._compare_and_swap(db, snapshot, values=values):
            db.rollback()
            return self._cancelled_outcome(
                snapshot,
                budget=budget,
                reason="crawl plan changed while its slice was running",
            )
        if commit:
            self._commit(db)
        plan = self._current_plan(db, snapshot.plan_id)
        return self._outcome(plan, "rate_limited", error=str(deferred), budget=budget)

    @staticmethod
    def _compare_and_swap(db: Session, snapshot: _PlanSnapshot, *, values: dict[str, object]) -> bool:
        result = db.execute(
            update(CrawlPlan)
            .where(
                CrawlPlan.id == snapshot.plan_id,
                CrawlPlan.route_script_id == snapshot.route_script_id,
                CrawlPlan.entrypoint == snapshot.entrypoint,
                CrawlPlan.status == snapshot.status,
                CrawlPlan.next_run_at == snapshot.next_run_at,
            )
            .values(**values)
        )
        return result.rowcount == 1

    @staticmethod
    def _current_plan(db: Session, plan_id: int) -> CrawlPlan | None:
        return (
            db.query(CrawlPlan)
            .populate_existing()
            .filter(CrawlPlan.id == int(plan_id))
            .one_or_none()
        )

    @staticmethod
    def _cancelled_outcome(
        snapshot: _PlanSnapshot,
        *,
        budget=None,
        reason: str,
    ) -> PlanOutcome:
        return PlanOutcome(
            plan_id=snapshot.plan_id,
            route_script_id=snapshot.route_script_id,
            entrypoint=snapshot.entrypoint,
            status="cancelled",
            error=reason,
            fetches=int(budget.fetches) if budget is not None else 0,
        )

    @staticmethod
    def _diagnostic_outcome(
        snapshot: _PlanSnapshot,
        *,
        status: str,
        error: str | None = None,
        budget=None,
    ) -> PlanOutcome:
        return PlanOutcome(
            plan_id=snapshot.plan_id,
            route_script_id=snapshot.route_script_id,
            entrypoint=snapshot.entrypoint,
            status=status,
            error=error,
            fetches=int(budget.fetches) if budget is not None else 0,
        )

    @staticmethod
    def _outcome(plan: CrawlPlan, status: str, *, error: str | None = None, budget=None) -> PlanOutcome:
        return PlanOutcome(
            plan_id=int(plan.id),
            route_script_id=int(plan.route_script_id),
            entrypoint=plan.entrypoint,
            status=status,
            error=error,
            fetches=int(budget.fetches) if budget is not None else 0,
        )


__all__ = [
    "CrawlPlan",
    "PlanEntrypointError",
    "PlanExecutionCancelled",
    "PlanOutcome",
    "PlanRunner",
    "due_plans",
    "parse_entrypoint",
    "pause_plans",
    "pause_plans_with_publication_barrier",
    "pause_undeclared_plans",
    "register_plan",
]


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
