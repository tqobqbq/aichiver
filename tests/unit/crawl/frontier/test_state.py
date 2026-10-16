from __future__ import annotations

from aichiver.crawl.frontier.state import (
    SWEEP_START_CURSOR,
    FrontierCoordinatorState,
    FrontierRoundStats,
    FrontierSelection,
)
from aichiver.integer_limits import SIGNED_INT32_MIN


def _frontier(*, fixed_tail: int = 10, durable_cursor: int = 0) -> FrontierCoordinatorState:
    return FrontierCoordinatorState(
        durable_cursor=durable_cursor, sweep_started_at=100, fixed_tail=fixed_tail,
        threshold_round=10, urgency_policy_state="{}",
    )


def _scan(frontier: FrontierCoordinatorState, url_ids: list[int], through: int, *, now: float = 0.0) -> None:
    frontier.observe_scan(url_ids, scanned_through=through, considered_count=len(url_ids), now_monotonic=now)


def test_fifo_selection_carries_its_round() -> None:
    frontier = _frontier()
    _scan(frontier, [3, 5], 6)

    assert frontier.dispatch_next() == FrontierSelection(3, 100)
    assert frontier.dispatch_next() == FrontierSelection(5, 100)
    assert frontier.dispatch_next() is None
    assert frontier.in_flight_ids == (3, 5)


def test_out_of_order_completion_advances_only_the_contiguous_safe_prefix() -> None:
    frontier = _frontier()
    _scan(frontier, [3, 5, 7], 8)
    first, second, third = (frontier.dispatch_next() for _ in range(3))
    assert frontier.safe_cursor == 2

    frontier.settle(second)
    frontier.settle(third)
    assert frontier.safe_cursor == 2
    frontier.settle(first)
    assert frontier.safe_cursor == 8


def test_requeued_selection_returns_to_the_front_and_holds_the_prefix() -> None:
    frontier = _frontier()
    _scan(frontier, [3, 5], 6)
    selection = frontier.dispatch_next()

    frontier.requeue(selection)

    assert frontier.queue_ids == (3, 5)
    assert frontier.safe_cursor == 2
    assert frontier.dispatch_next() == selection


def test_defer_settles_the_prefix_and_excludes_the_url_until_its_deadline() -> None:
    frontier = _frontier()
    _scan(frontier, [3], 4)
    frontier.defer(frontier.dispatch_next(), retry_after_seconds=60, now_monotonic=0.0)
    assert frontier.safe_cursor == 4
    assert frontier.exhausted is False  # the tail is not scanned yet

    frontier.start_next_sweep(sweep_started_at=200, fixed_tail=4, threshold_round=10, urgency_policy_state="{}")
    _scan(frontier, [3], 4, now=30.0)
    assert frontier.queue_ids == ()
    assert frontier.enqueue_fast(3, now_monotonic=30.0) is False
    assert frontier.enqueue_fast(3, now_monotonic=61.0) is True


def test_round_is_exhausted_only_when_scanned_and_idle() -> None:
    frontier = _frontier(fixed_tail=4)
    _scan(frontier, [3], 4)
    assert not frontier.exhausted
    selection = frontier.dispatch_next()
    assert not frontier.exhausted
    frontier.settle(selection)
    assert frontier.exhausted


def test_fast_enqueue_prepends_without_duplicates_or_scan_statistics() -> None:
    frontier = _frontier()
    _scan(frontier, [3], 4)

    assert frontier.enqueue_fast(9, now_monotonic=0.0) is True
    assert frontier.enqueue_fast(9, now_monotonic=0.0) is False
    assert frontier.enqueue_fast(3, now_monotonic=0.0) is False
    assert frontier.queue_ids == (9, 3)
    assert frontier.round_stats == FrontierRoundStats(10, considered_count=1, selected_count=1)


def test_fast_ids_hold_the_safe_prefix_only_once_scanned() -> None:
    frontier = _frontier()
    frontier.enqueue_fast(9, now_monotonic=0.0)
    _scan(frontier, [], 6)
    assert frontier.safe_cursor == 6
    _scan(frontier, [], 10)
    assert frontier.safe_cursor == 8
    frontier.settle(frontier.dispatch_next())
    assert frontier.safe_cursor == 10


def test_next_sweep_starts_at_the_sentinel_below_every_url_id() -> None:
    frontier = _frontier()
    _scan(frontier, [3], 4)
    frontier.dispatch_next()

    frontier.start_next_sweep(sweep_started_at=200, fixed_tail=SIGNED_INT32_MIN, threshold_round=20, urgency_policy_state="{}")

    assert SWEEP_START_CURSOR < SIGNED_INT32_MIN
    assert frontier.scan_cursor == frontier.safe_cursor == frontier.durable_cursor == SWEEP_START_CURSOR
    assert frontier.queue_ids == frontier.in_flight_ids == ()
    assert frontier.threshold_round == 20
    _scan(frontier, [SIGNED_INT32_MIN], SIGNED_INT32_MIN)
    assert frontier.dispatch_next() == FrontierSelection(SIGNED_INT32_MIN, 200)
