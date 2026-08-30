from __future__ import annotations

import pytest

from aichiver.site_ai.extensions.frontier import (
    FailureCountAction,
    FrontierCandidate,
    FrontierCoordinatorState,
    FrontierRoundStats,
    FrontierSweepPolicy,
    FrontierSelection,
    ProcessingReadback,
    ProcessingRecoveryAction,
    ProcessingSettlementKind,
    ProjectSecondRolloverOverflow,
    RolloverRecoveryAction,
    SuppressionChange,
    SweepStateReadback,
    build_failure_processing_settlement,
    build_sweep_rollover,
    build_terminal_processing_settlement,
    checked_next_sweep_start,
    classify_processing_readback,
    classify_rollover_readback,
    processing_baseline_matches,
)
from aichiver.time import PROJECT_SECOND_MAX


_POLICY_VERSION = "test-sweep-v1"


def _frontier(
    *,
    durable_cursor: int,
    sweep_started_at: int,
    fixed_tail: int,
    threshold_round: int = 10,
    urgency_policy_version: str = _POLICY_VERSION,
    recovered_round: bool = False,
) -> FrontierCoordinatorState:
    return FrontierCoordinatorState(
        durable_cursor=durable_cursor,
        sweep_started_at=sweep_started_at,
        fixed_tail=fixed_tail,
        threshold_round=threshold_round,
        urgency_policy_version=urgency_policy_version,
        recovered_round=recovered_round,
    )


def _candidate(
    url_id: int,
    *,
    attempted_at: int | None = None,
    suppression_reason: str | None = None,
) -> FrontierCandidate:
    return FrontierCandidate(url_id, attempted_at, suppression_reason)


def _selection(
    *,
    url_id: int = 7,
    sweep_started_at: int = 100,
    attempted_at: int | None = 80,
    suppression_reason: str | None = None,
) -> FrontierSelection:
    return FrontierSelection(
        url_id=url_id,
        sweep_started_at=sweep_started_at,
        last_processing_attempted_at=attempted_at,
        suppression_reason=suppression_reason,
    )


def test_fifo_selection_freezes_sweep_and_both_nullable_baselines() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=10,
    )
    assert (
        frontier.observe_scan(
            (
                _candidate(2),
                _candidate(5, attempted_at=90),
                _candidate(9),
            ),
            scanned_through=9,
            now_monotonic=1.0,
        )
        == 3
    )
    assert (
        frontier.observe_scan(
            (_candidate(10),),
            scanned_through=10,
            now_monotonic=1.0,
        )
        == 1
    )
    assert frontier.queue_ids == (2, 5, 9, 10)
    assert frontier.safe_cursor == 1

    first = frontier.dispatch_next()
    second = frontier.dispatch_next()

    assert first == FrontierSelection(2, 100, None, None)
    assert second == FrontierSelection(5, 100, 90, None)
    assert frontier.in_flight_ids == (2, 5)
    assert frontier.queue_ids == (9, 10)


def test_out_of_order_completion_advances_only_the_contiguous_safe_prefix() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=10,
    )
    frontier.observe_scan(
        (_candidate(2), _candidate(5), _candidate(9), _candidate(10)),
        scanned_through=10,
        now_monotonic=0,
    )
    selections = [frontier.dispatch_next() for _ in range(4)]
    first, second, third, fourth = selections
    assert all(item is not None for item in selections)
    assert first is not None
    assert second is not None
    assert third is not None
    assert fourth is not None

    frontier.settle(second)
    frontier.settle(fourth)
    assert frontier.safe_cursor == 1

    frontier.settle(first)
    assert frontier.safe_cursor == 8

    frontier.settle(third)
    assert frontier.safe_cursor == 10
    assert frontier.can_rollover is False
    frontier.acknowledge_cursor_persisted(10, sweep_started_at=100)
    assert frontier.can_rollover is True


def test_requeued_workers_cannot_change_id_order() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=10,
        fixed_tail=3,
    )
    frontier.observe_scan(
        (_candidate(1), _candidate(2), _candidate(3)),
        scanned_through=3,
        now_monotonic=0,
    )
    first = frontier.dispatch_next()
    second = frontier.dispatch_next()
    assert first is not None and second is not None

    # Requeue in the adverse order. The queue remains globally ID-ascending.
    frontier.requeue(first)
    frontier.requeue(second)

    assert frontier.queue_ids == (1, 2, 3)
    assert [frontier.dispatch_next().url_id for _ in range(3)] == [1, 2, 3]


def test_invalid_refreshed_requeue_cannot_drop_an_in_flight_url() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=10,
        fixed_tail=2,
    )
    frontier.observe_scan(
        (_candidate(1), _candidate(2)),
        scanned_through=2,
        now_monotonic=0,
    )
    first = frontier.dispatch_next()
    assert first is not None

    with pytest.raises(ValueError, match="retain URL and sweep identity"):
        frontier.requeue(
            first,
            refreshed=FrontierSelection(1, 11, None, None),
        )

    assert frontier.in_flight_ids == (1,)
    assert frontier.queue_ids == (2,)
    assert frontier.safe_cursor == 0


def test_deferred_not_before_is_lossable_process_state_across_sweeps() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=10,
        fixed_tail=2,
    )
    frontier.observe_scan(
        (_candidate(1), _candidate(2)),
        scanned_through=2,
        now_monotonic=100,
    )
    first = frontier.dispatch_next()
    second = frontier.dispatch_next()
    assert first is not None and second is not None

    assert (
        frontier.defer(
            first,
            retry_after_seconds=10,
            now_monotonic=100,
        )
        == 110
    )
    frontier.settle(second)
    assert frontier.safe_cursor == 2
    assert frontier.deferred_not_before(1) == 110
    frontier.acknowledge_cursor_persisted(2, sweep_started_at=10)

    rollover = build_sweep_rollover(
        expected_cursor=2,
        expected_sweep_started_at=10,
        expected_fixed_tail=2,
        expected_threshold_round=10,
        expected_urgency_policy_version=_POLICY_VERSION,
        database_now=4,
        new_fixed_tail=2,
        new_threshold_round=11,
        new_urgency_policy_version="test-sweep-v2",
    )
    assert rollover.new_sweep_started_at == 11
    frontier.start_next_sweep(
        sweep_started_at=rollover.new_sweep_started_at,
        fixed_tail=rollover.new_fixed_tail,
        threshold_round=rollover.new_threshold_round,
        urgency_policy_version=rollover.new_urgency_policy_version,
    )

    # The unchanged durable URL row is seen, but its local deadline excludes it
    # for this sweep and therefore cannot block the cursor.
    assert (
        frontier.observe_scan(
            (_candidate(1),),
            scanned_through=2,
            now_monotonic=105,
        )
        == 0
    )
    assert frontier.safe_cursor == 2
    frontier.acknowledge_cursor_persisted(2, sweep_started_at=11)
    frontier.start_next_sweep(
        sweep_started_at=12,
        fixed_tail=2,
        threshold_round=12,
        urgency_policy_version="test-sweep-v3",
    )

    assert (
        frontier.observe_scan(
            (_candidate(1),),
            scanned_through=2,
            now_monotonic=110,
        )
        == 1
    )
    repeated = frontier.dispatch_next()
    assert repeated is not None and repeated.url_id == 1
    assert repeated.sweep_started_at == 12
    assert frontier.deferred_not_before(1) is None


def test_scan_window_rejects_every_non_id_sweep_input() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=10,
        fixed_tail=5,
    )
    with pytest.raises(ValueError, match="strictly ascending"):
        frontier.observe_scan(
            (_candidate(2), _candidate(1)),
            scanned_through=2,
            now_monotonic=0,
        )
    with pytest.raises(ValueError, match="fixed_tail"):
        frontier.observe_scan(
            (),
            scanned_through=6,
            now_monotonic=0,
        )
    with pytest.raises(ValueError, match="unsuppressed"):
        frontier.observe_scan(
            (_candidate(1, suppression_reason="operator"),),
            scanned_through=1,
            now_monotonic=0,
        )
    with pytest.raises(ValueError, match="already settled"):
        frontier.observe_scan(
            (_candidate(1, attempted_at=10),),
            scanned_through=1,
            now_monotonic=0,
        )


def test_processing_readback_classifies_only_authoritative_facts() -> None:
    selection = _selection()

    assert classify_processing_readback(selection, None).action is (
        ProcessingRecoveryAction.BLOCKED
    )
    assert (
        classify_processing_readback(
            selection,
            ProcessingReadback(100, None),
        ).action
        is ProcessingRecoveryAction.SETTLED
    )
    assert (
        classify_processing_readback(
            selection,
            ProcessingReadback(90, "operator"),
        ).action
        is ProcessingRecoveryAction.EXCLUDED
    )
    assert (
        classify_processing_readback(
            selection,
            ProcessingReadback(90, ""),
        ).action
        is ProcessingRecoveryAction.EXCLUDED
    )
    assert (
        classify_processing_readback(
            selection,
            ProcessingReadback(90, None, hard_eligible=False),
        ).action
        is ProcessingRecoveryAction.EXCLUDED
    )

    same = classify_processing_readback(
        selection,
        ProcessingReadback(80, None),
    )
    assert same.action is ProcessingRecoveryAction.RETRY_SAME_BASELINE
    assert same.selection == selection

    refreshed = classify_processing_readback(
        selection,
        ProcessingReadback(90, None),
    )
    assert refreshed.action is ProcessingRecoveryAction.RETRY_REFRESHED_BASELINE
    assert refreshed.selection == _selection(attempted_at=90)


def test_processing_baseline_comparison_has_nullable_sql_semantics() -> None:
    selection = _selection(attempted_at=None, suppression_reason=None)
    assert processing_baseline_matches(
        selection,
        ProcessingReadback(None, None),
    )
    assert not processing_baseline_matches(
        selection,
        ProcessingReadback(0, None),
    )
    assert not processing_baseline_matches(
        selection,
        ProcessingReadback(None, "operator"),
    )


def test_terminal_settlement_clamps_time_and_applies_suppression_atomically() -> None:
    selection = _selection()
    completed = build_terminal_processing_settlement(
        selection,
        outcome=ProcessingSettlementKind.COMPLETED,
        database_now=90,
        suppression=SuppressionChange.suppress("runtime-blacklist"),
    )

    assert completed.expected_last_processing_attempted_at == 80
    assert completed.expected_suppression_reason is None
    assert completed.settlement_second == 100
    assert completed.new_suppression_reason == "runtime-blacklist"
    assert completed.write_success is True
    assert completed.success_at == 100
    assert completed.error_kind is None
    assert completed.failure_count_action is FailureCountAction.RESET

    skipped = build_terminal_processing_settlement(
        _selection(suppression_reason="old"),
        outcome=ProcessingSettlementKind.SKIPPED,
        database_now=101,
        suppression=SuppressionChange.unsuppress(),
    )
    assert skipped.settlement_second == 101
    assert skipped.new_suppression_reason is None
    assert skipped.write_success is False
    assert skipped.success_at is None
    assert skipped.failure_count_action is FailureCountAction.RESET


def test_failure_settlement_preserves_suppression_after_root_rollback() -> None:
    selection = _selection(suppression_reason="old")
    failure = build_failure_processing_settlement(
        selection,
        database_now=50,
        error_kind="package_error",
    )

    assert failure.kind is ProcessingSettlementKind.FAILURE
    assert failure.settlement_second == 100
    assert failure.expected_suppression_reason == "old"
    assert failure.new_suppression_reason == "old"
    assert failure.write_success is False
    assert failure.error_kind == "package_error"
    assert failure.failure_count_action is FailureCountAction.INCREMENT


def test_rollover_is_checked_monotonic_and_has_closed_readback() -> None:
    assert (
        checked_next_sweep_start(
            previous_sweep_started_at=100,
            database_now=50,
        )
        == 101
    )
    assert (
        checked_next_sweep_start(
            previous_sweep_started_at=100,
            database_now=150,
        )
        == 150
    )
    with pytest.raises(ProjectSecondRolloverOverflow):
        checked_next_sweep_start(
            previous_sweep_started_at=PROJECT_SECOND_MAX,
            database_now=0,
        )

    rollover = build_sweep_rollover(
        expected_cursor=9,
        expected_sweep_started_at=100,
        expected_fixed_tail=9,
        expected_threshold_round=10,
        expected_urgency_policy_version=_POLICY_VERSION,
        database_now=50,
        new_fixed_tail=12,
        new_threshold_round=20,
        new_urgency_policy_version="test-sweep-v2",
    )
    assert classify_rollover_readback(rollover, None) is (
        RolloverRecoveryAction.BLOCKED
    )
    assert (
        classify_rollover_readback(
            rollover,
            SweepStateReadback(9, 100, 9, 10, _POLICY_VERSION),
        )
        is RolloverRecoveryAction.RETRY
    )
    assert (
        classify_rollover_readback(
            rollover,
            SweepStateReadback(0, 101, 12, 20, "test-sweep-v2"),
        )
        is RolloverRecoveryAction.COMMITTED
    )
    assert (
        classify_rollover_readback(
            rollover,
            SweepStateReadback(3, 100, 9, 10, _POLICY_VERSION),
        )
        is RolloverRecoveryAction.CONFLICT
    )


def test_rollover_requires_the_safe_cursor_to_be_durably_flushed() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=10,
        fixed_tail=1,
    )
    frontier.observe_scan(
        (_candidate(1),),
        scanned_through=1,
        now_monotonic=0,
    )
    selected = frontier.dispatch_next()
    assert selected is not None
    frontier.settle(selected)
    assert frontier.safe_cursor == 1
    assert frontier.can_rollover is False
    with pytest.raises(RuntimeError, match="tail is flushed"):
        frontier.start_next_sweep(
            sweep_started_at=11,
            fixed_tail=1,
            threshold_round=10,
            urgency_policy_version=_POLICY_VERSION,
        )

    frontier.acknowledge_cursor_persisted(1, sweep_started_at=10)
    assert frontier.can_rollover is True
    frontier.start_next_sweep(
        sweep_started_at=11,
        fixed_tail=2,
        threshold_round=20,
        urgency_policy_version="test-sweep-v2",
    )
    assert frontier.sweep_started_at == 11
    assert frontier.fixed_tail == 2
    assert frontier.scan_cursor == 0
    assert frontier.safe_cursor == 0
    assert frontier.durable_cursor == 0


def test_cursor_acknowledgement_is_bound_to_its_sweep() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=10,
        fixed_tail=1,
    )
    frontier.observe_scan((), scanned_through=1, now_monotonic=0)
    frontier.acknowledge_cursor_persisted(1, sweep_started_at=10)
    frontier.start_next_sweep(
        sweep_started_at=11,
        fixed_tail=1,
        threshold_round=10,
        urgency_policy_version=_POLICY_VERSION,
    )
    frontier.observe_scan((), scanned_through=1, now_monotonic=0)

    with pytest.raises(RuntimeError, match="another sweep"):
        frontier.acknowledge_cursor_persisted(1, sweep_started_at=10)

    assert frontier.durable_cursor == 0
    frontier.acknowledge_cursor_persisted(1, sweep_started_at=11)
    assert frontier.durable_cursor == 1


def test_soft_skips_advance_the_safe_prefix_and_only_gate_hits_are_selected() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=5,
    )

    assert (
        frontier.observe_scan(
            (_candidate(2), _candidate(4)),
            scanned_through=5,
            considered_count=5,
            now_monotonic=0,
        )
        == 2
    )
    assert frontier.queue_ids == (2, 4)
    assert frontier.safe_cursor == 1
    assert frontier.round_stats.considered_count == 5
    assert frontier.round_stats.selected_count == 2

    first = frontier.dispatch_next()
    second = frontier.dispatch_next()
    assert first is not None and second is not None
    assert (first.url_id, second.url_id) == (2, 4)
    frontier.settle(second)
    assert frontier.safe_cursor == 1
    frontier.settle(first)
    assert frontier.safe_cursor == 5


def test_recovered_round_holds_threshold_without_calling_controller() -> None:
    calls: list[FrontierRoundStats] = []

    def next_threshold(stats: FrontierRoundStats) -> int:
        calls.append(stats)
        return 900_000

    policy = FrontierSweepPolicy(
        urgency_policy_version=_POLICY_VERSION,
        threshold_initial=100,
        threshold_min=10,
        fetch_urgency=lambda _facts: 1_000_000,
        next_threshold=next_threshold,
    )
    recovered = FrontierRoundStats(
        threshold_round=321,
        recovered_round=True,
        considered_count=100,
        selected_count=99,
    )

    assert policy.threshold_after(recovered) == 321
    assert calls == []


@pytest.mark.parametrize(
    "readback",
    (
        SweepStateReadback(0, 101, 12, 19, "test-sweep-v2"),
        SweepStateReadback(0, 101, 12, 20, _POLICY_VERSION),
        SweepStateReadback(9, 100, 10, 10, _POLICY_VERSION),
    ),
)
def test_rollover_readback_requires_every_round_fact(
    readback: SweepStateReadback,
) -> None:
    rollover = build_sweep_rollover(
        expected_cursor=9,
        expected_sweep_started_at=100,
        expected_fixed_tail=9,
        expected_threshold_round=10,
        expected_urgency_policy_version=_POLICY_VERSION,
        database_now=101,
        new_fixed_tail=12,
        new_threshold_round=20,
        new_urgency_policy_version="test-sweep-v2",
    )

    assert (
        classify_rollover_readback(rollover, readback)
        is RolloverRecoveryAction.CONFLICT
    )


def test_threshold_and_policy_version_are_frozen_until_rollover() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=1,
        threshold_round=123,
        urgency_policy_version="frozen-v1",
    )
    frontier.observe_scan(
        (),
        scanned_through=1,
        considered_count=1,
        now_monotonic=0,
    )

    assert frontier.threshold_round == 123
    assert frontier.urgency_policy_version == "frozen-v1"
    frontier.acknowledge_cursor_persisted(1, sweep_started_at=100)
    frontier.start_next_sweep(
        sweep_started_at=101,
        fixed_tail=2,
        threshold_round=456,
        urgency_policy_version="frozen-v2",
    )
    assert frontier.threshold_round == 456
    assert frontier.urgency_policy_version == "frozen-v2"


def test_external_dispatch_shares_duplicate_guard_and_rollover_barrier() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=3,
    )
    selection = frontier.dispatch_external(
        _candidate(7),
        now_monotonic=0,
    )
    assert selection is not None

    assert frontier.owns_in_flight(selection)
    assert frontier.in_flight_ids == (7,)
    assert not frontier.can_rollover
    with pytest.raises(RuntimeError, match="already pending"):
        frontier.dispatch_external(
            _candidate(7),
            now_monotonic=0,
        )

    frontier.observe_scan((), scanned_through=3, now_monotonic=0)
    frontier.settle(selection)
    frontier.acknowledge_cursor_persisted(3, sweep_started_at=100)
    assert frontier.can_rollover


def test_external_recovery_can_refresh_or_cancel_the_exact_baseline() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=3,
    )
    selection = frontier.dispatch_external(
        _candidate(2, attempted_at=10),
        now_monotonic=0,
    )
    assert selection is not None
    refreshed = FrontierSelection(
        url_id=2,
        sweep_started_at=100,
        last_processing_attempted_at=20,
        suppression_reason=None,
    )

    frontier.refresh_in_flight(selection, refreshed=refreshed)
    assert frontier.owns_in_flight(refreshed)
    assert not frontier.owns_in_flight(selection)
    frontier.cancel_external(refreshed)
    assert frontier.in_flight_ids == ()


def test_external_dispatch_shares_the_ordinary_defer_deadline() -> None:
    frontier = _frontier(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=3,
    )
    first = frontier.dispatch_external(
        _candidate(7),
        now_monotonic=100,
    )
    assert first is not None
    frontier.defer(
        first,
        retry_after_seconds=10,
        now_monotonic=100,
    )

    assert (
        frontier.dispatch_external(
            _candidate(7),
            now_monotonic=109.999,
        )
        is None
    )
    assert frontier.deferred_not_before(7) == 110

    retried = frontier.dispatch_external(
        _candidate(7),
        now_monotonic=110,
    )
    assert retried is not None
    assert frontier.owns_in_flight(retried)
    assert frontier.deferred_not_before(7) is None
