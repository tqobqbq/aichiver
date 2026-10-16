"""One in-memory URL queue with ascending-ID scans and fast front insertion.

This module contains no database or worker code. The coordinator feeds
eligible URL IDs here in ``get_urls.id`` order and settles selections.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from aichiver.integer_limits import SIGNED_INT32_MIN
from aichiver.learning.scheduling.urgency import URGENCY_MAX, UrlUrgencyState

# One below the smallest URL ID, so the empty prefix excludes no URL.
SWEEP_START_CURSOR = SIGNED_INT32_MIN - 1


@dataclass(frozen=True, slots=True)
class FrontierRoundStats:
    """ID-scan counters; fast-feedback work never enters this value."""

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
    """Adaptive-sweep port injected by composition."""

    urgency_policy_state: str
    threshold_initial: int
    fetch_urgency: Callable[[UrlUrgencyState], int]
    next_threshold: Callable[[FrontierRoundStats], int]


PURE_ID_FRONTIER_POLICY = FrontierSweepPolicy(
    urgency_policy_state='{"mode":"pure-id-high-recall-v1"}',
    threshold_initial=0,
    fetch_urgency=lambda _facts: URGENCY_MAX,
    next_threshold=lambda _stats: 0,
)


@dataclass(frozen=True, slots=True)
class FrontierSelection:
    """One dispatched URL and the round it was selected in."""

    url_id: int
    sweep_started_at: int


class FrontierCoordinatorState:
    """One leader's lossable FIFO, fixed-tail and completion-prefix state."""

    def __init__(
        self, *, durable_cursor: int, sweep_started_at: int, fixed_tail: int,
        threshold_round: int, urgency_policy_state: str, recovered_round: bool = False,
    ) -> None:
        self.sweep_started_at = sweep_started_at
        self.fixed_tail = fixed_tail
        self.scan_cursor = self.safe_cursor = self.durable_cursor = durable_cursor
        self.round_stats = FrontierRoundStats(threshold_round, recovered_round)
        self.urgency_policy_state = urgency_policy_state
        self._queue: deque[int] = deque()
        self._queued_ids: set[int] = set()
        self._in_flight: set[int] = set()
        self._defer_not_before: dict[int, float] = {}

    @property
    def threshold_round(self) -> int:
        return self.round_stats.threshold_round

    @property
    def queue_ids(self) -> tuple[int, ...]:
        return tuple(self._queue)

    @property
    def queue_size(self) -> int:
        return len(self._queue)

    @property
    def in_flight_ids(self) -> tuple[int, ...]:
        return tuple(sorted(self._in_flight))

    @property
    def in_flight_count(self) -> int:
        return len(self._in_flight)

    @property
    def exhausted(self) -> bool:
        """Every ID through the fixed tail is scanned and nothing is pending."""
        return self.scan_cursor == self.fixed_tail and not self._queue and not self._in_flight

    def is_pending(self, url_id: int) -> bool:
        return url_id in self._queued_ids or url_id in self._in_flight

    def observe_scan(
        self, url_ids: Sequence[int], *, scanned_through: int, considered_count: int,
        now_monotonic: float,
    ) -> None:
        """Append one ascending scan window of selected, not yet pending URLs."""

        for url_id in url_ids:
            if self._defer_allows(url_id, now_monotonic):
                self._queue.append(url_id)
                self._queued_ids.add(url_id)
        self.scan_cursor = scanned_through
        self.round_stats = self.round_stats.observe(considered=considered_count, selected=len(url_ids))
        self._advance_safe_cursor()

    def dispatch_next(self) -> FrontierSelection | None:
        if not self._queue:
            return None
        url_id = self._queue.popleft()
        self._queued_ids.remove(url_id)
        self._in_flight.add(url_id)
        self._advance_safe_cursor()
        return FrontierSelection(url_id, self.sweep_started_at)

    def enqueue_fast(self, url_id: int, *, now_monotonic: float) -> bool:
        """Prepend a committed discovery without changing ID-scan statistics.

        Fast discoveries may be outside the fixed tail. Their URLs remain
        durable even if this process-local scheduling opportunity is lost.
        """

        if self.is_pending(url_id) or not self._defer_allows(url_id, now_monotonic):
            return False
        self._queue.appendleft(url_id)
        self._queued_ids.add(url_id)
        return True

    def settle(self, selection: FrontierSelection) -> None:
        """Release a selection after its settlement, exclusion or abandonment."""

        self._in_flight.discard(selection.url_id)
        self._advance_safe_cursor()

    def requeue(self, selection: FrontierSelection) -> None:
        """Return an interrupted selection to the front without advancing its prefix."""

        self._in_flight.discard(selection.url_id)
        self._queue.appendleft(selection.url_id)
        self._queued_ids.add(selection.url_id)

    def defer(self, selection: FrontierSelection, *, retry_after_seconds: int, now_monotonic: float) -> None:
        """Temporarily exclude a URL and advance this sweep's safe prefix."""

        self._defer_not_before[selection.url_id] = now_monotonic + retry_after_seconds
        self.settle(selection)

    def start_next_sweep(
        self, *, sweep_started_at: int, fixed_tail: int, threshold_round: int, urgency_policy_state: str,
    ) -> None:
        """Install a committed rollover while retaining process-local defers."""

        self.sweep_started_at = sweep_started_at
        self.fixed_tail = fixed_tail
        self.round_stats = FrontierRoundStats(threshold_round)
        self.urgency_policy_state = urgency_policy_state
        self.scan_cursor = self.safe_cursor = self.durable_cursor = SWEEP_START_CURSOR
        self._queue.clear()
        self._queued_ids.clear()
        self._in_flight.clear()

    def _defer_allows(self, url_id: int, now_monotonic: float) -> bool:
        deadline = self._defer_not_before.get(url_id)
        if deadline is None:
            return True
        if now_monotonic < deadline:
            return False
        del self._defer_not_before[url_id]
        return True

    def _advance_safe_cursor(self) -> None:
        # The safe prefix only covers IDs already scanned.  A fast-enqueued
        # URL beyond ``scan_cursor`` is settled independently and never holds
        # the prefix back; one inside it does until it settles or defers.
        pending = [url_id for url_id in (*self._queued_ids, *self._in_flight) if url_id <= self.scan_cursor]
        candidate = min(pending) - 1 if pending else self.scan_cursor
        self.safe_cursor = max(self.safe_cursor, candidate)


__all__ = [
    "PURE_ID_FRONTIER_POLICY",
    "SWEEP_START_CURSOR",
    "URGENCY_MAX",
    "FrontierCoordinatorState",
    "FrontierRoundStats",
    "FrontierSelection",
    "FrontierSweepPolicy",
    "UrlUrgencyState",
]
