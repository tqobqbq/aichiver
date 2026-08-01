"""Process-local round-robin scheduler for registered active crawl plans.

The database stores the durable schedule; this object only owns the hot
dispatch state for one scheduler process:

* due active plans are queried in ``id`` order, in bounded batches, against a
  Python-supplied UTC cutoff;
* due plan ids enter a bounded ready queue;
* the scan cursor continues after the last returned due id, so a plan that
  stays due cannot jump ahead of the rest of the round; an empty query proves
  the remaining id interval through the fixed round tail has no due row;
* after a complete round with no dispatchable due plan, the scheduler parks
  until the earliest eligible ``next_run_at`` (callers may periodically refresh
  that value to notice registrations made by another session).

There is deliberately no cross-process claim here.  A database must still
have only one active plan-scheduler process until claim/lease semantics are
added.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlPlan
from webarchiver.time import unix_seconds


@dataclass(frozen=True, slots=True)
class PlanSchedulerPoll:
    """Result of one attempt to fill the process-local ready queue."""

    scanned: int
    enqueued: int
    ready_count: int
    round_completed: bool
    due_seen: int
    next_run_at: datetime | None


class ActivePlanScheduler:
    """Round-robin plan scanner with a bounded ready queue.

    ``refill`` may scan several database batches so long as the ready queue has
    room.  It stops at either queue capacity or the end of the current round.
    Only detached integer ids cross into worker threads.
    """

    def __init__(self, *, ready_capacity: int, scan_batch_size: int = 256) -> None:
        if isinstance(ready_capacity, bool) or ready_capacity < 1:
            raise ValueError("ready_capacity must be >= 1")
        if isinstance(scan_batch_size, bool) or scan_batch_size < 1:
            raise ValueError("scan_batch_size must be >= 1")
        self.ready_capacity = int(ready_capacity)
        self.scan_batch_size = int(scan_batch_size)
        self._ready: deque[int] = deque()
        self._ready_ids: set[int] = set()
        self._scan_buffer: deque[int] = deque()
        self._scan_id = 0
        self._round_tail_id: int | None = None
        self._round_scanned = 0
        self._round_due_seen = 0
        self._completed_rounds = 0
        self._parked = False
        self._parked_exclude_ids: frozenset[int] = frozenset()
        self._has_active_plans = False
        self._next_run_at: datetime | None = None

    @property
    def ready_count(self) -> int:
        return len(self._ready)

    @property
    def parked(self) -> bool:
        """Whether the last complete round found no dispatchable due plan."""

        return self._parked

    @property
    def has_active_plans(self) -> bool:
        return self._has_active_plans

    @property
    def next_run_at(self) -> datetime | None:
        return self._next_run_at

    @property
    def parked_exclude_ids(self) -> frozenset[int]:
        """IDs unavailable when the last completed round was parked."""

        return self._parked_exclude_ids

    def pop_ready(self) -> int | None:
        if not self._ready:
            return None
        plan_id = self._ready.popleft()
        self._ready_ids.discard(plan_id)
        return plan_id

    def refill(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        exclude_ids: set[int] | frozenset[int] = frozenset(),
    ) -> PlanSchedulerPoll:
        """Fill available ready capacity by continuing the current id round.

        Each call binds one Python UTC due cutoff. If a full ready queue splits
        a round across calls, a later call may use a later cutoff, but ids the
        cursor already passed wait for the next round just as they did when
        future rows were filtered in Python.

        A parked scheduler first refreshes the earliest schedule. If it is
        still in the future, no id-round scan is performed. The refresh itself
        is intentionally unindexed and may inspect/sort many active rows; this
        is the accepted storage-write tradeoff of omitting a due-time index.
        """

        due_cutoff = _as_utc(now or datetime.now(UTC))
        excluded = {int(plan_id) for plan_id in exclude_ids}
        scanned = 0
        enqueued = 0
        round_completed = False
        completed_due_seen = 0

        if self._parked:
            unavailable = frozenset(excluded | self._ready_ids)
            self._refresh_next_run_at(db, exclude_ids=unavailable)
            self._parked_exclude_ids = unavailable
            if self._next_run_at is None or self._next_run_at > due_cutoff:
                return self._poll_result(
                    scanned=0,
                    enqueued=0,
                    round_completed=False,
                    due_seen=0,
                )
            self._parked = False
            self._parked_exclude_ids = frozenset()

        while len(self._ready) < self.ready_capacity:
            self._ensure_round(db)
            if not self._round_tail_id:
                completed_due_seen = self._round_due_seen
                self._complete_round(db, now=due_cutoff, exclude_ids=excluded)
                round_completed = True
                break

            if not self._scan_buffer:
                rows = (
                    db.query(CrawlPlan.id)
                    .filter(
                        CrawlPlan.status == "active",
                        CrawlPlan.id > self._scan_id,
                        # Freeze this round's membership. Without the upper
                        # bound, continuous registrations could extend one
                        # round forever and prevent low ids from rotating back
                        # into consideration.
                        CrawlPlan.id <= self._round_tail_id,
                        # Bind the coordinator's UTC cutoff. Database ``now()``
                        # may be transaction-stable and would make a long-lived
                        # scheduler session observe a stale eligibility time.
                        CrawlPlan.next_run_at <= due_cutoff,
                    )
                    .order_by(CrawlPlan.id.asc())
                    .limit(self.scan_batch_size)
                    .all()
                )
                self._scan_buffer.extend(int(plan_id) for (plan_id,) in rows)
                if not self._scan_buffer:
                    # The due predicate can hide future rows between scan_id and
                    # round_tail. An empty bounded-range query proves there is
                    # no due candidate left in that interval for this cutoff.
                    completed_due_seen = self._round_due_seen
                    self._complete_round(db, now=due_cutoff, exclude_ids=excluded)
                    round_completed = True
                    break

            while self._scan_buffer and len(self._ready) < self.ready_capacity:
                plan_id = self._scan_buffer.popleft()
                self._scan_id = plan_id
                self._round_scanned += 1
                scanned += 1
                self._round_due_seen += 1
                if plan_id in excluded or plan_id in self._ready_ids:
                    continue
                self._ready.append(plan_id)
                self._ready_ids.add(plan_id)
                enqueued += 1

        return self._poll_result(
            scanned=scanned,
            enqueued=enqueued,
            round_completed=round_completed,
            due_seen=completed_due_seen if round_completed else self._round_due_seen,
        )

    def seconds_until_wakeup(self, *, now: datetime | None = None) -> float | None:
        """Return time until the known earliest eligible active plan, or ``None``."""

        if self._next_run_at is None:
            return None
        current = _as_utc(now or datetime.now(UTC))
        return max(0.0, (self._next_run_at - current).total_seconds())

    def status(self) -> dict[str, object]:
        return {
            "profile": "active-plan-scheduler-status-v1",
            "source": "process_local_memory",
            "ready_count": len(self._ready),
            "ready_capacity": self.ready_capacity,
            "scan_batch_size": self.scan_batch_size,
            "scan_buffer_count": len(self._scan_buffer),
            "scan_id": self._scan_id,
            "round_tail_id": self._round_tail_id,
            "round_scanned": self._round_scanned,
            "round_due_seen": self._round_due_seen,
            "completed_rounds": self._completed_rounds,
            "parked": self._parked,
            "parked_exclude_ids": sorted(self._parked_exclude_ids),
            "has_active_plans": self._has_active_plans,
            "next_run_at": unix_seconds(self._next_run_at),
        }

    # -- internals ------------------------------------------------------

    def _ensure_round(self, db: Session) -> None:
        if self._round_tail_id is not None:
            return
        tail = (
            db.query(CrawlPlan.id)
            .filter(CrawlPlan.status == "active")
            .order_by(CrawlPlan.id.desc())
            .limit(1)
            .scalar()
        )
        self._round_tail_id = int(tail) if tail is not None else 0
        self._scan_id = 0
        self._round_scanned = 0
        self._round_due_seen = 0

    def _complete_round(
        self,
        db: Session,
        *,
        now: datetime,
        exclude_ids: set[int] | frozenset[int],
    ) -> None:
        self._completed_rounds += 1
        self._scan_buffer.clear()
        self._round_tail_id = None
        self._scan_id = 0
        self._round_scanned = 0
        self._round_due_seen = 0
        unavailable = frozenset(set(exclude_ids) | self._ready_ids)
        self._refresh_next_run_at(db, exclude_ids=unavailable)
        # A due row that is already ready/in-flight is not dispatchable.  Park
        # on the earliest *available* schedule so those IDs cannot trigger a
        # tight full-table rescan while a worker is busy.
        self._parked = self._next_run_at is None or self._next_run_at > now
        self._parked_exclude_ids = unavailable if self._parked else frozenset()

    def _refresh_next_run_at(
        self,
        db: Session,
        *,
        exclude_ids: set[int] | frozenset[int] = frozenset(),
    ) -> None:
        active_query = db.query(CrawlPlan.id, CrawlPlan.next_run_at).filter(
            CrawlPlan.status == "active"
        )
        if not exclude_ids:
            row = (
                active_query.order_by(CrawlPlan.next_run_at.asc(), CrawlPlan.id.asc())
                .limit(1)
                .first()
            )
            self._next_run_at = _as_utc(row[1] if row is not None else None)
            self._has_active_plans = row is not None
            return
        first_active = (
            active_query.order_by(CrawlPlan.next_run_at.asc(), CrawlPlan.id.asc())
            .limit(1)
            .first()
        )
        eligible_query = active_query
        if exclude_ids:
            eligible_query = eligible_query.filter(CrawlPlan.id.notin_(list(exclude_ids)))
        row = (
            eligible_query.order_by(CrawlPlan.next_run_at.asc(), CrawlPlan.id.asc())
            .limit(1)
            .first()
        )
        self._next_run_at = _as_utc(row[1] if row is not None else None)
        self._has_active_plans = first_active is not None

    def _poll_result(
        self,
        *,
        scanned: int,
        enqueued: int,
        round_completed: bool,
        due_seen: int,
    ) -> PlanSchedulerPoll:
        return PlanSchedulerPoll(
            scanned=scanned,
            enqueued=enqueued,
            ready_count=len(self._ready),
            round_completed=round_completed,
            due_seen=due_seen,
            next_run_at=self._next_run_at,
        )


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


__all__ = ["ActivePlanScheduler", "PlanSchedulerPoll"]
