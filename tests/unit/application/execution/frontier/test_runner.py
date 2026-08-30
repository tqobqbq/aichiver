from __future__ import annotations

from collections import deque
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
from aichiver.db.models import SweepState


from aichiver.site_ai.extensions.frontier import (
    PURE_ID_URGENCY_POLICY_VERSION,
    URGENCY_MAX,
    FrontierCandidate,
    FrontierCoordinatorState,
    FrontierSweepPolicy,
    ProcessingReadback,
    SweepStateReadback,
)
from aichiver.site_ai.extensions.fast_feedback import (
    FastFeedbackDispatch,
    FastFeedbackReleaseReason,
)

from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_envelope,
    encode_operation_result,
)

from aichiver.site_ai.runtime.protocol.contracts import OperationKind
from aichiver.time import decode_project_second


_POLICY_VERSION = PURE_ID_URGENCY_POLICY_VERSION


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
        return SimpleNamespace(
            public_result=encode_operation_result(self.result),
            known_commit=self.result.outcome != "deferred",
            page_reward_observation=None,
            discoveries=(),
            summaries=(),
            summaries_complete=True,
        )


class _ReceiptWorker(_Worker):
    def __init__(
        self,
        result: ProcessUrlResult,
        *,
        known_commit: bool,
        page_observation: object | None = None,
        discoveries: tuple[object, ...] = (),
        summaries: tuple[object, ...] = (),
        summaries_complete: bool | None = None,
    ) -> None:
        super().__init__(result)
        self.known_commit = known_commit
        self.page_observation = page_observation
        self.discoveries = discoveries
        self.summaries = summaries
        self.summaries_complete = (
            True
            if summaries_complete is None
            else summaries_complete
        )

    def execute(self, envelope: Mapping[str, object]) -> object:
        self.envelopes.append(envelope)
        return SimpleNamespace(
            public_result=encode_operation_result(self.result),
            known_commit=self.known_commit,
            page_reward_observation=self.page_observation,
            discoveries=self.discoveries,
            summaries=self.summaries,
            summaries_complete=self.summaries_complete,
        )


class _FastCoordinator:
    def __init__(
        self,
        url_ids: tuple[int, ...] = (),
        *,
        max_burst: int = 8,
    ) -> None:
        self.queue = deque(url_ids)
        self.in_flight: dict[int, FastFeedbackDispatch] = {}
        self.next_attempt = 1
        self.max_burst = max_burst
        self.consecutive = 0
        self.releases: list[tuple[int, FastFeedbackReleaseReason]] = []
        self.settlements: list[dict[str, object]] = []
        self.clears: list[tuple[FastFeedbackReleaseReason, bool]] = []
        self.fail_settlement = False
        self.fail_reserve = False
        self.release_failures_remaining = 0
        self.clear_failures_remaining = 0

    @property
    def fast_feedback_live_count(self) -> int:
        return len(self.queue) + len(self.in_flight)

    def contains_fast_url(self, url_id: int) -> bool:
        return url_id in self.queue or url_id in self.in_flight

    def reserve_fast(
        self,
        *,
        ordinary_backlog: bool,
        occupied_url_ids=(),
    ) -> FastFeedbackDispatch | None:
        if self.fail_reserve:
            raise RuntimeError("fast reservation failed")
        occupied = set(occupied_url_ids)
        retained: deque[int] = deque()
        while self.queue:
            url_id = self.queue.popleft()
            if url_id in occupied:
                self.releases.append(
                    (url_id, FastFeedbackReleaseReason.ROUTE_CANCELLED)
                )
            else:
                retained.append(url_id)
        self.queue = retained
        if not self.queue or (
            ordinary_backlog and self.consecutive >= self.max_burst
        ):
            return None
        url_id = self.queue.popleft()
        dispatch = FastFeedbackDispatch(url_id, self.next_attempt)
        self.next_attempt += 1
        self.in_flight[url_id] = dispatch
        self.consecutive += 1
        return dispatch

    def note_ordinary_dispatch(self) -> None:
        self.consecutive = 0

    def permit_fast_retry(
        self,
        url_id: int,
        *,
        ordinary_backlog: bool,
    ) -> bool:
        if url_id not in self.in_flight:
            raise RuntimeError("fast retry is stale or foreign")
        if ordinary_backlog and self.consecutive >= self.max_burst:
            return False
        self.consecutive += 1
        return True

    def settle_process_result(self, **facts):
        if self.fail_settlement:
            raise RuntimeError("learning settlement failed")
        self.settlements.append(dict(facts))
        self.in_flight.pop(int(facts["url_id"]), None)
        return ()

    def release_fast(
        self,
        url_id: int,
        reason: FastFeedbackReleaseReason,
    ) -> bool:
        if self.release_failures_remaining:
            self.release_failures_remaining -= 1
            raise RuntimeError("fast release acknowledgement was lost")
        dispatch = self.in_flight.pop(url_id, None)
        if dispatch is None:
            return False
        self.releases.append((url_id, reason))
        return True

    def clear_fast(
        self,
        reason: FastFeedbackReleaseReason,
        *,
        reopen: bool = False,
    ) -> int:
        self.clears.append((reason, reopen))
        if self.clear_failures_remaining:
            self.clear_failures_remaining -= 1
            raise RuntimeError("fast clear acknowledgement was lost")
        url_ids = tuple(self.queue) + tuple(self.in_flight)
        self.queue.clear()
        self.in_flight.clear()
        self.releases.extend((url_id, reason) for url_id in url_ids)
        self.consecutive = 0
        return len(url_ids)


class _RemoteFailure(RuntimeError):
    def __init__(self, error_kind: str, message: str) -> None:
        self.error_kind = error_kind
        self.worker_message = message
        super().__init__(f"{error_kind}: {message}")


class _BarePublicWorker(_Worker):
    def execute(self, envelope: Mapping[str, object]) -> object:
        self.envelopes.append(envelope)
        return encode_operation_result(self.result)


class _ScanDb:
    def __init__(self, rows: list[SimpleNamespace]) -> None:
        self.rows = rows
        self.execute_calls = 0
        self.rollback_calls = 0

    def execute(self, _statement: object) -> SimpleNamespace:
        self.execute_calls += 1
        return SimpleNamespace(all=lambda: list(self.rows))

    def rollback(self) -> None:
        self.rollback_calls += 1

    def add(self, _value: object) -> None:
        raise AssertionError("soft gating must not write rows")

    def commit(self) -> None:
        raise AssertionError("soft gating must not commit")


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


def _state(
    *,
    durable_cursor: int,
    sweep_started_at: int,
    fixed_tail: int,
    threshold_round: int = 0,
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


def _adaptive_policy(*, threshold: int = 50) -> FrontierSweepPolicy:
    return FrontierSweepPolicy(
        urgency_policy_version="adaptive-test-v1",
        threshold_initial=threshold,
        threshold_min=0,
        fetch_urgency=lambda facts: facts.score,
        next_threshold=lambda stats: stats.threshold_round,
    )


def _scan_row(
    url_id: int,
    *,
    score: int,
    attempted_at: object,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=url_id,
        score=score,
        uncertainty=0,
        processing_completed_count=0,
        last_processing_attempted_at=attempted_at,
        last_fetch_attempted_at=attempted_at,
        suppression_reason=None,
    )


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
    state = _state(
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


def _fast_runner(
    worker: _Worker,
    coordinator: _FastCoordinator,
    *,
    ordinary_ids: tuple[int, ...] = (),
    fixed_tail: int | None = None,
) -> tuple[FrontierRunner, FrontierCoordinatorState]:
    tail = max(ordinary_ids, default=0) if fixed_tail is None else fixed_tail
    state = _state(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=tail,
    )
    state.observe_scan(
        tuple(FrontierCandidate(url_id, None, None) for url_id in ordinary_ids),
        scanned_through=tail,
        now_monotonic=1.0,
    )
    runner = FrontierRunner(
        operation_executor=worker,
        rollover_fence=_noop_rollover_fence,
        fast_feedback=coordinator,  # type: ignore[arg-type]
        flush_every=100,
        flush_interval_seconds=3_600,
        min_sweep_interval_seconds=3_600,
    )
    runner._state = state
    runner._fast_candidate = (  # type: ignore[method-assign]
        lambda _db, _state, dispatch: FrontierCandidate(
            dispatch.url_id,
            None,
            None,
        )
    )
    return runner, state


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


def test_bare_public_process_result_is_never_assumed_committed() -> None:
    runner, selection = _selected_runner(_BarePublicWorker())
    runner.readback = lambda _db, _selection: ProcessingReadback(100, None)  # type: ignore[method-assign]
    db = Session()
    try:
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "settled_after_recovery"
    assert "ProcessResultEnvelope" in str(result["error"])


def test_bare_public_fast_result_releases_as_commit_unknown() -> None:
    coordinator = _FastCoordinator((5,))
    runner, state = _fast_runner(_BarePublicWorker(), coordinator)
    runner.readback = lambda _db, _selection: ProcessingReadback(100, None)  # type: ignore[method-assign]
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "settled_after_recovery"
    assert coordinator.settlements == []
    assert coordinator.releases == [
        (5, FastFeedbackReleaseReason.COMMIT_UNKNOWN)
    ]
    assert not state.owns_in_flight(selection)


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
    state = _state(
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
    state = _state(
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


def test_scan_soft_gate_keeps_id_order_and_never_attempted_is_always_max() -> None:
    policy = _adaptive_policy(threshold=50)
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        sweep_policy=policy,
    )
    state = _state(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=3,
        threshold_round=50,
        urgency_policy_version=policy.urgency_policy_version,
    )
    attempted_at = decode_project_second(50)
    db = _ScanDb(
        [
            _scan_row(1, score=0, attempted_at=None),
            _scan_row(2, score=80, attempted_at=attempted_at),
            _scan_row(3, score=49, attempted_at=attempted_at),
        ]
    )

    runner._scan(db, state, now_monotonic=1.0)  # type: ignore[arg-type]

    assert state.queue_ids == (1, 2)
    assert state.round_stats.considered_count == 3
    assert state.round_stats.selected_count == 2
    assert state.safe_cursor == 0
    assert [state.dispatch_next().url_id for _ in range(2)] == [1, 2]
    assert db.execute_calls == 1
    assert db.rollback_calls == 1


def test_scan_has_no_selected_count_budget() -> None:
    policy = FrontierSweepPolicy(
        urgency_policy_version="all-selected-v1",
        threshold_initial=1,
        threshold_min=0,
        fetch_urgency=lambda _facts: URGENCY_MAX,
        next_threshold=lambda stats: stats.threshold_round,
    )
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        sweep_policy=policy,
    )
    state = _state(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=10,
        threshold_round=1,
        urgency_policy_version=policy.urgency_policy_version,
    )
    attempted_at = decode_project_second(50)
    db = _ScanDb(
        [
            _scan_row(url_id, score=0, attempted_at=attempted_at)
            for url_id in range(1, 11)
        ]
    )

    runner._scan(db, state, now_monotonic=1.0)  # type: ignore[arg-type]

    assert state.queue_ids == tuple(range(1, 11))
    assert state.round_stats.considered_count == 10
    assert state.round_stats.selected_count == 10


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
    state = _state(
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
        lambda _db: SweepStateReadback(
            cursor=99,
            sweep_started_at=100,
            fixed_tail=99,
            threshold_round=0,
            urgency_policy_version=_POLICY_VERSION,
        ),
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
    state = _state(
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
        lambda _db: SweepStateReadback(
            cursor=7,
            sweep_started_at=77,
            fixed_tail=7,
            threshold_round=0,
            urgency_policy_version=_POLICY_VERSION,
        ),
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


def test_rollover_freezes_next_tail_before_cas_and_does_not_reread_after_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fenced: list[Session] = []
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=fenced.append,
    )
    state = _state(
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
            return 4
        if scalar_calls == 2:
            return 101
        raise AssertionError("rollover reread fixed_tail after COMMIT")

    monkeypatch.setattr(db, "scalar", scalar)
    monkeypatch.setattr(
        db, "execute", lambda *_args, **_kwargs: SimpleNamespace(rowcount=1)
    )
    monkeypatch.setattr(db, "commit", lambda: None)
    try:
        runner._rollover(db, state, now_monotonic=2.0)
    finally:
        db.close()

    assert scalar_calls == 2
    assert fenced == [db]
    assert state.sweep_started_at == 101
    assert state.fixed_tail == 4
    assert state.durable_cursor == 0
    assert runner.runtime_frontier_queue_status()["rollover_finish_pending"] is False


def test_next_tail_read_failure_leaves_current_round_and_skips_cas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
    )
    state = _state(
        durable_cursor=1,
        sweep_started_at=100,
        fixed_tail=1,
    )
    runner._state = state
    db = Session()
    execute_calls: list[object] = []
    monkeypatch.setattr(
        db,
        "scalar",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            ConnectionError("next tail unavailable")
        ),
    )
    monkeypatch.setattr(
        db,
        "execute",
        lambda *args, **kwargs: execute_calls.append((args, kwargs)),
    )
    try:
        with pytest.raises(ConnectionError, match="next tail unavailable"):
            runner._rollover(db, state, now_monotonic=2.0)
    finally:
        db.close()

    assert execute_calls == []
    assert state.sweep_started_at == 100
    assert state.fixed_tail == 1
    assert state.durable_cursor == 1
    assert runner.runtime_frontier_queue_status()["rollover_finish_pending"] is False


def test_same_version_restart_reuses_all_durable_round_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = _adaptive_policy(threshold=50)
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        sweep_policy=policy,
    )
    row = SweepState(
        id=1,
        cursor=3,
        sweep_started_at=decode_project_second(100),
        fixed_tail=7,
        threshold_round=321,
        urgency_policy_version=policy.urgency_policy_version,
    )
    db = Session()
    rollback_calls = 0

    def rollback() -> None:
        nonlocal rollback_calls
        rollback_calls += 1

    monkeypatch.setattr(db, "rollback", rollback)
    monkeypatch.setattr(db, "get", lambda *_args, **_kwargs: row)
    try:
        state = runner._ensure_state(db, now_monotonic=1.0)
    finally:
        db.close()

    assert rollback_calls == 2
    assert state.durable_cursor == 3
    assert state.sweep_started_at == 100
    assert state.fixed_tail == 7
    assert state.threshold_round == 321
    assert state.urgency_policy_version == policy.urgency_policy_version
    assert state.round_stats.recovered_round is True


def test_recovered_rollover_holds_threshold_and_cas_compares_all_round_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threshold_calls: list[object] = []
    policy = FrontierSweepPolicy(
        urgency_policy_version="adaptive-test-v1",
        threshold_initial=50,
        threshold_min=0,
        fetch_urgency=lambda facts: facts.score,
        next_threshold=lambda stats: threshold_calls.append(stats) or 999,
    )
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        sweep_policy=policy,
    )
    state = _state(
        durable_cursor=2,
        sweep_started_at=100,
        fixed_tail=2,
        threshold_round=321,
        urgency_policy_version=policy.urgency_policy_version,
        recovered_round=True,
    )
    runner._state = state
    db = Session()
    scalar_values = iter((5, 101))
    cas_parameters: list[dict[str, object]] = []
    monkeypatch.setattr(db, "scalar", lambda *_args, **_kwargs: next(scalar_values))

    def execute(_statement: object, parameters: dict[str, object]) -> object:
        cas_parameters.append(parameters)
        return SimpleNamespace(rowcount=1)

    monkeypatch.setattr(db, "execute", execute)
    monkeypatch.setattr(db, "commit", lambda: None)
    try:
        runner._rollover(db, state, now_monotonic=2.0)
    finally:
        db.close()

    assert threshold_calls == []
    assert state.threshold_round == 321
    assert state.fixed_tail == 5
    assert cas_parameters == [
        {
            "new_cursor": 0,
            "new_sweep_started_at": 101,
            "new_fixed_tail": 5,
            "new_threshold_round": 321,
            "new_urgency_policy_version": policy.urgency_policy_version,
            "expected_cursor": 2,
            "expected_sweep_started_at": 100,
            "expected_fixed_tail": 2,
            "expected_threshold_round": 321,
            "expected_urgency_policy_version": policy.urgency_policy_version,
        }
    ]


def test_rollover_commit_unknown_accepts_only_complete_new_round_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aichiver.application.execution.frontier.runner as frontier_module

    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
    )
    state = _state(
        durable_cursor=1,
        sweep_started_at=100,
        fixed_tail=1,
    )
    runner._state = state
    db = Session()
    scalar_values = iter((4, 101))
    monkeypatch.setattr(db, "scalar", lambda *_args, **_kwargs: next(scalar_values))
    monkeypatch.setattr(
        db,
        "execute",
        lambda *_args, **_kwargs: SimpleNamespace(rowcount=1),
    )
    monkeypatch.setattr(
        db,
        "commit",
        lambda: (_ for _ in ()).throw(ConnectionError("ack lost")),
    )
    monkeypatch.setattr(
        frontier_module,
        "_sweep_readback",
        lambda _db: SweepStateReadback(
            cursor=0,
            sweep_started_at=101,
            fixed_tail=4,
            threshold_round=0,
            urgency_policy_version=_POLICY_VERSION,
        ),
    )
    try:
        runner._rollover(db, state, now_monotonic=2.0)
    finally:
        db.close()

    assert state.sweep_started_at == 101
    assert state.fixed_tail == 4
    assert state.durable_cursor == 0
    assert runner.runtime_frontier_queue_status()["coordination_blocked"] is False


def test_fast_burst_yields_to_ordinary_backlog_then_resets() -> None:
    coordinator = _FastCoordinator((1, 2, 3), max_burst=2)
    runner, _state_value = _fast_runner(
        _Worker(),
        coordinator,
        ordinary_ids=(10, 11),
    )
    db = Session()
    try:
        selections = tuple(runner.reserve_next(db) for _ in range(4))
    finally:
        db.close()

    assert [row.url_id for row in selections if row is not None] == [1, 2, 10, 3]
    assert coordinator.consecutive == 1
    assert runner.runtime_frontier_queue_status()["fast_in_flight_count"] == 3


def test_ordinary_queue_and_fast_lane_share_duplicate_guard() -> None:
    coordinator = _FastCoordinator((10,))
    runner, _state_value = _fast_runner(
        _Worker(),
        coordinator,
        ordinary_ids=(10,),
    )
    db = Session()
    try:
        selection = runner.reserve_next(db)
    finally:
        db.close()

    assert selection is not None and selection.url_id == 10
    assert coordinator.releases == [
        (10, FastFeedbackReleaseReason.ROUTE_CANCELLED)
    ]
    assert runner.runtime_frontier_queue_status()["fast_in_flight_count"] == 0


def test_ordinary_in_flight_excludes_the_same_queued_fast_url() -> None:
    coordinator = _FastCoordinator((10,))
    runner, state = _fast_runner(
        _Worker(),
        coordinator,
        ordinary_ids=(10,),
    )
    ordinary = state.dispatch_next()
    assert ordinary is not None
    db = Session()
    try:
        assert runner.reserve_next(db) is None
    finally:
        db.close()

    assert coordinator.releases == [
        (10, FastFeedbackReleaseReason.ROUTE_CANCELLED)
    ]
    assert state.owns_in_flight(ordinary)


def test_fast_reservation_failure_does_not_block_ordinary_dispatch() -> None:
    coordinator = _FastCoordinator((5,))
    coordinator.fail_reserve = True
    runner, _state_value = _fast_runner(
        _Worker(),
        coordinator,
        ordinary_ids=(10,),
    )
    db = Session()
    try:
        selection = runner.reserve_next(db)
    finally:
        db.close()

    assert selection is not None and selection.url_id == 10
    assert runner.runtime_frontier_queue_status()["fast_reserve_failures"] == 1


def test_fast_reservation_releases_hard_ineligible_and_uses_next_ticket() -> None:
    coordinator = _FastCoordinator((1, 2))
    runner, _state_value = _fast_runner(_Worker(), coordinator)
    runner._fast_candidate = (  # type: ignore[method-assign]
        lambda _db, _state, dispatch: (
            None
            if dispatch.url_id == 1
            else FrontierCandidate(dispatch.url_id, None, None)
        )
    )
    db = Session()
    try:
        selection = runner.reserve_next(db)
    finally:
        db.close()

    assert selection is not None and selection.url_id == 2
    assert coordinator.releases == [(1, FastFeedbackReleaseReason.EXCLUDED)]


@pytest.mark.parametrize(
    ("failure_mode", "release_reason"),
    (
        ("candidate_failure", FastFeedbackReleaseReason.FAILURE),
        ("excluded", FastFeedbackReleaseReason.EXCLUDED),
        ("dispatch_rejected", FastFeedbackReleaseReason.ROUTE_CANCELLED),
    ),
)
def test_indeterminate_preselection_release_retains_owner_for_release_only_recovery(
    failure_mode: str,
    release_reason: FastFeedbackReleaseReason,
) -> None:
    coordinator = _FastCoordinator((5,))
    coordinator.release_failures_remaining = 2
    worker = _Worker()
    runner, state = _fast_runner(worker, coordinator)

    if failure_mode == "candidate_failure":

        def candidate_failure(*_args: object) -> FrontierCandidate:
            raise RuntimeError("candidate readback failed")

        runner._fast_candidate = candidate_failure  # type: ignore[method-assign]
    elif failure_mode == "excluded":
        runner._fast_candidate = (  # type: ignore[method-assign]
            lambda *_args: None
        )
    else:
        runner._fast_candidate = (  # type: ignore[method-assign]
            lambda _db, _state, dispatch: FrontierCandidate(
                dispatch.url_id,
                None,
                "operator",
            )
        )

    db = Session()
    try:
        with pytest.raises(FrontierCoordinationBlocked):
            runner.reserve_next(db)

        status = runner.runtime_frontier_queue_status()
        assert status["fast_in_flight_count"] == 1
        assert status["fast_provisional_count"] == 1
        assert status["pending_fast_release_count"] == 1
        assert status["pending_fast_ticket_release_count"] == 1
        assert status["coordination_blocked"] is True
        assert runner.pending_recovery_count == 1
        assert state.in_flight_ids == ()
        assert worker.envelopes == []
        assert coordinator.in_flight[5].attempt_id == 1

        with pytest.raises(FrontierCoordinationBlocked):
            runner.reserve_next(db)

        still_blocked = runner.recover_pending(db)
        assert still_blocked is not None
        assert still_blocked["status"] == "recovery_blocked"
        assert still_blocked["worker_dispatched"] is False
        assert runner.pending_recovery_count == 1
        assert coordinator.in_flight[5].attempt_id == 1
        assert worker.envelopes == []

        recovered = runner.recover_pending(db)
    finally:
        db.close()

    assert recovered is not None
    assert recovered["url_id"] == 5
    assert recovered["status"] == release_reason.value
    assert recovered["worker_dispatched"] is False
    assert coordinator.releases == [(5, release_reason)]
    assert coordinator.fast_feedback_live_count == 0
    assert worker.envelopes == []
    assert runner.pending_recovery_count == 0
    final_status = runner.runtime_frontier_queue_status()
    assert final_status["fast_in_flight_count"] == 0
    assert final_status["fast_provisional_count"] == 0
    assert final_status["coordination_blocked"] is False


def test_fast_item_beyond_fixed_tail_dispatches_in_current_round() -> None:
    coordinator = _FastCoordinator((7,))
    runner, state = _fast_runner(
        _Worker(),
        coordinator,
        fixed_tail=3,
    )
    db = Session()
    try:
        selection = runner.reserve_next(db)
    finally:
        db.close()

    assert selection is not None and selection.url_id == 7
    assert state.owns_in_flight(selection)
    assert not state.can_rollover


def test_out_of_order_fast_completion_uses_the_shared_safe_prefix() -> None:
    coordinator = _FastCoordinator((1, 2))
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        fast_feedback=coordinator,  # type: ignore[arg-type]
        flush_every=100,
        flush_interval_seconds=3_600,
        min_sweep_interval_seconds=3_600,
    )
    state = _state(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=2,
    )
    runner._state = state
    runner._fast_candidate = (  # type: ignore[method-assign]
        lambda _db, _state, dispatch: FrontierCandidate(
            dispatch.url_id,
            None,
            None,
        )
    )
    db = Session()
    try:
        first = runner.reserve_next(db)
        second = runner.reserve_next(db)
        assert first is not None and second is not None
        runner._scan(
            _ScanDb(
                [
                    _scan_row(1, score=100, attempted_at=None),
                    _scan_row(2, score=100, attempted_at=None),
                ]
            ),  # type: ignore[arg-type]
            state,
            now_monotonic=1.0,
        )
        assert state.safe_cursor == 0
        runner.execute(db, second)
        assert state.safe_cursor == 0
        runner.execute(db, first)
    finally:
        db.close()

    assert state.safe_cursor == 2
    assert state.in_flight_ids == ()


def test_known_commit_private_receipt_settles_learning_and_forwards_all_feedback() -> None:
    discoveries = (object(), object())
    summaries = (object(),)
    page_observation = object()
    coordinator = _FastCoordinator((5,))
    worker = _ReceiptWorker(
        ProcessUrlResult.completed(page_reward=0.8),
        known_commit=True,
        page_observation=page_observation,
        discoveries=discoveries,
        summaries=summaries,
    )
    runner, state = _fast_runner(worker, coordinator)
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "completed"
    assert coordinator.settlements == [
        {
            "url_id": 5,
            "result": ProcessUrlResult.completed(page_reward=0.8),
            "known_commit": True,
            "page_observation": page_observation,
            "discoveries": discoveries,
            "summaries": summaries,
            "summaries_complete": True,
            "occupied_url_ids": frozenset({5}),
        }
    ]
    assert not state.owns_in_flight(selection)
    assert runner.runtime_frontier_queue_status()["fast_live_count"] == 0


def test_public_page_reward_is_not_promoted_to_training_authority() -> None:
    coordinator = _FastCoordinator((5,))
    runner, _state_value = _fast_runner(
        _Worker(ProcessUrlResult.completed(page_reward=0.9)),
        coordinator,
    )
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        assert runner.execute(db, selection)["status"] == "completed"
    finally:
        db.close()

    assert coordinator.settlements[0]["page_observation"] is None


def test_deferred_private_receipt_releases_without_training_feedback() -> None:
    coordinator = _FastCoordinator((5,))
    worker = _ReceiptWorker(
        ProcessUrlResult.deferred("rate-limited", retry_after_seconds=30),
        known_commit=False,
    )
    runner, state = _fast_runner(worker, coordinator)
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "deferred"
    assert coordinator.settlements[0]["known_commit"] is False
    assert coordinator.settlements[0]["discoveries"] == ()
    assert state.deferred_not_before(5) is not None
    assert runner.runtime_frontier_queue_status()["fast_live_count"] == 0


def test_fast_rediscovery_respects_the_shared_defer_deadline() -> None:
    coordinator = _FastCoordinator((5,))
    runner, state = _fast_runner(
        _Worker(
            ProcessUrlResult.deferred(
                "rate-limited",
                retry_after_seconds=30,
            )
        ),
        coordinator,
    )
    db = Session()
    try:
        first = runner.reserve_next(db)
        assert first is not None
        assert runner.execute(db, first)["status"] == "deferred"
        deadline = state.deferred_not_before(5)
        assert deadline is not None

        coordinator.queue.append(5)
        assert (
            runner.reserve_next(
                db,
                now_monotonic=deadline - 0.001,
            )
            is None
        )
        assert state.deferred_not_before(5) == deadline
        assert coordinator.releases == [
            (5, FastFeedbackReleaseReason.EXCLUDED)
        ]

        coordinator.queue.append(5)
        retried = runner.reserve_next(
            db,
            now_monotonic=deadline,
        )
    finally:
        db.close()

    assert retried is not None and retried.url_id == 5
    assert state.owns_in_flight(retried)
    assert state.deferred_not_before(5) is None


def test_deferred_receipt_cannot_claim_commit_or_publish_feedback() -> None:
    coordinator = _FastCoordinator((5,))
    worker = _ReceiptWorker(
        ProcessUrlResult.deferred("rate-limited", retry_after_seconds=30),
        known_commit=True,
        discoveries=(object(),),
    )
    runner, state = _fast_runner(worker, coordinator)
    runner.readback = lambda _db, _selection: ProcessingReadback(None, None)  # type: ignore[method-assign]
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "retry_pending"
    assert "known COMMIT must exactly match" in str(result["error"])
    assert coordinator.settlements == []
    assert coordinator.releases == []
    assert state.owns_in_flight(selection)


def test_learning_settlement_failure_is_fail_open_and_releases_ticket() -> None:
    coordinator = _FastCoordinator((5,))
    coordinator.fail_settlement = True
    worker = _ReceiptWorker(
        ProcessUrlResult.completed(page_reward=0.8),
        known_commit=True,
    )
    runner, state = _fast_runner(worker, coordinator)
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "completed"
    assert coordinator.releases == [
        (5, FastFeedbackReleaseReason.LEARNING_FAILURE)
    ]
    assert not state.owns_in_flight(selection)


def test_indeterminate_learning_failure_release_retries_only_the_release() -> None:
    coordinator = _FastCoordinator((5,))
    coordinator.fail_settlement = True
    coordinator.release_failures_remaining = 1
    worker = _ReceiptWorker(
        ProcessUrlResult.completed(page_reward=0.8),
        known_commit=True,
    )
    runner, state = _fast_runner(worker, coordinator)
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        result = runner.execute(db, selection)

        assert result["status"] == "recovery_blocked"
        assert state.owns_in_flight(selection)
        assert coordinator.in_flight[5].attempt_id == 1
        assert len(worker.envelopes) == 1

        recovered = runner.recover_pending(db)
    finally:
        db.close()

    assert recovered is not None and recovered["status"] == "completed"
    assert len(worker.envelopes) == 1
    assert not state.owns_in_flight(selection)
    assert coordinator.releases == [
        (5, FastFeedbackReleaseReason.LEARNING_FAILURE)
    ]


def test_ordinary_known_commit_can_publish_next_hop_feedback() -> None:
    discovery = object()
    summary = object()
    coordinator = _FastCoordinator()
    worker = _ReceiptWorker(
        ProcessUrlResult.completed(page_reward=0.4),
        known_commit=True,
        discoveries=(discovery,),
        summaries=(summary,),
    )
    runner, _state_value = _fast_runner(
        worker,
        coordinator,
        ordinary_ids=(1,),
    )
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        assert runner.execute(db, selection)["status"] == "completed"
    finally:
        db.close()

    assert coordinator.settlements[0]["url_id"] == 1
    assert coordinator.settlements[0]["discoveries"] == (discovery,)
    assert coordinator.settlements[0]["summaries"] == (summary,)
    assert coordinator.settlements[0]["summaries_complete"] is True


def test_fast_failure_without_durable_change_retries_same_ticket() -> None:
    coordinator = _FastCoordinator((5,))
    worker = _Worker(failure=RuntimeError("worker vanished"))
    runner, state = _fast_runner(worker, coordinator)
    runner.readback = lambda _db, _selection: ProcessingReadback(None, None)  # type: ignore[method-assign]
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        result = runner.execute(db, selection)
        retry = runner.reserve_next(db)
    finally:
        db.close()

    assert result["status"] == "retry_pending"
    assert retry == selection
    assert state.owns_in_flight(selection)
    assert coordinator.fast_feedback_live_count == 1
    assert coordinator.releases == []


def test_fast_retry_obeys_max_burst_before_reusing_the_same_ticket() -> None:
    coordinator = _FastCoordinator((5,), max_burst=1)
    worker = _Worker(failure=RuntimeError("worker vanished"))
    runner, state = _fast_runner(
        worker,
        coordinator,
        ordinary_ids=(10,),
    )
    runner.readback = lambda _db, _selection: ProcessingReadback(None, None)  # type: ignore[method-assign]
    db = Session()
    try:
        first = runner.reserve_next(db)
        assert first is not None and first.url_id == 5
        assert runner.execute(db, first)["status"] == "retry_pending"

        ordinary = runner.reserve_next(db)
        retry = runner.reserve_next(db)
    finally:
        db.close()

    assert ordinary is not None and ordinary.url_id == 10
    assert retry == first
    assert state.owns_in_flight(first)
    assert coordinator.in_flight[5].attempt_id == 1
    assert coordinator.consecutive == 1


def test_fast_commit_unknown_readback_releases_without_update() -> None:
    coordinator = _FastCoordinator((5,))
    worker = _Worker(
        failure=_RemoteFailure(
            "TransactionOutcomeUnknown",
            "commit acknowledgement was lost",
        )
    )
    runner, state = _fast_runner(worker, coordinator)
    runner.readback = lambda _db, _selection: ProcessingReadback(100, None)  # type: ignore[method-assign]
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "settled_after_recovery"
    assert coordinator.settlements == []
    assert coordinator.releases == [
        (5, FastFeedbackReleaseReason.COMMIT_UNKNOWN)
    ]
    assert not state.owns_in_flight(selection)


def test_indeterminate_recovery_release_keeps_every_owner_until_retry() -> None:
    coordinator = _FastCoordinator((5,))
    coordinator.release_failures_remaining = 1
    worker = _Worker(
        failure=_RemoteFailure(
            "TransactionOutcomeUnknown",
            "commit acknowledgement was lost",
        )
    )
    runner, state = _fast_runner(worker, coordinator)
    runner.readback = lambda _db, _selection: ProcessingReadback(100, None)  # type: ignore[method-assign]
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        result = runner.execute(db, selection)

        assert result["status"] == "recovery_blocked"
        assert state.owns_in_flight(selection)
        assert coordinator.in_flight[5].attempt_id == 1
        assert runner.runtime_frontier_queue_status()[
            "pending_fast_release_count"
        ] == 1
        with pytest.raises(FrontierCoordinationBlocked):
            runner.reserve_next(db)

        recovered = runner.recover_pending(db)
    finally:
        db.close()

    assert recovered is not None
    assert recovered["status"] == "settled_after_recovery"
    assert not state.owns_in_flight(selection)
    assert coordinator.fast_feedback_live_count == 0
    assert runner.pending_recovery_count == 0
    assert runner.runtime_frontier_queue_status()["coordination_blocked"] is False


def test_fast_timeout_readback_releases_with_timeout_reason() -> None:
    class WorkerTimedOut(RuntimeError):
        pass

    coordinator = _FastCoordinator((5,))
    runner, _state_value = _fast_runner(
        _Worker(failure=WorkerTimedOut("deadline")),
        coordinator,
    )
    runner.readback = lambda _db, _selection: ProcessingReadback(100, None)  # type: ignore[method-assign]
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "settled_after_recovery"
    assert coordinator.releases == [(5, FastFeedbackReleaseReason.TIMEOUT)]


def test_fast_recovery_exclusion_releases_without_retry() -> None:
    coordinator = _FastCoordinator((5,))
    runner, state = _fast_runner(
        _Worker(failure=RuntimeError("route changed")),
        coordinator,
    )
    runner.readback = lambda _db, _selection: ProcessingReadback(  # type: ignore[method-assign]
        None,
        "operator",
    )
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        result = runner.execute(db, selection)
    finally:
        db.close()

    assert result["status"] == "excluded_after_recovery"
    assert coordinator.releases == [(5, FastFeedbackReleaseReason.EXCLUDED)]
    assert not state.owns_in_flight(selection)


def test_fast_route_cancellation_releases_shared_in_flight_selection() -> None:
    coordinator = _FastCoordinator((5,))
    runner, state = _fast_runner(_Worker(), coordinator)
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        runner.leadership = _UnavailableLeadership()
        with pytest.raises(CoordinatorLeadershipUnavailable):
            runner.execute(db, selection)
    finally:
        db.close()

    assert coordinator.releases == [
        (5, FastFeedbackReleaseReason.ROUTE_CANCELLED)
    ]
    assert not state.owns_in_flight(selection)


def test_indeterminate_route_release_is_retried_without_dispatching_worker() -> None:
    coordinator = _FastCoordinator((5,))
    coordinator.release_failures_remaining = 1
    worker = _Worker()
    runner, state = _fast_runner(worker, coordinator)
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        runner.leadership = _UnavailableLeadership()
        with pytest.raises(FrontierCoordinationBlocked, match="indeterminate"):
            runner.execute(db, selection)

        assert worker.envelopes == []
        assert state.owns_in_flight(selection)
        assert coordinator.in_flight[5].attempt_id == 1
        runner.leadership = None
        recovered = runner.recover_pending(db)
    finally:
        db.close()

    assert recovered is not None and recovered["status"] == "route_cancelled"
    assert recovered["worker_dispatched"] is False
    assert not state.owns_in_flight(selection)
    assert coordinator.fast_feedback_live_count == 0


def test_shutdown_clears_queued_in_flight_and_blocked_fast_owners() -> None:
    coordinator = _FastCoordinator((5, 6))
    runner, state = _fast_runner(
        _Worker(failure=RuntimeError("worker vanished")),
        coordinator,
    )
    runner.readback = lambda *_args: (_ for _ in ()).throw(  # type: ignore[method-assign]
        ConnectionError("readback unavailable")
    )
    db = Session()
    try:
        selection = runner.reserve_next(db)
        assert selection is not None
        assert runner.execute(db, selection)["status"] == "recovery_blocked"
        runner.close()
        with pytest.raises(RuntimeError, match="closed"):
            runner.reserve_next(db)
    finally:
        db.close()

    assert coordinator.clears == [
        (FastFeedbackReleaseReason.SHUTDOWN, False)
    ]
    assert coordinator.fast_feedback_live_count == 0
    assert not state.owns_in_flight(selection)
    assert runner.pending_recovery_count == 0


def test_failed_shutdown_blocks_dispatch_and_retries_owner_release() -> None:
    coordinator = _FastCoordinator((5,))
    coordinator.clear_failures_remaining = 1
    runner, _state_value = _fast_runner(_Worker(), coordinator)

    with pytest.raises(
        FrontierCoordinationBlocked,
        match="shutdown release is indeterminate",
    ):
        runner.close()

    status = runner.runtime_frontier_queue_status()
    assert status["coordination_blocked"] is True
    assert status["closed"] is False
    assert coordinator.fast_feedback_live_count == 1
    with pytest.raises(FrontierCoordinationBlocked, match="coordination is blocked"):
        runner.reserve_next(Session())

    runner.close()

    status = runner.runtime_frontier_queue_status()
    assert status["closed"] is True
    assert coordinator.fast_feedback_live_count == 0


def test_rollover_clears_lossable_fast_queue_and_reopens_lane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator = _FastCoordinator((7,))
    runner, state = _fast_runner(_Worker(), coordinator, fixed_tail=0)
    assert state.can_rollover
    db = Session()
    scalar_values = iter((4, 101))
    monkeypatch.setattr(db, "scalar", lambda *_args, **_kwargs: next(scalar_values))
    monkeypatch.setattr(
        db,
        "execute",
        lambda *_args, **_kwargs: SimpleNamespace(rowcount=1),
    )
    monkeypatch.setattr(db, "commit", lambda: None)
    try:
        runner._rollover(db, state, now_monotonic=2.0)
    finally:
        db.close()

    assert coordinator.clears == [
        (FastFeedbackReleaseReason.ROLLOVER, True)
    ]
    assert coordinator.releases == [(7, FastFeedbackReleaseReason.ROLLOVER)]
    assert state.fixed_tail == 4


def test_scan_does_not_duplicate_a_queued_fast_url() -> None:
    coordinator = _FastCoordinator((2,))
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        fast_feedback=coordinator,  # type: ignore[arg-type]
    )
    state = _state(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=3,
    )
    db = _ScanDb(
        [
            _scan_row(1, score=100, attempted_at=None),
            _scan_row(2, score=100, attempted_at=None),
            _scan_row(3, score=100, attempted_at=None),
        ]
    )

    runner._scan(db, state, now_monotonic=1.0)  # type: ignore[arg-type]

    assert state.queue_ids == (1, 3)
    assert state.round_stats.considered_count == 2
    assert state.round_stats.selected_count == 2


def test_max_burst_fast_in_flight_url_is_excluded_from_ordinary_scan() -> None:
    coordinator = _FastCoordinator(max_burst=1)
    dispatch = FastFeedbackDispatch(2, 1)
    coordinator.in_flight[2] = dispatch
    coordinator.consecutive = coordinator.max_burst
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        fast_feedback=coordinator,  # type: ignore[arg-type]
    )
    state = _state(
        durable_cursor=0,
        sweep_started_at=100,
        fixed_tail=3,
    )
    db = _ScanDb(
        [
            _scan_row(1, score=100, attempted_at=None),
            _scan_row(2, score=100, attempted_at=None),
            _scan_row(3, score=100, attempted_at=None),
        ]
    )

    runner._scan(db, state, now_monotonic=1.0)  # type: ignore[arg-type]

    assert state.queue_ids == (1, 3)
    assert 2 not in state.queue_ids
    assert state.round_stats.considered_count == 2
    assert state.round_stats.selected_count == 2
