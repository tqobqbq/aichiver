"""The coordinator's in-memory dispatch state: a new-URL lane and a recrawl lane.

This module contains no database or worker code. The new lane holds
never-attempted URLs in ``(frontier_rank, url_id)`` order and restarts from
the best rank periodically so fresh high-tier discoveries overtake older
low-tier ones. The recrawl lane is an ascending-ID round over attempted URLs
with a durable completion prefix. Dispatch interleaves the lanes so about
``recrawl_share`` of selections are recrawls while both have work.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import Enum

from aichiver.integer_limits import SIGNED_INT32_MIN
from aichiver.learning.scheduling.urgency import URGENCY_MAX, UrlUrgencyState

# One below the smallest URL ID, so the empty prefix excludes no URL.
SWEEP_START_CURSOR = SIGNED_INT32_MIN - 1
NEW_LANE_START = (-1, SWEEP_START_CURSOR)


class Lane(Enum):
    NEW = "new"
    RECRAWL = "recrawl"


@dataclass(frozen=True, slots=True)
class FrontierRoundStats:
    """Recrawl-scan counters that adapt the next round's threshold."""

    threshold_round: int
    recovered_round: bool = False
    considered_count: int = 0
    selected_count: int = 0

    def observe(self, *, considered: int, selected: int) -> FrontierRoundStats:
        return replace(
            self,
            considered_count=self.considered_count + considered,
            selected_count=self.selected_count + selected,
        )


@dataclass(frozen=True, slots=True)
class FrontierSweepPolicy:
    """Recrawl urgency port injected by composition."""

    urgency_policy_state: str
    threshold_initial: int
    fetch_urgency: Callable[[UrlUrgencyState], int]
    next_threshold: Callable[[FrontierRoundStats], int]


RECRAWL_ALL_POLICY = FrontierSweepPolicy(
    urgency_policy_state='{"mode":"recrawl-all-v1"}',
    threshold_initial=0,
    fetch_urgency=lambda _facts: URGENCY_MAX,
    next_threshold=lambda _stats: 0,
)


@dataclass(frozen=True, slots=True)
class FrontierSelection:
    """One dispatched URL, its lane and the recrawl round it was selected in."""

    url_id: int
    sweep_started_at: int
    lane: Lane


class FrontierCoordinatorState:
    """One leader's lossable queues, new-lane position and recrawl prefix."""

    def __init__(
        self, *, durable_cursor: int, sweep_started_at: int, fixed_tail: int,
        threshold_round: int, urgency_policy_state: str, recrawl_share: float,
        recovered_round: bool = False,
    ) -> None:
        self.sweep_started_at = sweep_started_at
        self.fixed_tail = fixed_tail
        self.scan_cursor = self.safe_cursor = self.durable_cursor = durable_cursor
        self.round_stats = FrontierRoundStats(threshold_round, recovered_round)
        self.urgency_policy_state = urgency_policy_state
        self.recrawl_share = recrawl_share
        self.new_cursor = NEW_LANE_START
        self.new_exhausted = False
        self.new_started_monotonic: float | None = None
        self._queues = {Lane.NEW: deque(), Lane.RECRAWL: deque()}
        self._queued: dict[int, Lane] = {}
        self._prioritized: set[int] = set()
        self._in_flight: dict[int, Lane] = {}
        self._recrawl_credit = 0.0
        self._defer_not_before: dict[int, float] = {}

    @property
    def threshold_round(self) -> int:
        return self.round_stats.threshold_round

    def queue_size(self, lane: Lane) -> int:
        return len(self._queues[lane])

    def in_flight_count(self, lane: Lane) -> int:
        return sum(1 for value in self._in_flight.values() if value is lane)

    @property
    def recrawl_exhausted(self) -> bool:
        """Every ID through the fixed tail is scanned and no recrawl is pending."""
        return (self.scan_cursor == self.fixed_tail and not self._queues[Lane.RECRAWL]
                and Lane.RECRAWL not in self._in_flight.values())

    def is_pending(self, url_id: int) -> bool:
        return url_id in self._queued or url_id in self._in_flight

    def restart_new_lane(self, now_monotonic: float) -> None:
        """Rescan never-attempted URLs from the best rank; drop the stale order but keep operator retries."""
        queue = self._queues[Lane.NEW]
        for url_id in queue:
            if url_id not in self._prioritized:
                del self._queued[url_id]
        self._queues[Lane.NEW] = deque(url_id for url_id in queue if url_id in self._prioritized)
        self.new_cursor = NEW_LANE_START
        self.new_exhausted = False
        self.new_started_monotonic = now_monotonic

    def observe_new_scan(
        self, rows: Sequence[tuple[int, int]], *, exhausted: bool, now_monotonic: float,
    ) -> None:
        """Append one ``(frontier_rank, url_id)``-ordered window of the new lane."""
        for _rank, url_id in rows:
            self._enqueue(Lane.NEW, url_id, now_monotonic)
        if rows:
            self.new_cursor = rows[-1]
        self.new_exhausted = exhausted

    def observe_recrawl_scan(
        self, url_ids: Sequence[int], *, scanned_through: int, considered_count: int,
        now_monotonic: float,
    ) -> None:
        """Append one ascending recrawl window of selected, not yet pending URLs."""
        for url_id in url_ids:
            self._enqueue(Lane.RECRAWL, url_id, now_monotonic)
        self.scan_cursor = scanned_through
        self.round_stats = self.round_stats.observe(considered=considered_count, selected=len(url_ids))
        self._advance_safe_cursor()

    def prioritize(self, url_id: int, *, now_monotonic: float) -> bool:
        """Put an operator-retried URL at the front of the new lane."""
        if url_id in self._in_flight or not self._defer_allows(url_id, now_monotonic):
            return False
        lane = self._queued.pop(url_id, None)
        if lane is not None:
            self._queues[lane].remove(url_id)
        self._queues[Lane.NEW].appendleft(url_id)
        self._queued[url_id] = Lane.NEW
        self._prioritized.add(url_id)
        self._advance_safe_cursor()
        return True

    def dispatch_next(self) -> FrontierSelection | None:
        new, recrawl = self._queues[Lane.NEW], self._queues[Lane.RECRAWL]
        if not new and not recrawl:
            return None
        # Capped credit: an idle lane never banks a later burst.
        self._recrawl_credit = min(1.0, self._recrawl_credit + self.recrawl_share)
        lane = Lane.RECRAWL if recrawl and (self._recrawl_credit >= 1.0 or not new) else Lane.NEW
        if lane is Lane.RECRAWL:
            self._recrawl_credit = max(0.0, self._recrawl_credit - 1.0)
        url_id = self._queues[lane].popleft()
        del self._queued[url_id]
        self._prioritized.discard(url_id)
        self._in_flight[url_id] = lane
        self._advance_safe_cursor()
        return FrontierSelection(url_id, self.sweep_started_at, lane)

    def settle(self, selection: FrontierSelection) -> None:
        """Release a selection after its settlement, exclusion or abandonment."""
        self._in_flight.pop(selection.url_id, None)
        self._advance_safe_cursor()

    def requeue(self, selection: FrontierSelection) -> None:
        """Return an interrupted selection to the front without advancing its prefix."""
        self._in_flight.pop(selection.url_id, None)
        self._queues[selection.lane].appendleft(selection.url_id)
        self._queued[selection.url_id] = selection.lane

    def defer(self, selection: FrontierSelection, *, retry_after_seconds: int, now_monotonic: float) -> None:
        """Temporarily exclude a URL and advance this round's safe prefix."""
        self._defer_not_before[selection.url_id] = now_monotonic + retry_after_seconds
        self.settle(selection)

    def start_next_sweep(
        self, *, sweep_started_at: int, fixed_tail: int, threshold_round: int, urgency_policy_state: str,
    ) -> None:
        """Install a committed recrawl rollover; the new lane and defers carry over."""
        self.sweep_started_at = sweep_started_at
        self.fixed_tail = fixed_tail
        self.round_stats = FrontierRoundStats(threshold_round)
        self.urgency_policy_state = urgency_policy_state
        self.scan_cursor = self.safe_cursor = self.durable_cursor = SWEEP_START_CURSOR
        for url_id in self._queues[Lane.RECRAWL]:
            del self._queued[url_id]
        self._queues[Lane.RECRAWL].clear()

    def _enqueue(self, lane: Lane, url_id: int, now_monotonic: float) -> None:
        if not self.is_pending(url_id) and self._defer_allows(url_id, now_monotonic):
            self._queues[lane].append(url_id)
            self._queued[url_id] = lane

    def _defer_allows(self, url_id: int, now_monotonic: float) -> bool:
        deadline = self._defer_not_before.get(url_id)
        if deadline is None:
            return True
        if now_monotonic < deadline:
            return False
        del self._defer_not_before[url_id]
        return True

    def _advance_safe_cursor(self) -> None:
        # Only scanned recrawl IDs hold the durable prefix back.
        pending = [
            url_id for source in (self._queued, self._in_flight)
            for url_id, lane in source.items() if lane is Lane.RECRAWL and url_id <= self.scan_cursor
        ]
        candidate = min(pending) - 1 if pending else self.scan_cursor
        self.safe_cursor = max(self.safe_cursor, candidate)


__all__ = [
    "NEW_LANE_START",
    "RECRAWL_ALL_POLICY",
    "SWEEP_START_CURSOR",
    "URGENCY_MAX",
    "FrontierCoordinatorState",
    "FrontierRoundStats",
    "FrontierSelection",
    "FrontierSweepPolicy",
    "Lane",
    "UrlUrgencyState",
]
