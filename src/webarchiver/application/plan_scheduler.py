"""In-process scheduler cursor for apex-owned crawl plans.

The database owns plan identity and schedule.  This object owns only one
process's bounded, fixed-tail scan and its completion prefix.  A selection is
tentative until :meth:`complete` is called.  :meth:`retry` puts an
indeterminate selection back in front without advancing the prefix.

The caller must enter a global shared execution gate *before* calling
:meth:`select`.  Keeping that policy outside this storage-only class makes it
impossible for the scheduler to invent a fallback gate backend.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import Literal

from sqlalchemy.orm import Session

from webarchiver.db.enums import CrawlPlanStatus
from webarchiver.db.models import CrawlPlan
from webarchiver.time import unix_seconds


@dataclass(frozen=True, slots=True)
class PlanSelection:
    """One due plan reserved in the current process-local round."""

    token: int
    plan_id: int
    apex_domain_id: int
    entrypoint: str
    interval_seconds: int | None
    status: CrawlPlanStatus
    next_run_at: datetime
    consecutive_failures: int


@dataclass(slots=True)
class _SelectionState:
    selection: PlanSelection
    claimed: bool = True
    completed: bool = False


BlockKind = Literal["maintenance", "indeterminate"]


class ActivePlanScheduler:
    """Select due IDs in fixed-tail order and advance only a completed prefix.

    Multiple worker threads may share an instance.  Database reads and state
    mutation are serialized briefly; authored code never runs under this
    lock.  Rows appended after a round tail snapshot join the next round.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._round_tail_id: int | None = None
        self._scan_id = 0
        self._round_exhausted = False
        self._next_token = 1
        self._order: deque[int] = deque()
        self._states: dict[int, _SelectionState] = {}
        self._retry: deque[int] = deque()
        self._completion_cursor = 0
        self._last_completed_cursor = 0
        self._completed_rounds = 0
        self._has_active_plans = False
        self._next_run_at: datetime | None = None
        self._last_block: BlockKind | None = None

    def select(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        exclude_ids: set[int] | frozenset[int] = frozenset(),
    ) -> PlanSelection | None:
        """Reserve the next due plan after a reliable read transaction closes.

        The scheduler mutates no cursor state until ``Session.rollback()`` has
        successfully ended the read transaction.  A database/read settlement
        failure therefore leaves the prior cursor intact and is safe to retry.
        """

        cutoff = _as_utc(now or datetime.now(UTC))
        excluded = {int(plan_id) for plan_id in exclude_ids}
        with self._lock:
            retried = self._claim_retry(excluded)
            if retried is not None:
                self._last_block = None
                return retried

            tail = self._round_tail_id
            try:
                if tail is None:
                    raw_tail = (
                        db.query(CrawlPlan.id)
                        .filter(CrawlPlan.status == CrawlPlanStatus.ACTIVE)
                        .order_by(CrawlPlan.id.desc())
                        .limit(1)
                        .scalar()
                    )
                    tail = int(raw_tail) if raw_tail is not None else 0

                query = db.query(
                    CrawlPlan.id,
                    CrawlPlan.apex_domain_id,
                    CrawlPlan.entrypoint,
                    CrawlPlan.interval_seconds,
                    CrawlPlan.status,
                    CrawlPlan.next_run_at,
                    CrawlPlan.consecutive_failures,
                ).filter(
                    CrawlPlan.status == CrawlPlanStatus.ACTIVE,
                    CrawlPlan.id > self._scan_id,
                    CrawlPlan.id <= tail,
                    CrawlPlan.next_run_at <= cutoff,
                )
                unavailable = excluded | self._reserved_plan_ids()
                if unavailable:
                    query = query.filter(CrawlPlan.id.notin_(sorted(unavailable)))
                row = query.order_by(CrawlPlan.id.asc()).limit(1).first()
                earliest = None
                has_active = True
                if row is None:
                    eligible_query = db.query(
                        CrawlPlan.id, CrawlPlan.next_run_at
                    ).filter(CrawlPlan.status == CrawlPlanStatus.ACTIVE)
                    if unavailable:
                        eligible_query = eligible_query.filter(
                            CrawlPlan.id.notin_(sorted(unavailable))
                        )
                    earliest = (
                        eligible_query.order_by(
                            CrawlPlan.next_run_at.asc(), CrawlPlan.id.asc()
                        )
                        .limit(1)
                        .first()
                    )
                    has_active = earliest is not None
                    if not has_active and unavailable:
                        has_active = (
                            db.query(CrawlPlan.id)
                            .filter(CrawlPlan.status == CrawlPlanStatus.ACTIVE)
                            .limit(1)
                            .first()
                            is not None
                        )
                db.rollback()
            except BaseException as failure:
                try:
                    db.rollback()
                except BaseException as rollback_failure:
                    raise BaseExceptionGroup(
                        "crawl-plan selection and rollback both failed",
                        [failure, rollback_failure],
                    ) from None
                raise

            self._round_tail_id = tail
            self._has_active_plans = has_active
            self._next_run_at = _as_utc(earliest[1]) if earliest is not None else None
            self._last_block = None
            if row is not None:
                plan_id = int(row[0])
                self._scan_id = plan_id
                selection = PlanSelection(
                    token=self._next_token,
                    plan_id=plan_id,
                    apex_domain_id=int(row[1]),
                    entrypoint=str(row[2]),
                    interval_seconds=(int(row[3]) if row[3] is not None else None),
                    status=row[4],
                    next_run_at=_as_utc(row[5]),
                    consecutive_failures=int(row[6] or 0),
                )
                self._next_token += 1
                self._order.append(selection.token)
                self._states[selection.token] = _SelectionState(selection)
                return selection

            # The due predicate has proved that no selectable due row remains
            # through this round's fixed tail.  The round cannot roll over
            # until all earlier selections have a truthful outcome.
            self._scan_id = tail
            self._round_exhausted = True
            self._finish_round_if_complete()
            return None

    def complete(self, selection: PlanSelection) -> None:
        """Settle a truthful run or reliable cancellation and advance prefix."""

        with self._lock:
            state = self._state_for(selection)
            if not state.claimed:
                raise RuntimeError("crawl-plan selection is not currently claimed")
            state.completed = True
            state.claimed = False
            self._discard_retry_token(selection.token)
            while self._order:
                token = self._order[0]
                prefix = self._states[token]
                if not prefix.completed:
                    break
                self._order.popleft()
                self._completion_cursor = prefix.selection.plan_id
                self._states.pop(token)
            self._finish_round_if_complete()

    def retry(self, selection: PlanSelection) -> None:
        """Make an indeterminate selection eligible again without advancing."""

        with self._lock:
            state = self._state_for(selection)
            if state.completed:
                raise RuntimeError("completed crawl-plan selection cannot be retried")
            if not state.claimed:
                return
            state.claimed = False
            if selection.token not in self._retry:
                self._retry.appendleft(selection.token)

    def note_blocked(self, kind: BlockKind) -> None:
        """Record a pre-selection gate result for operational status only."""

        if kind not in {"maintenance", "indeterminate"}:
            raise ValueError("unsupported crawl-plan block kind")
        with self._lock:
            self._last_block = kind

    @property
    def has_active_plans(self) -> bool:
        with self._lock:
            return self._has_active_plans

    @property
    def next_run_at(self) -> datetime | None:
        with self._lock:
            return self._next_run_at

    @property
    def in_flight_count(self) -> int:
        with self._lock:
            return sum(state.claimed for state in self._states.values())

    @property
    def retry_count(self) -> int:
        with self._lock:
            return len(self._retry)

    def seconds_until_wakeup(self, *, now: datetime | None = None) -> float | None:
        with self._lock:
            scheduled = self._next_run_at
        if scheduled is None:
            return None
        return max(0.0, (scheduled - _as_utc(now or datetime.now(UTC))).total_seconds())

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "profile": "active-plan-scheduler-status-v2",
                "source": "process_local_memory",
                "scan_id": self._scan_id,
                "round_tail_id": self._round_tail_id,
                "round_exhausted": self._round_exhausted,
                "completion_cursor": self._completion_cursor,
                "last_completed_cursor": self._last_completed_cursor,
                "pending_count": len(self._states),
                "in_flight_count": sum(
                    state.claimed for state in self._states.values()
                ),
                "retry_count": len(self._retry),
                "completed_rounds": self._completed_rounds,
                "has_active_plans": self._has_active_plans,
                "next_run_at": unix_seconds(self._next_run_at),
                "last_block": self._last_block,
            }

    def _claim_retry(self, excluded: set[int]) -> PlanSelection | None:
        for _ in range(len(self._retry)):
            token = self._retry.popleft()
            state = self._states.get(token)
            if state is None or state.completed:
                continue
            if state.selection.plan_id in excluded:
                self._retry.append(token)
                continue
            if state.claimed:
                continue
            state.claimed = True
            return state.selection
        return None

    def _state_for(self, selection: PlanSelection) -> _SelectionState:
        if not isinstance(selection, PlanSelection):
            raise TypeError("selection must be a PlanSelection")
        state = self._states.get(selection.token)
        if state is None or state.selection != selection:
            raise RuntimeError("crawl-plan selection is stale or foreign")
        return state

    def _reserved_plan_ids(self) -> set[int]:
        return {state.selection.plan_id for state in self._states.values()}

    def _discard_retry_token(self, token: int) -> None:
        if token in self._retry:
            self._retry = deque(value for value in self._retry if value != token)

    def _finish_round_if_complete(self) -> None:
        if not self._round_exhausted or self._order:
            return
        self._completed_rounds += 1
        self._last_completed_cursor = self._completion_cursor
        self._round_tail_id = None
        self._scan_id = 0
        self._round_exhausted = False
        self._completion_cursor = 0


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


__all__ = ["ActivePlanScheduler", "PlanSelection"]
