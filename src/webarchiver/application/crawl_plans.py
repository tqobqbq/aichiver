"""Active crawl plans: registration, due-selection, slice execution.

A site package may register 0..N plan entrypoints ("plans.py:incremental"),
each with its own period. The scheduler polls the ``(status, next_run_at)``
index, loads the routed plan module from disk only when due (10^5–10^6
registered packages never sit in memory), and runs one **slice** under the
fetch/time budget charged at the capture choke point.

Exception semantics are the whole platform contract (design D3):

- normal return   → one-shot plans complete (``done``); periodic plans
                    reschedule to ``now + interval (+ jitter)``
- BudgetExhausted → not a failure: commit the script's own cursor writes and
                    run again next tick (auto-continue)
- other exception → roll back the slice, count toward ``degraded``
                    (``plan_degraded_after`` consecutive failures) — the
                    repair signal the rewrite flow consumes. Plan failures
                    never freeze the apex; passive archiving continues.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable

from sqlalchemy.orm import Session

from webarchiver.capture.budget import BudgetExhausted, slice_budget
from webarchiver.db.models import CrawlerScript, CrawlPlan
from webarchiver.script_runtime.binding import ScriptRuntime, bind_runtime
from webarchiver.script_runtime.context import ScriptContext
from webarchiver.script_runtime.loader import get_script_root, load_script_module
from webarchiver.settings import get_settings

_ENTRYPOINT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*\.py:[A-Za-z_][A-Za-z0-9_]*$")


class PlanEntrypointError(RuntimeError):
    pass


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
    interval = int(interval_seconds) if interval_seconds else None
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
    """Pause every plan of a package (freeze/rewrite path). Returns count."""
    rows = (
        db.query(CrawlPlan)
        .filter(CrawlPlan.route_script_id == int(route_script_id), CrawlPlan.status.in_(("active", "degraded")))
        .all()
    )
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
    """Select due plans, freshest state first.

    ``populate_existing`` forces a refresh: the pool polls on a long-lived
    session whose identity map would otherwise keep serving a plan's
    pre-run ``next_run_at`` after a worker thread rescheduled it.
    """
    now = now or datetime.now(UTC)
    query = (
        db.query(CrawlPlan)
        .populate_existing()
        .filter(CrawlPlan.status == "active", CrawlPlan.next_run_at <= now)
        .order_by(CrawlPlan.next_run_at.asc(), CrawlPlan.id.asc())
    )
    if exclude_ids:
        query = query.filter(CrawlPlan.id.notin_(list(exclude_ids)))
    return query.limit(limit).all()


@dataclass(slots=True)
class PlanOutcome:
    plan_id: int
    route_script_id: int
    entrypoint: str
    status: str  # completed | rescheduled | continued | failed | degraded
    error: str | None = None
    fetches: int = 0


class PlanRunner:
    """Run one due plan slice; total — classifies every exception into an outcome."""

    def __init__(
        self,
        *,
        settings_provider: Callable[[], object] = get_settings,
        load_script_module_fn: Callable[[str], object] = load_script_module,
        package_dir_for: Callable[[int], Path] | None = None,
        script_root_provider: Callable[[], Path] = get_script_root,
        rng: random.Random | None = None,
    ) -> None:
        self._settings = settings_provider
        self._load_script_module = load_script_module_fn
        self._package_dir_for = package_dir_for or _default_package_dir_for
        self._script_root = script_root_provider
        self._rng = rng or random.Random()

    def run_next_due(self, db: Session, *, now: datetime | None = None) -> PlanOutcome | None:
        plans = due_plans(db, now=now, limit=1)
        return self.run_plan(db, plans[0]) if plans else None

    def run_plan_id(self, db: Session, plan_id: int) -> PlanOutcome:
        plan = db.get(CrawlPlan, int(plan_id))
        if plan is None:
            raise ValueError(f"crawl plan not found: {plan_id}")
        return self.run_plan(db, plan)

    def run_plan(self, db: Session, plan: CrawlPlan) -> PlanOutcome:
        settings = self._settings()
        plan_id = int(plan.id)
        budget = None
        try:
            fn, runtime = self._resolve_entrypoint(db, plan)
            with bind_runtime(runtime):
                with slice_budget(
                    max_fetches=settings.plan_max_fetches,
                    max_seconds=settings.plan_max_seconds,
                ) as budget:
                    fn(ScriptContext(db=db, script_id=runtime.script_id))
                runtime.url_pool.flush(db)
            db.commit()
        except BudgetExhausted:
            # The slice spent its budget mid-run. The script's cursor lives in
            # its own custom table, so committing here is what makes the next
            # tick a continuation instead of a restart. `runtime` is always
            # bound: the budget is only charged inside the slice.
            try:
                runtime.url_pool.flush(db)
                db.commit()
            except Exception as exc:
                db.rollback()
                return self._settle_failure(db, plan_id, exc, settings)
            return self._settle(db, plan_id, continued=True, budget=budget)
        except Exception as exc:
            db.rollback()
            return self._settle_failure(db, plan_id, exc, settings)
        return self._settle(db, plan_id, continued=False, budget=budget)

    # -- internals ----------------------------------------------------------

    def _resolve_entrypoint(self, db: Session, plan: CrawlPlan):
        module_file, func_name = parse_entrypoint(plan.entrypoint)
        package_dir = Path(self._package_dir_for(int(plan.route_script_id))).resolve(strict=False)
        plan_path = (package_dir / module_file).resolve(strict=False)
        try:
            plan_path.relative_to(package_dir)
        except ValueError:
            raise PlanEntrypointError(f"plan entrypoint escapes its package: {plan.entrypoint!r}")
        script = (
            db.query(CrawlerScript)
            .filter(CrawlerScript.script_path == str(plan_path))
            .one_or_none()
        )
        if script is None:
            raise PlanEntrypointError(f"plan script is not registered: {plan_path}")
        module = self._load_script_module(str(plan_path))
        fn = getattr(module, func_name, None)
        if not callable(fn):
            raise PlanEntrypointError(f"plan entrypoint function not found: {plan.entrypoint!r}")
        from webarchiver.script_runtime.routing import RouteResolver

        scripts_root = self._script_root()
        runtime = ScriptRuntime(
            db=db,
            script_id=int(script.id),
            script_path=str(plan_path),
            scripts_root=scripts_root,
            route_resolver=RouteResolver(scripts_root),
        )
        return fn, runtime

    def _settle(self, db: Session, plan_id: int, *, continued: bool, budget) -> PlanOutcome:
        now = datetime.now(UTC)
        plan = db.get(CrawlPlan, plan_id)
        plan.last_run_at = now
        plan.consecutive_failures = 0
        plan.last_error = None
        if continued:
            plan.next_run_at = now
            status = "continued"
        elif plan.interval_seconds is None:
            plan.status = "done"
            status = "completed"
        else:
            interval = float(plan.interval_seconds)
            plan.next_run_at = now + timedelta(seconds=interval + interval * 0.1 * self._rng.random())
            status = "rescheduled"
        db.commit()
        return self._outcome(plan, status, budget=budget)

    def _settle_failure(self, db: Session, plan_id: int, exc: Exception, settings) -> PlanOutcome:
        now = datetime.now(UTC)
        plan = db.get(CrawlPlan, plan_id)
        plan.last_run_at = now
        plan.consecutive_failures = int(plan.consecutive_failures or 0) + 1
        plan.last_error = f"{type(exc).__name__}: {exc}"[:500]
        retry_seconds = plan.interval_seconds or getattr(settings, "plan_failure_retry_seconds", 3600.0)
        plan.next_run_at = now + timedelta(seconds=float(retry_seconds))
        degraded_after = int(getattr(settings, "plan_degraded_after", 5))
        status = "failed"
        if plan.consecutive_failures >= degraded_after:
            plan.status = "degraded"
            status = "degraded"
        db.commit()
        return self._outcome(plan, status, error=plan.last_error)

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
    "PlanOutcome",
    "PlanRunner",
    "due_plans",
    "parse_entrypoint",
    "pause_plans",
    "register_plan",
]
