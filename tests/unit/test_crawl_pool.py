from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock

import pytest

from webarchiver.application.crawl_plans import PlanOutcome
from webarchiver.application.crawl_pool import CrawlPool
from webarchiver.application.frontier import RoutedSweepPoll
from webarchiver.application.plan_scheduler import ActivePlanScheduler
from webarchiver.application.sweep_frontier import SweepItem, SweepPoll
from webarchiver.route_packages.execution_context import (
    bind_execution_scope,
    current_execution_scope,
)
from webarchiver.route_packages.routing import RouteDecision, RouteReason


class _Session:
    def __init__(
        self,
        identifier: int,
        events: list[str],
        execution_scope: object,
        *,
        close_failure: BaseException | None = None,
    ) -> None:
        self.identifier = identifier
        self.events = events
        self.execution_scope = execution_scope
        self.close_failure = close_failure
        self.closed = False
        self.close_calls = 0

    def close(self) -> None:
        execution_scope = current_execution_scope()
        assert execution_scope is self.execution_scope
        execution_scope.assert_active()
        self.close_calls += 1
        self.closed = True
        self.events.append(f"session_close:{self.identifier}")
        if self.close_failure is not None:
            raise self.close_failure


class _Sessions:
    def __init__(
        self,
        events: list[str] | None = None,
        *,
        close_failures: dict[int, BaseException] | None = None,
    ) -> None:
        self.events = events if events is not None else []
        self.close_failures = close_failures or {}
        self.created: list[_Session] = []
        self._lock = Lock()

    def __call__(self) -> _Session:
        execution_scope = current_execution_scope()
        execution_scope.assert_active()
        with self._lock:
            identifier = len(self.created)
            session = _Session(
                identifier,
                self.events,
                execution_scope,
                close_failure=self.close_failures.get(identifier),
            )
            self.created.append(session)
            self.events.append(f"session_open:{identifier}")
            return session


@dataclass(frozen=True, slots=True)
class _Blocked:
    decision: RouteDecision
    reason: RouteReason


class _GlobalScope:
    def __init__(
        self,
        frontier: _Frontier,
        identifier: int,
        *,
        allowed: bool,
    ) -> None:
        self.frontier = frontier
        self.identifier = identifier
        self.allowed = allowed
        self.active = False
        self.exit_calls = 0

    @property
    def can_execute(self) -> bool:
        return self.active and self.allowed

    def __enter__(self) -> _GlobalScope:
        if self.active or self.exit_calls:
            raise RuntimeError("global scope cannot be entered twice")
        self.active = True
        self.frontier.events_log.append(f"global_scope_enter:{self.identifier}")
        return self

    def __exit__(self, _exception_type, _exception, _traceback) -> None:
        self.exit_calls += 1
        if self.exit_calls != 1:
            raise AssertionError("global scope closed more than once")
        if not self.active:
            raise AssertionError("inactive global scope was closed")
        self.frontier.events_log.append(f"global_scope_exit:{self.identifier}")
        self.active = False

    def assert_active(self) -> None:
        if not self.can_execute or self.exit_calls:
            raise RuntimeError("global scope is not active")

    def quarantine(self, _cause: BaseException | None = None) -> None:
        self.active = False


class _Admission:
    decision = RouteDecision.RUN
    package_id = 7

    def __init__(self, scope: _RouteScope) -> None:
        self._scope = scope

    def assert_active(self) -> None:
        self._scope.assert_active()


class _RouteScope:
    def __init__(
        self,
        frontier: _Frontier,
        *,
        session_factory: Callable[[], _Session],
        exclude_url_ids: frozenset[int],
    ) -> None:
        self.frontier = frontier
        self.session_factory = session_factory
        self.exclude_url_ids = exclude_url_ids
        self.active = False
        self.exit_calls = 0
        self.exit_exception_type: type[BaseException] | None = None
        self.selection_session: _Session | None = None
        self.routed: RoutedSweepPoll | None = None

    @property
    def can_execute(self) -> bool:
        return self.active and self.exit_calls == 0

    def __enter__(self) -> RoutedSweepPoll:
        if self.active or self.exit_calls:
            raise RuntimeError("route scope cannot be entered twice")
        self.active = True
        self.frontier.events_log.append("route_scope_enter")
        event = self.frontier.events.popleft() if self.frontier.events else "rollover"
        if isinstance(event, _Blocked):
            self.routed = RoutedSweepPoll(
                poll=None,
                blocked=event.decision,
                reason=event.reason,
            )
        else:
            with bind_execution_scope(self):
                self.selection_session = self.session_factory()
                try:
                    self.frontier.polls += 1
                    self.frontier.events_log.append("poll")
                    if isinstance(event, SweepItem):
                        if event.url_id in self.exclude_url_ids:
                            raise AssertionError("excluded URL was selected")
                        poll = SweepPoll(kind="item", round_number=1, item=event)
                        self.routed = RoutedSweepPoll(
                            poll=poll,
                            admission=_Admission(self),
                            _route_scope=self,
                            _execution_scope=self,
                        )
                        self.frontier.item_scopes[event.url_id] = self
                    else:
                        kind = str(event)
                        self.routed = RoutedSweepPoll(
                            poll=SweepPoll(
                                kind=kind,  # type: ignore[arg-type]
                                round_number=2 if kind == "rollover" else 1,
                                completed_round_number=(
                                    1 if kind == "rollover" else None
                                ),
                            )
                        )
                finally:
                    self.selection_session.close()
        self.frontier.routed.append(self.routed)
        return self.routed

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        _exception: BaseException | None,
        _traceback,
    ) -> None:
        self.exit_calls += 1
        if self.exit_calls != 1:
            raise AssertionError("route scope closed more than once")
        if not self.active:
            raise AssertionError("inactive route scope was closed")
        self.exit_exception_type = exception_type
        self.frontier.events_log.append("route_scope_exit")
        self.active = False

    def assert_active(self) -> None:
        if not self.active or self.exit_calls:
            raise RuntimeError("route scope is not active")

    def quarantine(self, _cause: BaseException | None = None) -> None:
        self.active = False


class _Sweep:
    def __init__(self, frontier: _Frontier) -> None:
        self.frontier = frontier
        self.requeued: list[SweepItem] = []
        self.active_at_requeue: list[bool] = []

    def defer_selected_to_back(self, item: SweepItem) -> bool:
        scope = self.frontier.item_scopes[item.url_id]
        self.active_at_requeue.append(scope.active)
        self.frontier.events_log.append("requeue")
        self.requeued.append(item)
        return True


class _Frontier:
    def __init__(
        self,
        events: list[SweepItem | str | _Blocked],
        *,
        results: dict[int, dict[str, object] | BaseException] | None = None,
        events_log: list[str] | None = None,
        execution_allowed: list[bool] | None = None,
    ) -> None:
        self.events = deque(events)
        self.results = results or {}
        self.events_log = events_log if events_log is not None else []
        self.sweep = _Sweep(self)
        self.flushes = 0
        self.polls = 0
        self.executed: list[int] = []
        self.scopes: list[_RouteScope] = []
        self.global_scopes: list[_GlobalScope] = []
        self.routed: list[RoutedSweepPoll] = []
        self.item_scopes: dict[int, _RouteScope] = {}
        self.flush_calls: list[tuple[object, _GlobalScope]] = []
        self._execution_allowed = deque(execution_allowed or [])

    def route_next_session(self, session_factory, *, exclude_url_ids=frozenset()):
        self.events_log.append("route_next_session")
        scope = _RouteScope(
            self,
            session_factory=session_factory,
            exclude_url_ids=frozenset(exclude_url_ids),
        )
        self.scopes.append(scope)
        return scope

    def execution_scope(self) -> _GlobalScope:
        allowed = self._execution_allowed.popleft() if self._execution_allowed else True
        scope = _GlobalScope(self, len(self.global_scopes), allowed=allowed)
        self.global_scopes.append(scope)
        return scope

    def run_routed(
        self,
        _db,
        routed: RoutedSweepPoll,
    ) -> dict[str, object]:
        assert current_execution_scope() is routed.execution_scope
        routed.assert_active()
        item = routed.item
        if item is None:
            raise AssertionError("worker received a non-item poll")
        self.events_log.append("run_routed")
        self.executed.append(item.url_id)
        result = self.results.get(
            item.url_id,
            {"status": "captured", "url_id": item.url_id},
        )
        if isinstance(result, BaseException):
            raise result
        return result

    def flush(self, db, *, global_scope: _GlobalScope) -> int:
        assert current_execution_scope() is global_scope
        global_scope.assert_active()
        self.events_log.append("flush")
        self.flushes += 1
        self.flush_calls.append((db, global_scope))
        return 1


class _Plans:
    def __init__(
        self,
        outcomes: list[PlanOutcome | None],
        *,
        clock: _PollClock | None = None,
    ) -> None:
        self._outcomes = deque(outcomes)
        self.calls: list[tuple[object, ActivePlanScheduler, _GlobalScope]] = []
        self.call_times: list[float] = []
        self._clock = clock
        self._lock = Lock()

    def run_next_due(
        self,
        db,
        *,
        scheduler: ActivePlanScheduler,
        global_scope: _GlobalScope,
    ):
        assert current_execution_scope() is global_scope
        global_scope.assert_active()
        with self._lock:
            self.calls.append((db, scheduler, global_scope))
            if self._clock is not None:
                self.call_times.append(self._clock.monotonic())
            return self._outcomes.popleft()

    @property
    def call_count(self) -> int:
        with self._lock:
            return len(self.calls)


class _PollClock:
    def __init__(self) -> None:
        self._now = 0.0
        self.sleeps: list[float] = []
        self._lock = Lock()

    def monotonic(self) -> float:
        with self._lock:
            return self._now

    def sleep(self, seconds: float) -> None:
        assert seconds > 0
        with self._lock:
            self.sleeps.append(seconds)
            self._now += seconds


class _PlanSchedulerProbe:
    def __init__(
        self,
        clock: _PollClock,
        *,
        retry_count: int = 0,
        wake_after: float | None = 0.0,
    ) -> None:
        self._clock = clock
        self._retry_count = retry_count
        self._wake_at = (
            None if wake_after is None else clock.monotonic() + wake_after
        )

    @property
    def retry_count(self) -> int:
        return self._retry_count

    @property
    def has_active_plans(self) -> bool:
        return True

    def seconds_until_wakeup(self) -> float | None:
        if self._wake_at is None:
            return None
        return max(0.0, self._wake_at - self._clock.monotonic())

    def status(self) -> dict[str, object]:
        return {
            "retry_count": self.retry_count,
            "next_wakeup_seconds": self.seconds_until_wakeup(),
        }


def _item(identifier: int = 1) -> SweepItem:
    return SweepItem(
        url_id=identifier,
        url=f"https://example.test/{identifier}",
        apex_id=1,
        apex_hostname="example.test",
    )


def _pool(
    frontier: _Frontier,
    *,
    sessions: _Sessions | None = None,
    plan_runner=None,
    plan_workers: int = 1,
    plan_scheduler: ActivePlanScheduler | None = None,
    workers: int = 1,
    idle_sleep_seconds: float = 0,
    plan_poll_seconds: float = 0,
) -> CrawlPool:
    return CrawlPool(
        frontier,  # type: ignore[arg-type]
        workers=workers,
        session_factory=sessions or _Sessions(),
        idle_sleep_seconds=idle_sleep_seconds,
        plan_runner=plan_runner,
        plan_workers=plan_workers,
        plan_poll_seconds=plan_poll_seconds,
        plan_scheduler=plan_scheduler,
    )


@pytest.mark.parametrize(
    ("keyword", "value"),
    [
        ("workers", 0),
        ("plan_workers", -1),
        ("idle_sleep_seconds", -0.1),
        ("plan_poll_seconds", -0.1),
        ("sweep_scan_quantum", 0),
        ("sweep_scan_quantum", True),
    ],
)
def test_constructor_rejects_invalid_scheduler_capacity(keyword: str, value: object) -> None:
    arguments = {
        "workers": 1,
        "plan_workers": 0,
        "idle_sleep_seconds": 0,
        "plan_poll_seconds": 0,
        keyword: value,
    }
    with pytest.raises(ValueError):
        CrawlPool(
            _Frontier([]),  # type: ignore[arg-type]
            session_factory=_Sessions(),
            **arguments,
        )


def test_sweep_worker_keeps_route_scope_through_session_close_and_settlement() -> None:
    events: list[str] = []
    sessions = _Sessions(events)
    frontier = _Frontier([_item()], events_log=events)
    observed: list[dict[str, object]] = []

    evidence = _pool(frontier, sessions=sessions).crawl(
        max_iterations=1,
        on_result=observed.append,
    )

    assert evidence["stop_reason"] == "max_iterations"
    assert evidence["iterations"] == 1
    assert evidence["status_counts"] == {"captured": 1}
    assert observed == [{"status": "captured", "url_id": 1}]
    assert frontier.executed == [1]
    assert frontier.flushes == 1
    assert len(sessions.created) == 3
    assert all(session.closed for session in sessions.created)
    assert all(session.close_calls == 1 for session in sessions.created)
    assert events.index("route_scope_enter") < events.index("session_open:0")
    assert events.index("session_open:0") < events.index("poll")
    assert events.index("poll") < events.index("session_close:0")
    assert events.index("session_close:0") < events.index("session_open:1")
    assert events.index("session_open:1") < events.index("run_routed")
    assert events.index("run_routed") < events.index("session_close:1")
    assert events.index("session_close:1") < events.index("route_scope_exit")
    assert events.index("route_scope_exit") < events.index("global_scope_enter:0")
    assert events.index("global_scope_enter:0") < events.index("session_open:2")
    assert events.index("session_open:2") < events.index("flush")
    assert events.index("flush") < events.index("session_close:2")
    assert events.index("session_close:2") < events.index("global_scope_exit:0")
    assert frontier.scopes[0].selection_session is sessions.created[0]
    assert sessions.created[0].execution_scope is frontier.scopes[0]
    assert sessions.created[1].execution_scope is frontier.scopes[0]
    assert sessions.created[2].execution_scope is frontier.global_scopes[0]
    assert frontier.flush_calls == [(sessions.created[2], frontier.global_scopes[0])]
    assert frontier.routed[0].admission is not None
    with pytest.raises(RuntimeError, match="not active"):
        frontier.routed[0].assert_active()


def test_worker_failure_requeues_while_active_and_closes_scope_once() -> None:
    item = _item()
    frontier = _Frontier(
        [item],
        results={item.url_id: RuntimeError("worker died")},
    )

    evidence = _pool(frontier).crawl(max_iterations=1)

    assert evidence["status_counts"] == {"worker_error": 1}
    assert frontier.sweep.requeued == [item]
    assert frontier.sweep.active_at_requeue == [True]
    assert frontier.events_log.index("requeue") < frontier.events_log.index(
        "route_scope_exit"
    )
    assert len(frontier.scopes) == 1
    assert frontier.scopes[0].exit_calls == 1
    assert frontier.scopes[0].exit_exception_type is RuntimeError


def test_maintenance_block_does_not_poll_or_consume_an_iteration() -> None:
    events: list[str] = []
    sessions = _Sessions(events)
    frontier = _Frontier(
        [_Blocked(RouteDecision.MAINTENANCE, RouteReason.GLOBAL_GATE_BUSY)],
        events_log=events,
    )
    stop_checks = 0

    def stop_after_one_coordinator_pass() -> bool:
        nonlocal stop_checks
        stop_checks += 1
        return stop_checks > 1

    evidence = _pool(frontier, sessions=sessions).crawl(
        stop_requested=stop_after_one_coordinator_pass
    )

    assert evidence["stop_reason"] == "stopped"
    assert evidence["iterations"] == 0
    assert evidence["dispatched"] == 0
    assert frontier.polls == 0
    assert frontier.executed == []
    assert len(frontier.scopes) == 1
    assert frontier.scopes[0].exit_calls == 1
    assert frontier.scopes[0].selection_session is None
    assert len(sessions.created) == 1
    assert frontier.flush_calls == [(sessions.created[0], frontier.global_scopes[0])]
    assert events.index("route_scope_exit") < events.index("global_scope_enter:0")
    assert events.index("global_scope_enter:0") < events.index("session_open:0")


def test_successful_execution_is_not_requeued_when_worker_session_close_fails() -> None:
    close_failure = RuntimeError("worker session close failed")
    events: list[str] = []
    sessions = _Sessions(events, close_failures={1: close_failure})
    frontier = _Frontier([_item()], events_log=events)

    with pytest.raises(RuntimeError, match="worker session close failed"):
        _pool(frontier, sessions=sessions).crawl(max_iterations=1)

    assert frontier.executed == [1]
    assert frontier.sweep.requeued == []
    assert frontier.scopes[0].exit_calls == 1
    assert frontier.scopes[0].exit_exception_type is None
    assert events.index("session_close:1") < events.index("route_scope_exit")
    assert frontier.flushes == 1
    assert len(sessions.created) == 3
    assert all(session.closed for session in sessions.created)


def test_plan_workers_receive_one_shared_scheduler_and_count_outcomes() -> None:
    events: list[str] = []
    scheduler = ActivePlanScheduler()
    plans = _Plans(
        [
            PlanOutcome(1, 10, "first", 7, "cancelled", "waiting"),
            PlanOutcome(2, 11, "second", 8, "completed"),
        ]
    )
    sessions = _Sessions(events)
    frontier = _Frontier([], events_log=events)

    evidence = _pool(
        frontier,
        sessions=sessions,
        plan_runner=plans,
        plan_workers=2,
        plan_scheduler=scheduler,
        workers=1,
    ).crawl(max_iterations=2)

    assert evidence["iterations"] == 2
    assert evidence["plans_dispatched"] == 2
    assert evidence["plan_status_counts"] == {"cancelled": 1, "completed": 1}
    assert len(plans.calls) == 2
    assert {id(call_scheduler) for _db, call_scheduler, _scope in plans.calls} == {
        id(scheduler)
    }
    assert all(db.closed for db, _scheduler, _scope in plans.calls)
    for db, _scheduler, scope in plans.calls:
        assert db.execution_scope is scope
        assert events.index(f"global_scope_enter:{scope.identifier}") < events.index(
            f"session_open:{db.identifier}"
        )
        assert events.index(f"session_close:{db.identifier}") < events.index(
            f"global_scope_exit:{scope.identifier}"
        )
        assert scope.exit_calls == 1
    assert len(frontier.global_scopes) == 3
    assert frontier.flush_calls == [(sessions.created[2], frontier.global_scopes[2])]


def test_plan_capacity_is_disabled_when_no_plan_runner_exists() -> None:
    pool = _pool(_Frontier([]), plan_runner=None, plan_workers=3)

    evidence = pool.crawl(max_iterations=0)

    assert pool.plan_workers == 0
    assert pool.plan_scheduler is None
    assert "plans_dispatched" not in evidence


def test_immediate_shutdown_still_runs_a_gated_flush_session() -> None:
    events: list[str] = []
    sessions = _Sessions(events)
    frontier = _Frontier([], events_log=events)

    evidence = _pool(frontier, sessions=sessions).crawl(
        stop_requested=lambda: True,
    )

    assert evidence["stop_reason"] == "stopped"
    assert evidence["iterations"] == 0
    assert frontier.flushes == 1
    assert frontier.scopes == []
    assert len(frontier.global_scopes) == 1
    assert len(sessions.created) == 1
    assert sessions.created[0].closed is True
    assert frontier.flush_calls == [(sessions.created[0], frontier.global_scopes[0])]
    assert events == [
        "global_scope_enter:0",
        "session_open:0",
        "flush",
        "session_close:0",
        "global_scope_exit:0",
    ]


def test_waiting_cancellation_rounds_keep_the_plan_poll_cadence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _PollClock()
    monkeypatch.setattr("webarchiver.application.crawl_pool.time", clock)
    scheduler = _PlanSchedulerProbe(clock, wake_after=0)
    cancelled = PlanOutcome(1, 10, "refresh", 7, "cancelled", "waiting")
    # ``None`` is the scan that proves the first fixed-tail round complete.
    # Its still-due durable next_run_at must not make the next round immediate.
    plans = _Plans([cancelled, None, cancelled], clock=clock)

    evidence = _pool(
        _Frontier([]),
        plan_runner=plans,
        plan_scheduler=scheduler,  # type: ignore[arg-type]
        plan_poll_seconds=2,
    ).crawl(max_iterations=2)

    assert evidence["plan_status_counts"] == {"cancelled": 2}
    assert plans.call_times == pytest.approx([0, 2, 4])
    assert clock.sleeps == pytest.approx([2, 2])


@pytest.mark.parametrize(
    ("retry_count", "wake_after"),
    [(0, 0.0), (1, None)],
    ids=("already-due", "retry"),
)
def test_due_and_retry_polls_cannot_bypass_the_plan_poll_cadence(
    monkeypatch: pytest.MonkeyPatch,
    retry_count: int,
    wake_after: float | None,
) -> None:
    clock = _PollClock()
    monkeypatch.setattr("webarchiver.application.crawl_pool.time", clock)
    scheduler = _PlanSchedulerProbe(
        clock,
        retry_count=retry_count,
        wake_after=wake_after,
    )
    plans = _Plans([None, None, None], clock=clock)

    evidence = _pool(
        _Frontier([]),
        plan_runner=plans,
        plan_scheduler=scheduler,  # type: ignore[arg-type]
        plan_poll_seconds=3,
    ).crawl(stop_requested=lambda: plans.call_count >= 3)

    assert evidence["iterations"] == 0
    assert plans.call_times == pytest.approx([0, 3, 6])
    assert clock.sleeps == pytest.approx([3, 3])


@pytest.mark.parametrize("wake_after", [0.25, 30.0], ids=("near", "far"))
def test_future_next_run_at_remains_bounded_by_the_plan_poll_cadence(
    monkeypatch: pytest.MonkeyPatch,
    wake_after: float,
) -> None:
    clock = _PollClock()
    monkeypatch.setattr("webarchiver.application.crawl_pool.time", clock)
    scheduler = _PlanSchedulerProbe(clock, wake_after=wake_after)
    plans = _Plans([None, None], clock=clock)

    _pool(
        _Frontier([]),
        plan_runner=plans,
        plan_scheduler=scheduler,  # type: ignore[arg-type]
        plan_poll_seconds=2,
    ).crawl(stop_requested=lambda: plans.call_count >= 2)

    # A near future schedule cannot violate the minimum cadence; a far future
    # schedule cannot suppress the periodic refresh that discovers DB changes.
    assert plans.call_times == pytest.approx([0, 2])
    assert clock.sleeps == pytest.approx([2])
