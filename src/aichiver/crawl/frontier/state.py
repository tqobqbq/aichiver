"""The coordinator's in-memory dispatch state: a new-URL lane and a recrawl lane.

This module contains no database or worker code. The new lane holds
never-attempted URLs in ``(frontier_rank, url_id)`` order and restarts from
the best rank periodically so fresh high-tier discoveries overtake older
low-tier ones. The recrawl lane is an ascending-ID round over attempted URLs
with a durable completion prefix. Dispatch interleaves the lanes so about
``recrawl_share`` of selections are recrawls while both have work.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable, Mapping, Sequence, Set as AbstractSet
from dataclasses import dataclass, replace
from enum import Enum

from aichiver.integer_limits import SIGNED_INT32_MIN
from aichiver.learning.scheduling.urgency import URGENCY_MAX, UrlUrgencyState

# One below the smallest URL ID, so the empty prefix excludes no URL.
SWEEP_START_CURSOR = SIGNED_INT32_MIN - 1
NEW_LANE_START = (-1, SWEEP_START_CURSOR)
_APEX_COOLDOWN_THRESHOLD = 4
_APEX_COOLDOWN_BASE_SECONDS = 60.0
_APEX_COOLDOWN_MAX_SECONDS = 1800.0
_APEX_404_COOLDOWN_THRESHOLD = 10
_APEX_404_COOLDOWN_BASE_SECONDS = 120.0
_APEX_LOW_REL_THRESHOLD = 20
_APEX_LOW_REL_COOLDOWN_SECONDS = 300.0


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
        self._targets: dict[int, tuple[int, int]] = {}
        self._in_flight_by_apex: Counter[int] = Counter()
        self._in_flight_by_package: Counter[int] = Counter()
        self._recrawl_credit = 0.0
        self._defer_not_before: dict[int, float] = {}
        self._apex_failure_streak: Counter[int] = Counter()
        self._apex_404_streak: Counter[int] = Counter()
        self._apex_low_rel_streak: Counter[int] = Counter()
        self._apex_cooldown_until: dict[int, float] = {}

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
                self._targets.pop(url_id, None)
        self._queues[Lane.NEW] = deque(url_id for url_id in queue if url_id in self._prioritized)
        self.new_cursor = NEW_LANE_START
        self.new_exhausted = False
        self.new_started_monotonic = now_monotonic

    def observe_new_scan(
        self,
        rows: Sequence[tuple[int, int] | tuple[int, int, int, int]],
        *,
        exhausted: bool,
        now_monotonic: float,
        advance_cursor: bool = True,
    ) -> None:
        """Append one ``(frontier_rank, url_id[, package_id, apex_id])`` window of the new lane."""
        for row in rows:
            url_id = row[1]
            target = (row[2], row[3]) if len(row) >= 4 else None
            self._enqueue(Lane.NEW, url_id, now_monotonic, target=target)
        if advance_cursor:
            if rows:
                self.new_cursor = (rows[-1][0], rows[-1][1])
            self.new_exhausted = exhausted

    def observe_recrawl_scan(
        self, url_ids: Sequence[int], *, scanned_through: int, considered_count: int,
        now_monotonic: float, targets: Mapping[int, tuple[int, int]] | None = None,
    ) -> None:
        """Append one ascending recrawl window of selected, not yet pending URLs."""
        for url_id in url_ids:
            target = None if targets is None else targets.get(url_id)
            self._enqueue(Lane.RECRAWL, url_id, now_monotonic, target=target)
        self.scan_cursor = scanned_through
        self.round_stats = self.round_stats.observe(considered=considered_count, selected=len(url_ids))
        if not url_ids and self._queues[Lane.NEW]:
            # An empty recrawl batch spends its scheduled turn instead of re-scanning every dispatch.
            self._recrawl_credit = 0.0
        self._advance_safe_cursor()

    def wants_recrawl(
        self,
        *,
        busy_packages: AbstractSet[int] = frozenset(),
        excluded_apexes: AbstractSet[int] = frozenset(),
        max_in_flight_per_apex: int | None = None,
    ) -> bool:
        """Scan recrawl on round start, when its credit turn is due, or when new lane cannot dispatch."""
        if self.scan_cursor == SWEEP_START_CURSOR or self._recrawl_credit + self.recrawl_share >= 1.0:
            return True
        return not self.has_dispatchable(
            Lane.NEW,
            busy_packages=busy_packages,
            excluded_apexes=excluded_apexes,
            max_in_flight_per_apex=max_in_flight_per_apex,
        )

    def busy_apexes(self, max_in_flight_per_apex: int = 1) -> set[int]:
        return {apex_id for apex_id, count in self._in_flight_by_apex.items() if count >= max_in_flight_per_apex}

    def cooled_apexes(self, now_monotonic: float) -> set[int]:
        """Return apexes currently in consecutive-failure cooldown, pruning expired entries."""
        expired = [apex_id for apex_id, deadline in self._apex_cooldown_until.items() if deadline <= now_monotonic]
        for apex_id in expired:
            del self._apex_cooldown_until[apex_id]
        return set(self._apex_cooldown_until)

    def record_apex_outcome(
        self, apex_id: int, *, site_failure: bool, now_monotonic: float,
    ) -> float | None:
        """Track consecutive site-wide failures (DNS/network/403/410/429/5xx) and cool down failing apexes."""
        if not site_failure:
            self._apex_failure_streak.pop(apex_id, None)
            self._apex_404_streak.pop(apex_id, None)
            self._apex_cooldown_until.pop(apex_id, None)
            return None
        streak = self._apex_failure_streak[apex_id] + 1
        self._apex_failure_streak[apex_id] = streak
        if streak < _APEX_COOLDOWN_THRESHOLD:
            return None
        duration = min(
            _APEX_COOLDOWN_MAX_SECONDS,
            _APEX_COOLDOWN_BASE_SECONDS * (2.0 ** (streak - _APEX_COOLDOWN_THRESHOLD)),
        )
        self._apex_cooldown_until[apex_id] = max(self._apex_cooldown_until.get(apex_id, 0.0), now_monotonic + duration)
        self._drop_queued_apex(apex_id)
        return duration

    def record_apex_404(self, apex_id: int, *, now_monotonic: float) -> float | None:
        """Cool down domains returning long uninterrupted streaks of HTTP 404."""
        streak = self._apex_404_streak[apex_id] + 1
        self._apex_404_streak[apex_id] = streak
        if streak < _APEX_404_COOLDOWN_THRESHOLD:
            return None
        duration = min(
            _APEX_COOLDOWN_MAX_SECONDS,
            _APEX_404_COOLDOWN_BASE_SECONDS * (2.0 ** (streak - _APEX_404_COOLDOWN_THRESHOLD)),
        )
        self._apex_cooldown_until[apex_id] = max(self._apex_cooldown_until.get(apex_id, 0.0), now_monotonic + duration)
        self._drop_queued_apex(apex_id)
        return duration

    def record_apex_relevance(
        self, apex_id: int, *, low_relevance: bool, now_monotonic: float,
    ) -> float | None:
        """Softly cool down package-0 domains emitting long uninterrupted low-relevance streaks."""
        if not low_relevance:
            self._apex_low_rel_streak.pop(apex_id, None)
            return None
        streak = self._apex_low_rel_streak[apex_id] + 1
        if streak < _APEX_LOW_REL_THRESHOLD:
            self._apex_low_rel_streak[apex_id] = streak
            return None
        self._apex_low_rel_streak.pop(apex_id, None)
        duration = _APEX_LOW_REL_COOLDOWN_SECONDS
        self._apex_cooldown_until[apex_id] = max(self._apex_cooldown_until.get(apex_id, 0.0), now_monotonic + duration)
        self._drop_queued_apex(apex_id)
        return duration

    def _drop_queued_apex(self, apex_id: int) -> None:
        """Drop non-prioritized queued URLs for a newly cooled apex so queues and safe_cursor stay unblocked."""
        changed = False
        for lane in (Lane.NEW, Lane.RECRAWL):
            queue = self._queues[lane]
            kept = deque()
            for url_id in queue:
                target = self._targets.get(url_id)
                if target is not None and target[1] == apex_id and url_id not in self._prioritized:
                    self._queued.pop(url_id, None)
                    self._targets.pop(url_id, None)
                    changed = True
                else:
                    kept.append(url_id)
            self._queues[lane] = kept
        if changed:
            self._advance_safe_cursor()

    def has_dispatchable(
        self,
        lane: Lane,
        *,
        busy_packages: AbstractSet[int] = frozenset(),
        excluded_apexes: AbstractSet[int] = frozenset(),
        max_in_flight_per_apex: int | None = None,
    ) -> bool:
        return self._find_candidate(
            lane, busy_packages=busy_packages, excluded_apexes=excluded_apexes,
            max_in_flight_per_apex=max_in_flight_per_apex,
        ) is not None

    def _find_candidate(
        self,
        lane: Lane,
        *,
        busy_packages: AbstractSet[int],
        excluded_apexes: AbstractSet[int] = frozenset(),
        max_in_flight_per_apex: int | None,
    ) -> int | None:
        for url_id in self._queues[lane]:
            target = self._targets.get(url_id)
            if target is None:
                return url_id
            pkg_id, apex_id = target
            if pkg_id in busy_packages:
                continue
            if apex_id in excluded_apexes and url_id not in self._prioritized:
                continue
            if (
                max_in_flight_per_apex is not None
                and url_id not in self._prioritized
                and self._in_flight_by_apex[apex_id] >= max_in_flight_per_apex
            ):
                continue
            return url_id
        return None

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

    def dispatch_next(
        self,
        *,
        busy_packages: AbstractSet[int] = frozenset(),
        excluded_apexes: AbstractSet[int] = frozenset(),
        max_in_flight_per_apex: int | None = None,
    ) -> FrontierSelection | None:
        new, recrawl = self._queues[Lane.NEW], self._queues[Lane.RECRAWL]
        if not new and not recrawl:
            return None
        # Capped credit: an idle lane never banks a later burst.
        self._recrawl_credit = min(1.0, self._recrawl_credit + self.recrawl_share)
        preferred = (
            (Lane.RECRAWL, Lane.NEW)
            if recrawl and (self._recrawl_credit >= 1.0 or not new)
            else (Lane.NEW, Lane.RECRAWL)
        )
        chosen_lane: Lane | None = None
        url_id: int | None = None
        for limit in (max_in_flight_per_apex, None) if max_in_flight_per_apex is not None else (None,):
            for lane in preferred:
                candidate = self._find_candidate(
                    lane, busy_packages=busy_packages, excluded_apexes=excluded_apexes,
                    max_in_flight_per_apex=limit,
                )
                if candidate is not None:
                    chosen_lane, url_id = lane, candidate
                    break
            if url_id is not None:
                break
        if chosen_lane is None or url_id is None:
            return None
        if chosen_lane is Lane.RECRAWL:
            self._recrawl_credit = max(0.0, self._recrawl_credit - 1.0)
        self._queues[chosen_lane].remove(url_id)
        del self._queued[url_id]
        self._prioritized.discard(url_id)
        self._in_flight[url_id] = chosen_lane
        target = self._targets.get(url_id)
        if target is not None:
            pkg_id, apex_id = target
            self._in_flight_by_package[pkg_id] += 1
            self._in_flight_by_apex[apex_id] += 1
        self._advance_safe_cursor()
        return FrontierSelection(url_id, self.sweep_started_at, chosen_lane)

    def settle(self, selection: FrontierSelection) -> None:
        """Release a selection after its settlement, exclusion or abandonment."""
        if self._in_flight.pop(selection.url_id, None) is not None:
            self._release_target(selection.url_id, forget=True)
        self._advance_safe_cursor()

    def requeue(self, selection: FrontierSelection) -> None:
        """Return an interrupted selection to the front without advancing its prefix."""
        if self._in_flight.pop(selection.url_id, None) is not None:
            self._release_target(selection.url_id, forget=False)
        self._queues[selection.lane].appendleft(selection.url_id)
        self._queued[selection.url_id] = selection.lane

    def _release_target(self, url_id: int, *, forget: bool) -> None:
        target = self._targets.pop(url_id, None) if forget else self._targets.get(url_id)
        if target is None:
            return
        pkg_id, apex_id = target
        if self._in_flight_by_package[pkg_id] <= 1:
            self._in_flight_by_package.pop(pkg_id, None)
        else:
            self._in_flight_by_package[pkg_id] -= 1
        if self._in_flight_by_apex[apex_id] <= 1:
            self._in_flight_by_apex.pop(apex_id, None)
        else:
            self._in_flight_by_apex[apex_id] -= 1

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
            self._targets.pop(url_id, None)
        self._queues[Lane.RECRAWL].clear()

    def _enqueue(
        self, lane: Lane, url_id: int, now_monotonic: float, *, target: tuple[int, int] | None = None,
    ) -> None:
        if target is not None:
            deadline = self._apex_cooldown_until.get(target[1])
            if deadline is not None:
                if now_monotonic < deadline:
                    return
                del self._apex_cooldown_until[target[1]]
        if not self.is_pending(url_id) and self._defer_allows(url_id, now_monotonic):
            self._queues[lane].append(url_id)
            self._queued[url_id] = lane
            if target is not None:
                self._targets[url_id] = target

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
