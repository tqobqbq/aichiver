"""Run due package-owned periodic tasks, then advance their plans."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from threading import Lock
from typing import Literal

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, CrawlPlan, SiteAiPackage
from aichiver.db.models.base import DATABASE_PROJECT_SECOND
from aichiver.infra.postgres_locks import CoordinatorLeadership
from aichiver.integer_limits import SIGNED_INT16_MAX
from aichiver.packages.contracts import CallDeferred, CallObservations, call_failure
from aichiver.packages.failures import bounded_call_error
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.routing import APEX_NOT_BLACKLISTED, APEX_WAITING, PACKAGE_PROCESSABLE
from aichiver.time import decode_project_second

PeriodicTaskStatus = Literal["committed", "deferred", "failed", "stale", "settlement_failed"]

_DUE = (
    select(
        CrawlPlan.id, CrawlPlan.site_ai_package_id, CrawlPlan.apex_domain_id, CrawlPlan.task_name,
        CrawlPlan.interval_seconds, CrawlPlan.schedule_version, CrawlPlan.consecutive_failures,
    )
    .join(SiteAiPackage, SiteAiPackage.id == CrawlPlan.site_ai_package_id)
    .outerjoin(ApexDomain, ApexDomain.id == CrawlPlan.apex_domain_id)
    .where(
        PACKAGE_PROCESSABLE,
        or_(CrawlPlan.apex_domain_id.is_(None), and_(
            # An apex rebound to another package no longer runs this package's plan.
            ApexDomain.site_ai_package_id == CrawlPlan.site_ai_package_id,
            ApexDomain.status == ApexDomainStatus.ACTIVE,
            APEX_NOT_BLACKLISTED,
            ~APEX_WAITING,
        )),
        CrawlPlan.enabled.is_(True),
        CrawlPlan.next_run_at <= DATABASE_PROJECT_SECOND,
    )
    .order_by(CrawlPlan.id)
    .limit(1)
)


@dataclass(frozen=True, slots=True)
class PeriodicTaskOutcome:
    plan_id: int
    site_ai_package_id: int
    apex_domain_id: int | None
    task_name: str
    status: PeriodicTaskStatus
    error: str | None = None
    reason_code: str | None = None
    retry_after_seconds: int | None = None


class PeriodicTaskRunner:
    """Reserve one due plan in memory, call it, then advance it by version CAS.

    Package effects commit in the Cell. The schedule write is a separate short
    transaction guarded only by ``schedule_version``: a task that changed its
    own plan bumped that version, so the write then matches no row ("stale").
    A failed or uncertain schedule write only releases the reservation; the
    plan is still due and runs again, so execution is at least once.
    """

    def __init__(
        self, *, package_runtime: PackageRuntime, leadership: CoordinatorLeadership,
    ) -> None:
        self.package_runtime = package_runtime
        self.leadership = leadership
        self._lock = Lock()
        self._reserved: set[int] = set()

    def run_next_due(
        self, db: Session, *, exclude_ids: Collection[int] = (), deadline_monotonic: float | None = None,
    ) -> PeriodicTaskOutcome | None:
        self._assert_leader()
        with self._lock:
            plan = db.execute(_DUE.where(CrawlPlan.id.not_in({*self._reserved, *exclude_ids}))).first()
            db.rollback()
            if plan is None:
                return None
            self._reserved.add(plan.id)
        try:
            return self._run(db, plan, deadline_monotonic)
        finally:
            with self._lock:
                self._reserved.discard(plan.id)

    def _run(self, db: Session, plan, deadline_monotonic: float | None) -> PeriodicTaskOutcome:
        error = result = None
        observations = CallObservations()
        try:
            # A plan bound to an apex names it; package-wide plans take no input.
            kwargs = {} if plan.apex_domain_id is None else {"apex_id": plan.apex_domain_id}
            result = self.package_runtime.call(
                plan.site_ai_package_id, "periodic", plan.task_name, kwargs, deadline_monotonic=deadline_monotonic, observations=observations,
            )
            if isinstance(result, CallDeferred):
                return _outcome(plan, "stale", reason_code=result.state)
        except Exception as failure:
            if call_failure(failure, observations) == "interrupted":
                return _outcome(plan, "stale", error=bounded_call_error(failure))
            error = bounded_call_error(failure)
        retry_after = None if result is None else result.retry_after_seconds
        reason_code = None if result is None else result.reason_code
        self._assert_leader()
        try:
            now = db.scalar(select(DATABASE_PROJECT_SECOND))
            changed = db.execute(
                update(CrawlPlan)
                .where(CrawlPlan.id == plan.id, CrawlPlan.schedule_version == plan.schedule_version)
                .values(
                    schedule_version=plan.schedule_version + 1,
                    last_run_at=decode_project_second(now),
                    # A deferral keeps its interval. Round the not-before bound up
                    # because the database clock above has lost fractional seconds.
                    next_run_at=decode_project_second(now + (
                        retry_after + 1 if retry_after is not None else plan.interval_seconds
                    )),
                    consecutive_failures=(
                        0 if error is None else min(plan.consecutive_failures + 1, SIGNED_INT16_MAX)
                    ),
                    last_error=error,
                )
                .execution_options(synchronize_session=False)
            ).rowcount
            db.commit()
        except Exception as failure:
            db.rollback()
            return _outcome(plan, "settlement_failed", error=bounded_call_error(failure))
        status: PeriodicTaskStatus = (
            "stale" if not changed else "failed" if error is not None
            else "deferred" if retry_after is not None else "committed"
        )
        return _outcome(plan, status, error=error, reason_code=reason_code, retry_after_seconds=retry_after)

    def _assert_leader(self) -> None:
        self.leadership.assert_held()


def _outcome(
    plan, status: PeriodicTaskStatus, *, error: str | None = None,
    reason_code: str | None = None, retry_after_seconds: int | None = None,
) -> PeriodicTaskOutcome:
    return PeriodicTaskOutcome(
        plan.id, plan.site_ai_package_id, plan.apex_domain_id, plan.task_name,
        status, error=error, reason_code=reason_code, retry_after_seconds=retry_after_seconds,
    )


__all__ = ["PeriodicTaskOutcome", "PeriodicTaskRunner", "PeriodicTaskStatus"]
