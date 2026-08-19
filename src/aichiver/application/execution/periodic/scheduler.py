"""Database adapter for package-owned periodic task scheduling.

The scheduler is intentionally small.  PostgreSQL remains the authority for
plan rows and package activity; this process owns only a disposable set of
reservations.  A reservation contains the complete scheduling baseline and a
fresh settlement token, so a worker can be retried without a durable lease.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, CrawlPlan, SiteAiPackage
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.site_ai.extensions.periodic import (
    PeriodicCoordinatorState,
    PeriodicPlanSnapshot,
    PeriodicSelection,
)
from aichiver.time import (
    decode_project_second,
    encode_project_second,
    validate_project_second,
)


class PeriodicScheduleReadError(RuntimeError):
    """A coordinator read could not be ended with a reliable rollback."""


@dataclass(frozen=True, slots=True)
class PeriodicSchedulerStatus:
    """Immutable operational view of one process-local coordinator."""

    reserved_count: int
    reserved_plan_ids: tuple[int, ...]
    has_enabled_plans: bool
    next_run_at: int | None
    last_database_now: int | None

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": "periodic-scheduler-status-v1",
            "source": "process_local_reservations",
            "reserved_count": self.reserved_count,
            "reserved_plan_ids": list(self.reserved_plan_ids),
            "has_enabled_plans": self.has_enabled_plans,
            "next_run_at": self.next_run_at,
            "last_database_now": self.last_database_now,
        }


class PeriodicScheduler:
    """Select due package-owned plans in ascending ID order.

    No row is locked while package code runs.  ``PeriodicCoordinatorState``
    gives this coordinator its in-memory reservation set; the operation
    settlement applies the durable ``schedule_version``/token CAS later.
    """

    def __init__(self, *, scan_batch_size: int = 256, token_factory=None) -> None:
        if isinstance(scan_batch_size, bool) or not isinstance(scan_batch_size, int):
            raise TypeError("scan_batch_size must be an integer")
        if scan_batch_size < 1:
            raise ValueError("scan_batch_size must be positive")
        self.scan_batch_size = scan_batch_size
        kwargs = {} if token_factory is None else {"token_factory": token_factory}
        self.state = PeriodicCoordinatorState(**kwargs)
        self._lock = RLock()
        self._has_enabled_plans = False
        self._next_run_at: int | None = None
        self._last_database_now: int | None = None

    @property
    def reserved_plan_ids(self) -> tuple[int, ...]:
        with self._lock:
            return self.state.reserved_plan_ids

    @property
    def reservation_count(self) -> int:
        with self._lock:
            return len(self.state.reserved_plan_ids)

    @property
    def has_enabled_plans(self) -> bool:
        with self._lock:
            return self._has_enabled_plans

    def reserve_next(
        self,
        db: Session,
        *,
        database_now: int | None = None,
        exclude_ids: Iterable[int] = (),
    ) -> PeriodicSelection | None:
        """Reserve one active, enabled, due plan after a closed read.

        ``database_now`` is an explicit integer seam for deterministic tests;
        production callers leave it unset so PostgreSQL's clock is used.
        """

        excluded = _identifiers(exclude_ids)
        with self._lock:
            now = (
                validate_project_second(database_now)
                if database_now is not None
                else _database_now(db)
            )
            unavailable = set(self.state.reserved_plan_ids) | excluded
            snapshots, earliest, has_enabled = self._read_candidates(
                db,
                now=now,
                unavailable=unavailable,
            )
            self._last_database_now = now
            self._next_run_at = earliest
            self._has_enabled_plans = has_enabled
            selected = self.state.reserve_due(
                snapshots,
                database_now=now,
                max_new=1,
            )
            if selected:
                # The next scan will exclude this ID.  Keep the status hint
                # conservative until that scan has completed.
                self._has_enabled_plans = True
                return selected[0]
            return None

    def readback(
        self,
        db: Session,
        selection: PeriodicSelection,
    ) -> PeriodicPlanSnapshot | None:
        """Read the current row for operation-specific recovery."""

        if not isinstance(selection, PeriodicSelection):
            raise TypeError("selection must be PeriodicSelection")
        try:
            result = db.execute(
                select(
                    CrawlPlan.id.label("plan_id"),
                    CrawlPlan.schedule_version,
                    CrawlPlan.enabled,
                    CrawlPlan.next_run_at,
                    CrawlPlan.site_ai_package_id,
                    CrawlPlan.task_name,
                    CrawlPlan.interval_seconds,
                    CrawlPlan.apex_domain_id,
                    CrawlPlan.last_settlement_token,
                    CrawlPlan.consecutive_failures,
                ).where(CrawlPlan.id == selection.plan_id)
            )
            row = result.mappings().one_or_none()
            snapshot = _snapshot(row) if row is not None else None
            _rollback(db, "periodic readback")
            return snapshot
        except BaseException as failure:
            try:
                _rollback(db, "periodic readback failure")
            except BaseException as rollback_failure:
                raise BaseExceptionGroup(
                    "periodic readback and rollback both failed",
                    [failure, rollback_failure],
                ) from None
            raise

    def release(self, selection: PeriodicSelection) -> None:
        with self._lock:
            self.state.release(selection)

    def seconds_until_wakeup(self, *, now: datetime | None = None) -> float | None:
        with self._lock:
            scheduled = self._next_run_at
        if scheduled is None:
            return None
        if now is None:
            now_value = encode_project_second(datetime.now(UTC))
        else:
            now_value = encode_project_second(_as_utc(now))
        return max(0.0, float(scheduled - now_value))

    def status(self) -> dict[str, object]:
        with self._lock:
            status = PeriodicSchedulerStatus(
                reserved_count=len(self.state.reserved_plan_ids),
                reserved_plan_ids=self.state.reserved_plan_ids,
                has_enabled_plans=self._has_enabled_plans,
                next_run_at=self._next_run_at,
                last_database_now=self._last_database_now,
            )
        return status.as_dict()

    def _read_candidates(
        self,
        db: Session,
        *,
        now: int,
        unavailable: set[int],
    ) -> tuple[tuple[PeriodicPlanSnapshot, ...], int | None, bool]:
        now_dt = decode_project_second(now)
        try:
            due_query = (
                select(
                    CrawlPlan.id.label("plan_id"),
                    CrawlPlan.schedule_version,
                    CrawlPlan.enabled,
                    CrawlPlan.next_run_at,
                    CrawlPlan.site_ai_package_id,
                    CrawlPlan.task_name,
                    CrawlPlan.interval_seconds,
                    CrawlPlan.apex_domain_id,
                    CrawlPlan.last_settlement_token,
                    CrawlPlan.consecutive_failures,
                )
                .join(
                    SiteAiPackage,
                    SiteAiPackage.id == CrawlPlan.site_ai_package_id,
                )
                .outerjoin(
                    ApexDomain,
                    ApexDomain.id == CrawlPlan.apex_domain_id,
                )
                .where(
                    SiteAiPackage.is_active.is_(True),
                    or_(
                        CrawlPlan.apex_domain_id.is_(None),
                        ApexDomain.status == ApexDomainStatus.ACTIVE,
                    ),
                    CrawlPlan.enabled.is_(True),
                    CrawlPlan.schedule_version < SIGNED_INT32_MAX,
                    CrawlPlan.next_run_at <= now_dt,
                )
                .order_by(CrawlPlan.id.asc())
                .limit(self.scan_batch_size)
            )
            if unavailable:
                due_query = due_query.where(CrawlPlan.id.not_in(sorted(unavailable)))
            rows = tuple(db.execute(due_query).mappings().all())

            earliest_query = (
                select(CrawlPlan.next_run_at)
                .join(
                    SiteAiPackage,
                    SiteAiPackage.id == CrawlPlan.site_ai_package_id,
                )
                .outerjoin(
                    ApexDomain,
                    ApexDomain.id == CrawlPlan.apex_domain_id,
                )
                .where(
                    SiteAiPackage.is_active.is_(True),
                    or_(
                        CrawlPlan.apex_domain_id.is_(None),
                        ApexDomain.status == ApexDomainStatus.ACTIVE,
                    ),
                    CrawlPlan.enabled.is_(True),
                    CrawlPlan.schedule_version < SIGNED_INT32_MAX,
                )
                .order_by(CrawlPlan.next_run_at.asc(), CrawlPlan.id.asc())
                .limit(1)
            )
            if unavailable:
                earliest_query = earliest_query.where(
                    CrawlPlan.id.not_in(sorted(unavailable))
                )
            earliest_value = db.execute(earliest_query).scalar_one_or_none()
            # Do not mutate reservations until this read transaction is closed.
            _rollback(db, "periodic selection")
        except BaseException as failure:
            try:
                _rollback(db, "periodic selection failure")
            except BaseException as rollback_failure:
                raise BaseExceptionGroup(
                    "periodic selection and rollback both failed",
                    [failure, rollback_failure],
                ) from None
            raise
        snapshots = tuple(_snapshot(row) for row in rows)
        earliest = (
            _project_second(earliest_value) if earliest_value is not None else None
        )
        # A reserved row is still an enabled plan from the coordinator's point
        # of view.  This prevents a transient empty query from looking idle.
        has_enabled = earliest_value is not None or bool(self.state.reserved_plan_ids)
        return snapshots, earliest, has_enabled


def _database_now(db: Session) -> int:
    try:
        value = db.execute(
            select(func.aichiver_project_second(func.clock_timestamp()))
        ).scalar_one()
        return validate_project_second(int(value))
    except BaseException as failure:
        try:
            _rollback(db, "database clock read")
        except BaseException as rollback_failure:
            raise BaseExceptionGroup(
                "database clock read and rollback both failed",
                [failure, rollback_failure],
            ) from None
        raise


def _snapshot(row: Any) -> PeriodicPlanSnapshot:
    if row is None:
        raise TypeError("periodic plan row cannot be None")
    values = row if isinstance(row, Mapping) else row._mapping
    return PeriodicPlanSnapshot(
        plan_id=int(values["plan_id"]),
        schedule_version=int(values["schedule_version"]),
        enabled=bool(values["enabled"]),
        next_run_at=_project_second(values["next_run_at"]),
        site_ai_package_id=int(values["site_ai_package_id"]),
        task_name=str(values["task_name"]),
        interval_seconds=int(values["interval_seconds"]),
        apex_domain_id=(
            None if values["apex_domain_id"] is None else int(values["apex_domain_id"])
        ),
        last_settlement_token=values["last_settlement_token"],
        consecutive_failures=int(values["consecutive_failures"] or 0),
    )


def _project_second(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return validate_project_second(value)
    if isinstance(value, datetime):
        return encode_project_second(_as_utc(value))
    raise TypeError("periodic timestamp must be a ProjectSecond or datetime")


def _rollback(db: Session, operation: str) -> None:
    try:
        db.rollback()
    except BaseException as failure:
        raise PeriodicScheduleReadError(
            f"{operation} could not end its read transaction"
        ) from failure


def _identifiers(values: Iterable[int]) -> set[int]:
    result: set[int] = set()
    for value in values:
        result.add(_identifier(value, "excluded plan ID"))
    return result


def _identifier(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    if not 1 <= value <= SIGNED_INT32_MAX:
        raise ValueError(f"{label} must be in 1..{SIGNED_INT32_MAX}")
    return value


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


__all__ = [
    "PeriodicScheduleReadError",
    "PeriodicScheduler",
    "PeriodicSchedulerStatus",
]
