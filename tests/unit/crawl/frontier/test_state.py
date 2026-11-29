from __future__ import annotations

from aichiver.crawl.frontier.state import (
    NEW_LANE_START,
    SWEEP_START_CURSOR,
    FrontierCoordinatorState,
    FrontierRoundStats,
    FrontierSelection,
    Lane,
)
from aichiver.integer_limits import SIGNED_INT32_MIN


def _frontier(*, fixed_tail: int = 10, recrawl_share: float = 0.25) -> FrontierCoordinatorState:
    return FrontierCoordinatorState(
        durable_cursor=0, sweep_started_at=100, fixed_tail=fixed_tail,
        threshold_round=10, urgency_policy_state="{}", recrawl_share=recrawl_share,
    )


def _recrawl(frontier: FrontierCoordinatorState, url_ids: list[int], through: int, *, now: float = 0.0) -> None:
    frontier.observe_recrawl_scan(url_ids, scanned_through=through, considered_count=len(url_ids), now_monotonic=now)


def _new(frontier: FrontierCoordinatorState, rows: list[tuple[int, int]], *, exhausted: bool = False) -> None:
    frontier.observe_new_scan(rows, exhausted=exhausted, now_monotonic=0.0)


def _drain(frontier: FrontierCoordinatorState) -> list[tuple[Lane, int]]:
    selections = []
    while (selection := frontier.dispatch_next()) is not None:
        selections.append((selection.lane, selection.url_id))
    return selections


def test_new_lane_keeps_rank_order_and_its_keyset_cursor() -> None:
    frontier = _frontier()
    _new(frontier, [(1, 40), (5, 7), (1001, 3)])
    assert frontier.new_cursor == (1001, 3)
    assert frontier.dispatch_next() == FrontierSelection(40, 100, Lane.NEW)
    assert [url_id for _lane, url_id in _drain(frontier)] == [7, 3]
    assert frontier.in_flight_count(Lane.NEW) == 3


def test_capped_credit_interleaves_about_the_recrawl_share() -> None:
    frontier = _frontier(recrawl_share=0.25)
    _new(frontier, [(1001, url_id) for url_id in range(100, 108)])
    _recrawl(frontier, [1, 2, 3], 5)
    lanes = [lane for lane, _url_id in _drain(frontier)]
    assert lanes[:8] == [Lane.NEW] * 3 + [Lane.RECRAWL] + [Lane.NEW] * 3 + [Lane.RECRAWL]
    assert lanes.count(Lane.RECRAWL) == 3 and len(lanes) == 11


def test_an_idle_lane_does_not_bank_a_later_burst() -> None:
    frontier = _frontier(recrawl_share=0.5)
    _new(frontier, [(1001, url_id) for url_id in range(100, 110)])
    assert {lane for lane, _url_id in _drain(frontier)} == {Lane.NEW}
    _new(frontier, [(1001, 200), (1001, 201)])
    _recrawl(frontier, [1, 2], 5)
    assert [lane for lane, _url_id in _drain(frontier)][:2] == [Lane.RECRAWL, Lane.NEW]


def test_restart_drops_the_stale_new_order_but_keeps_pending_work() -> None:
    frontier = _frontier()
    _new(frontier, [(1001, 3), (1001, 4)], exhausted=True)
    selection = frontier.dispatch_next()
    frontier.restart_new_lane(60.0)
    assert frontier.new_cursor == NEW_LANE_START and not frontier.new_exhausted
    assert frontier.queue_size(Lane.NEW) == 0 and frontier.new_started_monotonic == 60.0
    _new(frontier, [(1, 3), (1, 9), (1001, 4)])
    assert [url_id for _lane, url_id in _drain(frontier)] == [9, 4]
    assert frontier.is_pending(selection.url_id)


def test_out_of_order_recrawl_completion_advances_only_the_contiguous_safe_prefix() -> None:
    frontier = _frontier()
    _new(frontier, [(1, 1)])
    _recrawl(frontier, [3, 5, 7], 8)
    selections = [frontier.dispatch_next() for _ in range(4)]
    recrawls = [selection for selection in selections if selection.lane is Lane.RECRAWL]
    assert frontier.safe_cursor == 2

    for selection in recrawls[1:]:
        frontier.settle(selection)
    assert frontier.safe_cursor == 2
    frontier.settle(recrawls[0])
    assert frontier.safe_cursor == 8  # in-flight new-lane URLs never hold the prefix


def test_requeued_selection_returns_to_the_front_of_its_lane() -> None:
    frontier = _frontier(recrawl_share=0.0)
    _recrawl(frontier, [3, 5], 6)
    selection = frontier.dispatch_next()
    frontier.requeue(selection)
    assert frontier.queue_size(Lane.RECRAWL) == 2 and frontier.safe_cursor == 2
    assert frontier.dispatch_next() == selection


def test_prioritize_moves_a_url_to_the_front_of_the_new_lane() -> None:
    frontier = _frontier(recrawl_share=0.0)
    _new(frontier, [(1001, 20)])
    _recrawl(frontier, [3], 4)
    assert frontier.prioritize(3, now_monotonic=0.0)
    assert frontier.queue_size(Lane.RECRAWL) == 0 and frontier.safe_cursor == 4
    assert frontier.prioritize(9, now_monotonic=0.0)
    assert [url_id for _lane, url_id in _drain(frontier)] == [9, 3, 20]
    assert not frontier.prioritize(9, now_monotonic=0.0)  # already in flight


def test_restart_keeps_operator_retries_at_the_front() -> None:
    frontier = _frontier()
    _new(frontier, [(1001, 4)])
    assert frontier.prioritize(9, now_monotonic=0.0)
    frontier.restart_new_lane(60.0)
    _new(frontier, [(1, 4), (1001, 9)])
    assert [url_id for _lane, url_id in _drain(frontier)] == [9, 4]


def test_defer_settles_the_prefix_and_excludes_the_url_until_its_deadline() -> None:
    frontier = _frontier(fixed_tail=4)
    _recrawl(frontier, [3], 4)
    frontier.defer(frontier.dispatch_next(), retry_after_seconds=60, now_monotonic=0.0)
    assert frontier.safe_cursor == 4 and frontier.recrawl_exhausted

    frontier.start_next_sweep(sweep_started_at=200, fixed_tail=4, threshold_round=10, urgency_policy_state="{}")
    _recrawl(frontier, [3], 4, now=30.0)
    assert frontier.queue_size(Lane.RECRAWL) == 0
    assert not frontier.prioritize(3, now_monotonic=30.0)
    assert frontier.prioritize(3, now_monotonic=61.0)


def test_recrawl_round_is_exhausted_only_when_scanned_and_idle() -> None:
    frontier = _frontier(fixed_tail=4)
    _recrawl(frontier, [3], 4)
    assert not frontier.recrawl_exhausted
    selection = frontier.dispatch_next()
    assert not frontier.recrawl_exhausted
    frontier.settle(selection)
    assert frontier.recrawl_exhausted
    assert frontier.round_stats == FrontierRoundStats(10, considered_count=1, selected_count=1)


def test_next_sweep_resets_only_the_recrawl_lane() -> None:
    frontier = _frontier()
    _new(frontier, [(1001, 50)])
    _recrawl(frontier, [3], 4)

    frontier.start_next_sweep(sweep_started_at=200, fixed_tail=SIGNED_INT32_MIN, threshold_round=20,
                              urgency_policy_state="{}")

    assert SWEEP_START_CURSOR < SIGNED_INT32_MIN
    assert frontier.scan_cursor == frontier.safe_cursor == frontier.durable_cursor == SWEEP_START_CURSOR
    assert frontier.queue_size(Lane.RECRAWL) == 0 and frontier.queue_size(Lane.NEW) == 1
    assert frontier.threshold_round == 20
    _recrawl(frontier, [SIGNED_INT32_MIN], SIGNED_INT32_MIN)
    assert set(_drain(frontier)) == {(Lane.NEW, 50), (Lane.RECRAWL, SIGNED_INT32_MIN)}


def test_dispatch_skips_busy_packages_and_diversifies_across_apexes() -> None:
    frontier = _frontier(recrawl_share=0.0)
    # Four URLs from pkg=13/apex=100 followed by pkg=18/apex=200 and pkg=0/apex=300
    frontier.observe_new_scan(
        [(2, 1, 13, 100), (2, 2, 13, 100), (2, 3, 18, 200), (2, 4, 0, 300)],
        exhausted=False,
        now_monotonic=0.0,
    )
    first = frontier.dispatch_next(busy_packages=set(), max_in_flight_per_apex=1)
    assert first.url_id == 1
    assert frontier.busy_apexes(1) == {100}
    # pkg 13 is now saturated -> skip url 2, dispatch pkg 18 (url 3)
    second = frontier.dispatch_next(busy_packages={13}, max_in_flight_per_apex=1)
    assert second.url_id == 3
    # pkg 13 & 18 busy -> dispatch pkg 0 (url 4)
    third = frontier.dispatch_next(busy_packages={13, 18}, max_in_flight_per_apex=1)
    assert third.url_id == 4
    # Only url 2 left (pkg 13 busy) -> must NOT dispatch to saturated package
    assert frontier.dispatch_next(busy_packages={13, 18}, max_in_flight_per_apex=1) is None
    # Once pkg 13 settles, url 2 dispatches
    frontier.settle(first)
    assert frontier.dispatch_next(busy_packages={18}, max_in_flight_per_apex=1).url_id == 2


def test_apex_consecutive_failures_trigger_cooldown_and_evict_queued_urls() -> None:
    frontier = _frontier(recrawl_share=0.0)
    frontier.observe_new_scan(
        [(0, 1, 0, 100), (0, 2, 0, 100), (0, 3, 0, 200)],
        exhausted=False,
        now_monotonic=10.0,
    )
    # 3 consecutive failures do not trigger cooldown yet
    for step in range(3):
        assert frontier.record_apex_outcome(100, site_failure=True, now_monotonic=10.0 + step) is None
    assert frontier.cooled_apexes(13.0) == set()
    # 4th consecutive failure triggers 60s cooldown and evicts queued urls for apex 100
    duration = frontier.record_apex_outcome(100, site_failure=True, now_monotonic=15.0)
    assert duration == 60.0
    assert frontier.cooled_apexes(15.0) == {100}
    # Only healthy apex 200 remains queued
    sel = frontier.dispatch_next(excluded_apexes=frontier.cooled_apexes(15.0))
    assert sel is not None and sel.url_id == 3
    # Cooldown expires at 75.0 and healthy outcome resets streak
    assert frontier.cooled_apexes(76.0) == set()
    assert frontier.record_apex_outcome(100, site_failure=False, now_monotonic=76.0) is None
    assert frontier.record_apex_outcome(100, site_failure=True, now_monotonic=77.0) is None


def test_wants_recrawl_defers_empty_scans_and_404_or_low_relevance_trigger_soft_cooldown() -> None:
    frontier = _frontier(recrawl_share=0.25)
    frontier.observe_new_scan([(0, 1, 0, 10), (0, 2, 0, 20)], exhausted=False, now_monotonic=0.0)
    # New lane has work and recrawl credit is 0.0 -> do not scan recrawl yet
    assert frontier.wants_recrawl() is False
    # After 3 dispatches credit reaches 0.75; 0.75 + 0.25 >= 1.0 -> recrawl turn due
    frontier._recrawl_credit = 0.75
    assert frontier.wants_recrawl() is True
    # Empty recrawl scan resets credit so next dispatch doesn't scan recrawl again
    frontier.observe_recrawl_scan([], scanned_through=5, considered_count=5, now_monotonic=1.0)
    assert frontier.wants_recrawl() is False

    # 10 consecutive 404s trigger 120s cooldown
    for i in range(9):
        assert frontier.record_apex_404(10, now_monotonic=10.0 + i) is None
    assert frontier.record_apex_404(10, now_monotonic=20.0) == 120.0
    assert 10 in frontier.cooled_apexes(20.0)

    # 20 consecutive low-relevance pkg=0 pages trigger 300s soft cooldown and reset streak
    for i in range(19):
        assert frontier.record_apex_relevance(20, low_relevance=True, now_monotonic=20.0 + i) is None
    assert frontier.record_apex_relevance(20, low_relevance=True, now_monotonic=40.0) == 300.0
    assert 20 in frontier.cooled_apexes(40.0)
    assert 20 not in frontier.cooled_apexes(341.0)
