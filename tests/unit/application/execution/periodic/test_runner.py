from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import replace
from uuid import UUID

import pytest

from aichiver.application.execution.coordination.leadership import (
    CoordinatorLeadershipUnavailable,
)
from aichiver.application.execution.periodic.runner import PeriodicTaskRunner
from aichiver.site_ai.extensions.periodic import (
    PeriodicPlanSnapshot,
    PeriodicSelection,
)
from aichiver.site_ai.runtime.protocol.codec import encode_operation_result
from aichiver.site_ai.runtime.protocol.results import PeriodicResult

_TOKEN = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")


def _selection() -> PeriodicSelection:
    return PeriodicSelection(
        plan_id=4,
        schedule_version=7,
        enabled=True,
        next_run_at=100,
        site_ai_package_id=12,
        task_name="refresh",
        interval_seconds=60,
        apex_domain_id=9,
        last_settlement_token=None,
        consecutive_failures=0,
        settlement_token=_TOKEN,
    )


class _Scheduler:
    def __init__(
        self,
        *,
        selections: Iterable[PeriodicSelection | None] = (),
        readbacks: Iterable[PeriodicPlanSnapshot | None | BaseException] = (),
    ) -> None:
        self.selections = deque(selections)
        self.readbacks = deque(readbacks)
        self.released: list[PeriodicSelection] = []
        self.reserve_calls = 0

    def reserve_next(self, _db, **_kwargs):
        self.reserve_calls += 1
        return self.selections.popleft() if self.selections else None

    def reserve_plan_id(self, _db, _plan_id, **_kwargs):
        return self.selections.popleft() if self.selections else None

    def readback(self, _db, _selection):
        value = self.readbacks.popleft()
        if isinstance(value, BaseException):
            raise value
        return value

    def release(self, selection: PeriodicSelection) -> None:
        self.released.append(selection)


class _Worker:
    def __init__(self, actions: Iterable[object | BaseException]) -> None:
        self.actions = deque(actions)
        self.calls: list[dict[str, object]] = []

    def execute(self, envelope: Mapping[str, object]) -> object:
        copied = dict(envelope)
        copied["payload"] = dict(envelope["payload"])  # type: ignore[arg-type]
        self.calls.append(copied)
        action = self.actions.popleft()
        if isinstance(action, BaseException):
            raise action
        return action


class _RemoteFailure(RuntimeError):
    def __init__(self, error_kind: str, message: str) -> None:
        self.error_kind = error_kind
        self.worker_message = message
        super().__init__(f"{error_kind}: {message}")


def _result(outcome: str = "committed") -> dict[str, object]:
    return encode_operation_result(PeriodicResult(outcome))  # type: ignore[arg-type]


class _UnavailableLeadership:
    def assert_held(self) -> None:
        raise CoordinatorLeadershipUnavailable("leadership lost")

    def close(self) -> None:
        return None


class _ExpiringLeadership:
    def __init__(self) -> None:
        self.checks = 0

    def assert_held(self) -> None:
        self.checks += 1
        if self.checks > 1:
            raise CoordinatorLeadershipUnavailable("leadership expired")

    def close(self) -> None:
        return None


def test_runner_checks_leadership_before_selection_or_recovery() -> None:
    scheduler = _Scheduler(selections=[_selection()])
    worker = _Worker([_result()])
    runner = PeriodicTaskRunner(
        scheduler=scheduler,  # type: ignore[arg-type]
        operation_executor=worker,
        leadership=_UnavailableLeadership(),
    )

    with pytest.raises(CoordinatorLeadershipUnavailable, match="lost"):
        runner.run_next_due(object())  # type: ignore[arg-type]

    assert scheduler.reserve_calls == 0
    assert worker.calls == []


def test_runner_rechecks_leadership_before_failure_readback() -> None:
    selection = _selection()
    scheduler = _Scheduler(
        selections=[selection],
        readbacks=[selection.baseline()],
    )
    leadership = _ExpiringLeadership()
    runner = PeriodicTaskRunner(
        scheduler=scheduler,  # type: ignore[arg-type]
        operation_executor=_Worker([RuntimeError("lost")]),
        leadership=leadership,
    )

    with pytest.raises(CoordinatorLeadershipUnavailable, match="expired"):
        runner.run_next_due(object())  # type: ignore[arg-type]

    assert leadership.checks == 2
    assert len(scheduler.readbacks) == 1
    assert scheduler.released == []


def test_runner_sends_one_strict_periodic_operation_envelope() -> None:
    selection = _selection()
    scheduler = _Scheduler(selections=[selection])
    worker = _Worker([_result()])
    runner = PeriodicTaskRunner(
        scheduler=scheduler,  # type: ignore[arg-type]
        operation_executor=worker,
    )

    outcome = runner.run_next_due(object())  # type: ignore[arg-type]

    assert outcome is not None
    assert outcome.status == "committed"
    assert outcome.worker_dispatched is True
    assert scheduler.released == [selection]
    assert worker.calls == [
        {
            "version": 1,
            "operation": "periodic",
            "trace_id": worker.calls[0]["trace_id"],
            "payload": {
                "plan_id": 4,
                "schedule_version": 7,
                "enabled": True,
                "next_run_at": 100,
                "site_ai_package_id": 12,
                "task_name": "refresh",
                "interval_seconds": 60,
                "apex_domain_id": 9,
                "last_settlement_token": None,
                "consecutive_failures": 0,
                "settlement_token": str(_TOKEN),
            },
        }
    ]


def test_precommit_crash_retries_same_envelope_without_new_selection() -> None:
    selection = _selection()
    scheduler = _Scheduler(
        selections=[selection],
        readbacks=[selection.baseline()],
    )
    worker = _Worker([RuntimeError("lost"), _result()])
    runner = PeriodicTaskRunner(
        scheduler=scheduler,  # type: ignore[arg-type]
        operation_executor=worker,
    )

    first = runner.run_next_due(object())  # type: ignore[arg-type]
    second = runner.run_next_due(object())  # type: ignore[arg-type]

    assert first is not None and first.status == "retry_pending"
    assert second is not None and second.status == "committed"
    assert scheduler.reserve_calls == 1
    assert scheduler.released == [selection]
    assert worker.calls[0] == worker.calls[1]


def test_package_failure_token_readback_is_terminal() -> None:
    selection = _selection()
    committed = replace(
        selection.baseline(),
        schedule_version=8,
        last_settlement_token=selection.settlement_token,
        consecutive_failures=1,
        next_run_at=160,
    )
    scheduler = _Scheduler(
        selections=[selection],
        readbacks=[committed],
    )
    worker = _Worker([_RemoteFailure("ValueError", "bad task")])
    runner = PeriodicTaskRunner(
        scheduler=scheduler,  # type: ignore[arg-type]
        operation_executor=worker,
    )

    outcome = runner.run_next_due(object())  # type: ignore[arg-type]

    assert outcome is not None
    assert outcome.status == "failed"
    assert "bad task" in str(outcome.error)
    assert scheduler.released == [selection]
    assert runner.pending_recovery_count == 0


def test_unreadable_readback_keeps_reservation_and_does_not_redispatch() -> None:
    selection = _selection()
    scheduler = _Scheduler(
        selections=[selection],
        readbacks=[ConnectionError("down"), ConnectionError("still down")],
    )
    worker = _Worker([RuntimeError("lost")])
    runner = PeriodicTaskRunner(
        scheduler=scheduler,  # type: ignore[arg-type]
        operation_executor=worker,
    )

    first = runner.run_next_due(object())  # type: ignore[arg-type]
    blocked_poll = runner.run_next_due(object())  # type: ignore[arg-type]

    assert first is not None and first.status == "recovery_blocked"
    assert blocked_poll is None
    assert runner.pending_recovery_count == 1
    assert scheduler.released == []
    assert scheduler.reserve_calls == 1
    assert len(worker.calls) == 1


def test_changed_readback_terminates_old_selection_without_retry() -> None:
    selection = _selection()
    changed = replace(selection.baseline(), schedule_version=8)
    scheduler = _Scheduler(selections=[selection], readbacks=[changed])
    worker = _Worker([RuntimeError("lost")])
    runner = PeriodicTaskRunner(
        scheduler=scheduler,  # type: ignore[arg-type]
        operation_executor=worker,
    )

    outcome = runner.run_next_due(object())  # type: ignore[arg-type]

    assert outcome is not None and outcome.status == "stale"
    assert scheduler.released == [selection]
    assert len(worker.calls) == 1
