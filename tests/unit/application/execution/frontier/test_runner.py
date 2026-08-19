from __future__ import annotations

from collections.abc import Mapping

from types import SimpleNamespace

import pytest


from sqlalchemy.orm import Session

from site_package_sdk import ProcessUrlResult

from aichiver.application.execution.coordination.leadership import (
    CoordinatorLeadershipUnavailable,
)

from aichiver.application.execution.frontier.runner import (
    FrontierCoordinationBlocked,
    FrontierRunner,
)


from aichiver.site_ai.extensions.frontier import (
    FrontierCandidate,
    FrontierCoordinatorState,
    ProcessingReadback,
    SweepStateReadback,
)

from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_envelope,
    encode_operation_result,
)

from aichiver.site_ai.runtime.protocol.contracts import OperationKind


class _Worker:
    def __init__(
        self,
        result: ProcessUrlResult | None = None,
        *,
        failure: Exception | None = None,
    ) -> None:
        self.result = result or ProcessUrlResult.completed()
        self.failure = failure
        self.envelopes: list[Mapping[str, object]] = []

    def execute(self, envelope: Mapping[str, object]) -> object:
        self.envelopes.append(envelope)
        if self.failure is not None:
            raise self.failure
        return encode_operation_result(self.result)


class _RemoteFailure(RuntimeError):
    def __init__(self, error_kind: str, message: str) -> None:
        self.error_kind = error_kind
        self.worker_message = message
        super().__init__(f"{error_kind}: {message}")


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


def _noop_rollover_fence(_session: Session) -> None:
    return None


def _selected_runner(
    worker: _Worker,
    *,
    baseline: int | None = None,
) -> tuple[FrontierRunner, object]:
    runner = FrontierRunner(
        operation_executor=worker,
        rollover_fence=_noop_rollover_fence,
        flush_every=100,
        flush_interval_seconds=3_600,
    )
    state = FrontierCoordinatorState(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=1,
    )
    state.observe_scan(
        (FrontierCandidate(1, baseline, None),),
        scanned_through=1,
        now_monotonic=1.0,
    )
    selection = state.dispatch_next()
    assert selection is not None
    runner._state = state
    return runner, selection


def test_completed_operation_uses_strict_worker_envelope() -> None:
    worker = _Worker(ProcessUrlResult.completed())
    runner, selection = _selected_runner(worker)
    db = Session()
    try:
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result == {
        "profile": "trusted-frontier-result-v1",
        "url_id": 1,
        "status": "completed",
    }
    envelope = decode_operation_envelope(worker.envelopes[0])
    assert envelope.operation is OperationKind.PROCESS_URL
    assert envelope.request.selection == selection
    assert runner.runtime_frontier_queue_status()["in_flight_count"] == 0


def test_runner_checks_leadership_immediately_before_worker_dispatch() -> None:
    worker = _Worker()
    runner, selection = _selected_runner(worker)
    runner.leadership = _UnavailableLeadership()
    db = Session()
    try:
        with pytest.raises(CoordinatorLeadershipUnavailable, match="lost"):
            runner.execute(db, selection)
    finally:
        db.close()

    assert worker.envelopes == []
    assert runner.runtime_frontier_queue_status()["in_flight_count"] == 1


def test_runner_rechecks_leadership_before_failure_recovery() -> None:
    worker = _Worker(failure=RuntimeError("worker failed"))
    runner, selection = _selected_runner(worker)
    leadership = _ExpiringLeadership()
    runner.leadership = leadership
    readbacks: list[object] = []
    runner.readback = lambda *_args: readbacks.append(object())  # type: ignore[method-assign]
    db = Session()
    try:
        with pytest.raises(CoordinatorLeadershipUnavailable, match="expired"):
            runner.execute(db, selection)
    finally:
        db.close()

    assert leadership.checks == 2
    assert readbacks == []
    assert runner.runtime_frontier_queue_status()["in_flight_count"] == 1


def test_deferred_operation_is_process_local_and_advances_safe_prefix() -> None:
    worker = _Worker(ProcessUrlResult.deferred("rate-limited", retry_after_seconds=30))
    runner, selection = _selected_runner(worker)
    db = Session()
    try:
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "deferred"
    assert result["retry_after_seconds"] == 30
    assert runner._state is not None
    assert runner._state.safe_cursor == 1
    assert runner._state.deferred_not_before(1) is not None


def test_worker_failure_is_settled_only_after_authoritative_readback() -> None:
    worker = _Worker(failure=_RemoteFailure("ValueError", "package failed"))
    runner, selection = _selected_runner(worker)
    runner.readback = lambda _db, _selection: ProcessingReadback(100, None)  # type: ignore[method-assign]
    db = Session()
    try:
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "failed"
    assert result["worker_dispatched"] is True
    assert runner.pending_recovery_count == 0
    assert runner.runtime_frontier_queue_status()["in_flight_count"] == 0


def test_changed_older_baseline_is_refreshed_before_retry() -> None:
    worker = _Worker(failure=RuntimeError("lost worker"))
    runner, selection = _selected_runner(worker)
    runner.readback = lambda _db, _selection: ProcessingReadback(50, None)  # type: ignore[method-assign]
    db = Session()
    try:
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "retry_pending"
    assert runner._state is not None
    assert runner._state.queue_ids == (1,)
    retried = runner._state.dispatch_next()
    assert retried is not None
    assert retried.last_processing_attempted_at == 50
    assert retried.sweep_started_at == selection.sweep_started_at


def test_unreadable_recovery_blocks_the_cursor_prefix() -> None:
    worker = _Worker(failure=RuntimeError("lost worker"))
    runner, selection = _selected_runner(worker)

    def unavailable(_db: Session, _selection: object) -> ProcessingReadback:
        raise ConnectionError("database unavailable")

    runner.readback = unavailable  # type: ignore[method-assign]
    db = Session()
    try:
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "recovery_blocked"
    assert runner.pending_recovery_count == 1
    assert runner.runtime_frontier_queue_status()["in_flight_count"] == 1
    assert runner._state is not None and runner._state.safe_cursor == 0


def test_blocked_low_id_does_not_stop_higher_id_dispatch() -> None:
    worker = _Worker(failure=RuntimeError("lost worker"))
    runner = FrontierRunner(
        operation_executor=worker,
        rollover_fence=_noop_rollover_fence,
        flush_every=100,
        flush_interval_seconds=3_600,
    )
    state = FrontierCoordinatorState(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=2,
    )
    state.observe_scan(
        (
            FrontierCandidate(1, None, None),
            FrontierCandidate(2, None, None),
        ),
        scanned_through=2,
        now_monotonic=1.0,
    )
    first = state.dispatch_next()
    assert first is not None
    runner._state = state

    def unavailable(_db: Session, _selection: object) -> ProcessingReadback:
        raise ConnectionError("database unavailable")

    runner.readback = unavailable  # type: ignore[method-assign]
    db = Session()
    try:
        assert runner.execute(db, first)["status"] == "recovery_blocked"
        worker.failure = None
        result = runner.run_next(db)
    finally:
        db.close()

    assert result is not None
    assert result["status"] == "completed"
    assert result["url_id"] == 2
    assert runner.pending_recovery_count == 1
    assert state.in_flight_ids == (1,)
    assert state.safe_cursor == 0
    assert state.durable_cursor == 0
    assert not state.can_rollover


def test_safe_tail_is_flushed_before_rollover_eligibility_check() -> None:
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        min_sweep_interval_seconds=3_600,
    )
    state = FrontierCoordinatorState(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=1,
    )
    state.observe_scan((), scanned_through=1, now_monotonic=1.0)
    runner._state = state
    calls: list[bool] = []

    def flush(_db: Session, *, force: bool = False) -> int:
        calls.append(force)
        state.acknowledge_cursor_persisted(1, sweep_started_at=100)
        return 0

    runner._flush_locked = flush  # type: ignore[method-assign]
    db = Session()
    try:
        assert runner.reserve_next(db, now_monotonic=1.0) is None
    finally:
        db.close()

    assert calls == [True]
    assert state.can_rollover


@pytest.mark.parametrize(
    "error_kind",
    ("OperationSelectionConflict", "ProcessUrlSweepExpired"),
)
def test_platform_failure_is_not_reported_as_package_failure(
    error_kind: str,
) -> None:
    worker = _Worker(
        failure=_RemoteFailure(
            error_kind,
            "another baseline committed",
        )
    )
    runner, selection = _selected_runner(worker)
    runner.readback = lambda _db, _selection: ProcessingReadback(100, None)  # type: ignore[method-assign]
    db = Session()
    try:
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "settled_after_recovery"


def test_indeterminate_cursor_commit_retains_live_state_and_blocks_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aichiver.application.execution.frontier.runner as frontier_module

    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        flush_every=100,
        flush_interval_seconds=3_600,
    )
    state = FrontierCoordinatorState(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=2,
    )
    state.observe_scan(
        (
            FrontierCandidate(1, None, None),
            FrontierCandidate(2, None, None),
        ),
        scanned_through=2,
        now_monotonic=1.0,
    )
    first = state.dispatch_next()
    second = state.dispatch_next()
    assert first is not None and second is not None
    state.settle(first)
    runner._state = state
    runner._settled_since_flush = 1
    db = Session()
    monkeypatch.setattr(
        db, "execute", lambda *_args, **_kwargs: SimpleNamespace(rowcount=1)
    )
    monkeypatch.setattr(
        db, "commit", lambda: (_ for _ in ()).throw(ConnectionError("ack lost"))
    )
    monkeypatch.setattr(
        frontier_module,
        "_sweep_readback",
        lambda _db: SweepStateReadback(cursor=99, sweep_started_at=100),
    )
    try:
        with pytest.raises(FrontierCoordinationBlocked, match="indeterminate"):
            runner.flush(db)

        assert runner._state is state
        assert state.in_flight_ids == (second.url_id,)
        assert runner.runtime_frontier_queue_status()["coordination_blocked"] is True
        with pytest.raises(FrontierCoordinationBlocked, match="restart"):
            runner.reserve_next(db)
    finally:
        db.close()


def test_indeterminate_rollover_commit_retains_the_current_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aichiver.application.execution.frontier.runner as frontier_module

    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
    )
    state = FrontierCoordinatorState(
        durable_cursor=1,
        sweep_started_at=100,
        fixed_tail=1,
    )
    assert state.can_rollover
    runner._state = state
    db = Session()
    monkeypatch.setattr(db, "scalar", lambda *_args, **_kwargs: 101)
    monkeypatch.setattr(
        db, "execute", lambda *_args, **_kwargs: SimpleNamespace(rowcount=1)
    )
    monkeypatch.setattr(
        db, "commit", lambda: (_ for _ in ()).throw(ConnectionError("ack lost"))
    )
    monkeypatch.setattr(
        frontier_module,
        "_sweep_readback",
        lambda _db: SweepStateReadback(cursor=7, sweep_started_at=77),
    )
    try:
        with pytest.raises(FrontierCoordinationBlocked, match="conflict"):
            runner._rollover(db, state, now_monotonic=2.0)

        assert runner._state is state
        assert state.sweep_started_at == 100
        assert state.fixed_tail == 1
        assert runner.runtime_frontier_queue_status()["coordination_blocked"] is True
    finally:
        db.close()


def test_committed_rollover_recovers_after_fixed_tail_read_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fenced: list[Session] = []
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=fenced.append,
    )
    state = FrontierCoordinatorState(
        durable_cursor=1,
        sweep_started_at=100,
        fixed_tail=1,
    )
    runner._state = state
    db = Session()
    scalar_calls = 0

    def scalar(*_args, **_kwargs):
        nonlocal scalar_calls
        scalar_calls += 1
        if scalar_calls == 1:
            return 101
        if scalar_calls == 2:
            raise ConnectionError("fixed tail unavailable")
        return 4

    monkeypatch.setattr(db, "scalar", scalar)
    monkeypatch.setattr(
        db, "execute", lambda *_args, **_kwargs: SimpleNamespace(rowcount=1)
    )
    monkeypatch.setattr(db, "commit", lambda: None)
    try:
        with pytest.raises(ConnectionError, match="fixed tail unavailable"):
            runner._rollover(db, state, now_monotonic=2.0)

        status = runner.runtime_frontier_queue_status()
        assert status["rollover_tail_pending"] is True
        assert status["coordination_blocked"] is False
        assert state.sweep_started_at == 100

        assert runner.reserve_next(db, now_monotonic=3.0) is None
    finally:
        db.close()

    assert scalar_calls == 3
    assert fenced == [db]
    assert state.sweep_started_at == 101
    assert state.fixed_tail == 4
    assert state.durable_cursor == 0
    assert runner.runtime_frontier_queue_status()["rollover_tail_pending"] is False
