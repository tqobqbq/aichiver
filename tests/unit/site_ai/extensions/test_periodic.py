from __future__ import annotations

from dataclasses import replace
from uuid import UUID

import pytest

from aichiver.integer_limits import SIGNED_INT16_MAX, SIGNED_INT32_MAX
from aichiver.site_ai.extensions.periodic import (
    PeriodicCoordinatorState,
    PeriodicFinalSchedule,
    PeriodicPlanReadback,
    PeriodicPlanSnapshot,
    PeriodicRecoveryAction,
    PeriodicScheduleOverflow,
    PeriodicScheduleVersionOverflow,
    PeriodicSelection,
    PeriodicSettlementKind,
    build_failure_periodic_settlement,
    build_success_periodic_settlement,
    checked_next_schedule_version,
    checked_periodic_next_run,
    classify_periodic_readback,
    periodic_baseline_matches,
    selection_is_current_and_due,
)
from aichiver.time import PROJECT_SECOND_MAX

_TOKEN_1 = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1")
_TOKEN_2 = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2")
_TOKEN_3 = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3")
_OLD_TOKEN = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")


def _snapshot(plan_id: int = 1, **changes: object) -> PeriodicPlanSnapshot:
    values: dict[str, object] = {
        "plan_id": plan_id,
        "schedule_version": 7,
        "enabled": True,
        "next_run_at": 50,
        "site_ai_package_id": 9,
        "task_name": "discover-new",
        "interval_seconds": 30,
        "apex_domain_id": None,
        "last_settlement_token": _OLD_TOKEN,
        "consecutive_failures": 4,
    }
    values.update(changes)
    return PeriodicPlanSnapshot(**values)  # type: ignore[arg-type]


def _selection(**changes: object) -> PeriodicSelection:
    snapshot = _snapshot(**changes)
    return PeriodicSelection.from_snapshot(
        snapshot,
        settlement_token=_TOKEN_1,
    )


def _token_factory(*tokens: UUID):
    values = iter(tokens)
    return lambda: next(values)


def test_due_scan_is_plan_id_fifo_and_reservations_are_process_local() -> None:
    coordinator = PeriodicCoordinatorState(
        token_factory=_token_factory(_TOKEN_1, _TOKEN_2, _TOKEN_3)
    )
    rows = (
        _snapshot(1),
        _snapshot(2, enabled=False),
        _snapshot(3, next_run_at=51),
        _snapshot(4, next_run_at=1),
    )

    first = coordinator.reserve_due(rows, database_now=50, max_new=1)
    assert [selection.plan_id for selection in first] == [1]
    assert first[0].settlement_token == _TOKEN_1
    assert coordinator.reserved_plan_ids == (1,)

    # A second query can return the same rows.  The in-memory reservation skips
    # plan 1, while neither disabled nor future rows become dispatchable.
    second = coordinator.reserve_due(rows, database_now=50)
    assert [selection.plan_id for selection in second] == [4]
    assert coordinator.reserved_plan_ids == (1, 4)

    coordinator.release(first[0])
    repeated = coordinator.reserve_due(rows, database_now=50)
    assert [selection.plan_id for selection in repeated] == [1]
    assert repeated[0].settlement_token == _TOKEN_3
    assert repeated[0] != first[0]


def test_due_scan_rejects_non_id_order_and_stale_release() -> None:
    coordinator = PeriodicCoordinatorState(token_factory=_token_factory(_TOKEN_1))
    with pytest.raises(ValueError, match="strictly ascending"):
        coordinator.reserve_due(
            (_snapshot(2), _snapshot(1)),
            database_now=50,
        )
    with pytest.raises(ValueError, match="strictly ascending"):
        coordinator.reserve_due(
            (_snapshot(1), _snapshot(1)),
            database_now=50,
        )

    (selection,) = coordinator.reserve_due((_snapshot(1),), database_now=50)
    foreign = replace(selection, settlement_token=_TOKEN_2)
    with pytest.raises(RuntimeError, match="stale or foreign"):
        coordinator.release(foreign)
    coordinator.release(selection)
    with pytest.raises(RuntimeError, match="stale or foreign"):
        coordinator.release(selection)


def test_settlement_token_collisions_fail_without_partial_reservations() -> None:
    coordinator = PeriodicCoordinatorState(
        token_factory=_token_factory(_TOKEN_1, _TOKEN_1)
    )
    with pytest.raises(RuntimeError, match="reused"):
        coordinator.reserve_due(
            (_snapshot(1), _snapshot(2)),
            database_now=50,
        )
    assert coordinator.reserved_plan_ids == ()

    collision = PeriodicCoordinatorState(token_factory=lambda: _OLD_TOKEN)
    with pytest.raises(RuntimeError, match="reused"):
        collision.reserve_due((_snapshot(3),), database_now=50)


def test_worker_recheck_requires_the_exact_enabled_due_baseline() -> None:
    current = _snapshot()
    selection = PeriodicSelection.from_snapshot(
        current,
        settlement_token=_TOKEN_1,
    )

    assert periodic_baseline_matches(selection, current)
    assert selection_is_current_and_due(selection, current, database_now=50)
    assert not selection_is_current_and_due(selection, current, database_now=49)
    assert not selection_is_current_and_due(
        selection,
        replace(current, schedule_version=8),
        database_now=50,
    )
    assert not selection_is_current_and_due(
        selection,
        replace(current, enabled=False),
        database_now=50,
    )
    assert not selection_is_current_and_due(
        selection,
        replace(current, task_name="different-task"),
        database_now=50,
    )


def test_success_and_failure_both_schedule_from_finish_without_jitter() -> None:
    selection = _selection(next_run_at=5, interval_seconds=30)

    success = build_success_periodic_settlement(selection, finished_at=100)
    failure = build_failure_periodic_settlement(
        selection,
        finished_at=100,
        last_error="package_error",
    )

    assert success.kind is PeriodicSettlementKind.SUCCESS
    assert success.new_schedule_version == 8
    assert success.last_run_at == 100
    assert success.next_run_at == 130
    assert success.consecutive_failures == 0
    assert success.last_error is None

    assert failure.kind is PeriodicSettlementKind.FAILURE
    assert failure.new_schedule_version == 8
    assert failure.last_run_at == 100
    assert failure.next_run_at == 130
    assert failure.consecutive_failures == 5
    assert failure.last_error == "package_error"
    assert failure.enabled is True
    assert failure.interval_seconds == 30
    assert set(PeriodicSettlementKind) == {
        PeriodicSettlementKind.SUCCESS,
        PeriodicSettlementKind.FAILURE,
    }


def test_success_applies_final_self_mutation_or_self_unregister() -> None:
    selection = _selection()
    final_schedule = PeriodicFinalSchedule(
        enabled=False,
        interval_seconds=90,
        next_run_at=50,
    )

    updated = build_success_periodic_settlement(
        selection,
        finished_at=100,
        final_schedule=final_schedule,
    )
    assert updated.enabled is False
    assert updated.interval_seconds == 90
    assert updated.next_run_at == 50
    assert updated.last_run_at == 100
    assert updated.new_schedule_version == 8

    deleted = build_success_periodic_settlement(
        selection,
        finished_at=100,
        delete_current_plan=True,
    )
    assert deleted.delete_current_plan
    assert deleted.new_schedule_version is None
    assert deleted.next_run_at is None
    assert deleted.last_run_at is None


def test_failure_uses_selected_schedule_and_saturates_observation_count() -> None:
    selection = _selection(
        interval_seconds=12,
        consecutive_failures=SIGNED_INT16_MAX,
    )
    failure = build_failure_periodic_settlement(
        selection,
        finished_at=200,
        last_error="still failing",
    )

    assert failure.next_run_at == 212
    assert failure.consecutive_failures == SIGNED_INT16_MAX
    assert failure.enabled is selection.enabled
    assert failure.interval_seconds == selection.interval_seconds

    bounded = build_failure_periodic_settlement(
        selection,
        finished_at=200,
        last_error="x" * 501,
    )
    assert bounded.last_error == "x" * 500


def test_commit_unknown_recovery_uses_token_row_and_exact_baseline() -> None:
    selection = _selection()
    baseline = selection.baseline()

    assert classify_periodic_readback(selection, None) is (
        PeriodicRecoveryAction.BLOCKED
    )
    assert (
        classify_periodic_readback(
            selection,
            PeriodicPlanReadback(None),
        )
        is PeriodicRecoveryAction.ROW_ABSENT
    )
    assert (
        classify_periodic_readback(
            selection,
            PeriodicPlanReadback(baseline),
        )
        is PeriodicRecoveryAction.RETRY
    )

    committed = replace(
        baseline,
        schedule_version=8,
        next_run_at=130,
        last_settlement_token=selection.settlement_token,
        consecutive_failures=0,
    )
    assert (
        classify_periodic_readback(
            selection,
            PeriodicPlanReadback(committed),
        )
        is PeriodicRecoveryAction.COMMITTED
    )

    changed_version = replace(
        baseline,
        schedule_version=8,
        last_settlement_token=_TOKEN_2,
    )
    assert (
        classify_periodic_readback(
            selection,
            PeriodicPlanReadback(changed_version),
        )
        is PeriodicRecoveryAction.INVALIDATED
    )
    assert (
        classify_periodic_readback(
            selection,
            PeriodicPlanReadback(replace(baseline, interval_seconds=31)),
        )
        is PeriodicRecoveryAction.INVALIDATED
    )


def test_schedule_arithmetic_fails_closed_at_persisted_limits() -> None:
    assert (
        checked_periodic_next_run(
            finished_at=PROJECT_SECOND_MAX - 10,
            interval_seconds=10,
        )
        == PROJECT_SECOND_MAX
    )
    with pytest.raises(PeriodicScheduleOverflow):
        checked_periodic_next_run(
            finished_at=PROJECT_SECOND_MAX - 10,
            interval_seconds=11,
        )

    assert checked_next_schedule_version(SIGNED_INT32_MAX - 1) == SIGNED_INT32_MAX
    with pytest.raises(PeriodicScheduleVersionOverflow):
        checked_next_schedule_version(SIGNED_INT32_MAX)

    exhausted = _selection(schedule_version=SIGNED_INT32_MAX)
    with pytest.raises(PeriodicScheduleVersionOverflow):
        build_success_periodic_settlement(exhausted, finished_at=100)


def test_periodic_shapes_reject_non_uuid_token_and_nonpositive_interval() -> None:
    with pytest.raises(ValueError, match="interval_seconds"):
        _snapshot(interval_seconds=0)
    with pytest.raises(ValueError, match="task_name"):
        _snapshot(task_name="")
    with pytest.raises(ValueError, match="task_name"):
        _snapshot(task_name="\u00e9" * 101)
    with pytest.raises(TypeError, match="settlement_token"):
        PeriodicSelection.from_snapshot(
            _snapshot(),
            settlement_token="not-a-uuid",  # type: ignore[arg-type]
        )
