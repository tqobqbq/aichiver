"""Transaction-bound periodic controls for trusted packages."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

from aichiver.db.models import CrawlPlan
from aichiver.db.models.base import DATABASE_PROJECT_SECOND
from aichiver.time import decode_project_second


class PeriodicPlanNotFound(LookupError):
    """The package-owned plan identity does not exist."""


class PeriodicPlanConflict(RuntimeError):
    """A plan changed after the helper read its schedule version."""


@dataclass(frozen=True, slots=True)
class PeriodicPlanView:
    """The scheduling fields visible to package code after one helper call."""

    plan_id: int
    package_id: int
    apex_id: int | None
    name: str
    interval_seconds: int
    enabled: bool
    schedule_version: int
    next_run_at: datetime


class DirectPeriodicControl:
    """Implement the SDK ``periodic`` module inside an operation's root transaction.

    Every command reads and writes this package's ``crawl_plans`` rows at once,
    so the whole set of changes commits or rolls back with the operation. One
    package runs one call at a time (FIFO, drain for lifecycle), and every
    update is a schedule-version CAS against the host's own settlement.
    """

    def __init__(self, session: Session, package_id: int) -> None:
        self._session = session
        self._package_id = package_id

    def register(self, name: str, interval_seconds: int, *, apex_id: int | None = None) -> PeriodicPlanView:
        """Create enabled, or update interval without changing enabled/next_run_at.

        Changes commit with this call. Use enable(run_now=False) to reschedule
        from now using the interval, or enable(run_now=True) to request a run now.
        """
        current = self._read(name, apex_id)
        if current is None:
            return _view(self._session.execute(
                insert(CrawlPlan)
                .values(
                    site_ai_package_id=self._package_id, apex_domain_id=apex_id, task_name=name,
                    interval_seconds=interval_seconds, enabled=True, schedule_version=0,
                    consecutive_failures=0, next_run_at=_now(self._session) + timedelta(seconds=interval_seconds),
                )
                .returning(*_PLAN_COLUMNS)
            ).one())
        if current.interval_seconds == interval_seconds:
            return current
        return self._update(current, interval_seconds=interval_seconds)

    def get(self, name: str, *, apex_id: int | None = None) -> PeriodicPlanView | None:
        """Read this package's exact plan identity; None means not registered."""
        return self._read(name, apex_id)

    def list(self) -> list[PeriodicPlanView]:
        """List all plans owned by this package, including disabled/apex-bound plans."""
        self._session.flush()
        return [_view(row) for row in self._session.execute(
            select(*_PLAN_COLUMNS)
            .where(CrawlPlan.site_ai_package_id == self._package_id)
            .order_by(CrawlPlan.id)
        )]

    def unregister(self, name: str, *, apex_id: int | None = None) -> None:
        current = self._read(name, apex_id)
        if current is not None and not self._session.execute(
            delete(CrawlPlan).where(
                CrawlPlan.id == current.plan_id, CrawlPlan.schedule_version == current.schedule_version,
            )
        ).rowcount:
            raise PeriodicPlanConflict("crawl plan changed during unregister")

    def enable(self, name: str, *, apex_id: int | None = None, run_now: bool = True) -> PeriodicPlanView:
        current = self._require(name, apex_id)
        now = _now(self._session)
        next_run = now if run_now else now + timedelta(seconds=current.interval_seconds)
        if current.enabled and current.next_run_at == next_run:
            return current
        return self._update(current, enabled=True, next_run_at=next_run)

    def disable(self, name: str, *, apex_id: int | None = None) -> PeriodicPlanView:
        current = self._require(name, apex_id)
        return current if not current.enabled else self._update(current, enabled=False)

    def _read(self, name: str, apex_id: int | None) -> PeriodicPlanView | None:
        self._session.flush()
        row = self._session.execute(
            select(*_PLAN_COLUMNS).where(
                CrawlPlan.site_ai_package_id == self._package_id,
                CrawlPlan.task_name == name,
                CrawlPlan.apex_domain_id.is_(None) if apex_id is None else CrawlPlan.apex_domain_id == apex_id,
            )
        ).one_or_none()
        return None if row is None else _view(row)

    def _require(self, name: str, apex_id: int | None) -> PeriodicPlanView:
        current = self._read(name, apex_id)
        if current is None:
            raise PeriodicPlanNotFound(f"crawl plan is not registered: {name!r}")
        return current

    def _update(self, current: PeriodicPlanView, **values: object) -> PeriodicPlanView:
        row = self._session.execute(
            update(CrawlPlan)
            .where(CrawlPlan.id == current.plan_id, CrawlPlan.schedule_version == current.schedule_version)
            .values(schedule_version=current.schedule_version + 1, **values)
            .returning(*_PLAN_COLUMNS)
            .execution_options(synchronize_session=False)
        ).one_or_none()
        if row is None:
            raise PeriodicPlanConflict("crawl plan schedule version changed")
        return _view(row)


_PLAN_COLUMNS = (
    CrawlPlan.id,
    CrawlPlan.site_ai_package_id,
    CrawlPlan.apex_domain_id,
    CrawlPlan.task_name,
    CrawlPlan.interval_seconds,
    CrawlPlan.enabled,
    CrawlPlan.schedule_version,
    CrawlPlan.next_run_at,
)


def _now(session: Session) -> datetime:
    return decode_project_second(session.scalar(select(DATABASE_PROJECT_SECOND)))


def _view(row: object) -> PeriodicPlanView:
    return PeriodicPlanView(*row)


__all__ = [
    "DirectPeriodicControl",
    "PeriodicPlanConflict",
    "PeriodicPlanNotFound",
    "PeriodicPlanView",
]
