from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor as RealThreadPoolExecutor
from threading import Event, Lock, Thread
import time

import pytest

import aichiver.application.execution.frontier.pool as crawl_pool_module
from aichiver.application.execution.periodic.runner import PeriodicTaskOutcome
from aichiver.application.execution.frontier.pool import CrawlPool
from aichiver.site_ai.extensions.frontier import FrontierSelection


class _Session:
    def __init__(
        self,
        identifier: int,
        events: list[str],
        *,
        close_failure: BaseException | None = None,
    ) -> None:
        self.identifier = identifier
        self.events = events
        self.close_failure = close_failure
        self.closed = False
        self.close_calls = 0

    def close(self) -> None:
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
        with self._lock:
            identifier = len(self.created)
            session = _Session(
                identifier,
                self.events,
                close_failure=self.close_failures.get(identifier),
            )
            self.created.append(session)
            self.events.append(f"session_open:{identifier}")
            return session


class _Frontier:
    def __init__(
        self,
        selections: list[FrontierSelection] | None = None,
        *,
        recoveries: list[dict[str, object] | None] | None = None,
        recovery_factory=None,
        results: dict[int, dict[str, object] | BaseException | object] | None = None,
        events: list[str] | None = None,
    ) -> None:
        self.selections = deque(selections or [])
        self.recoveries = deque(recoveries or [])
        self.recovery_factory = recovery_factory
        self.results = results or {}
        self.events = events if events is not None else []
        self.recovery_sessions: list[_Session] = []
        self.selection_sessions: list[_Session] = []
        self.worker_sessions: list[_Session] = []
        self.flush_sessions: list[_Session] = []
        self.selection_session_by_url: dict[int, _Session] = {}
        self.executed: list[FrontierSelection] = []
        self.recovery_calls = 0
        self.flushes = 0
        self._lock = Lock()

    def recover_pending(self, db: _Session) -> dict[str, object] | None:
        with self._lock:
            self.recovery_calls += 1
            call = self.recovery_calls
            self.recovery_sessions.append(db)
            self.events.append(f"recover:{call}")
            if self.recovery_factory is not None:
                return self.recovery_factory(call)
            return self.recoveries.popleft() if self.recoveries else None

    def reserve_next(self, db: _Session) -> FrontierSelection | None:
        with self._lock:
            self.selection_sessions.append(db)
            self.events.append("reserve")
            if not self.selections:
                return None
            selection = self.selections.popleft()
            self.selection_session_by_url[selection.url_id] = db
            return selection

    def execute(
        self,
        db: _Session,
        selection: FrontierSelection,
    ) -> dict[str, object]:
        selection_session = self.selection_session_by_url[selection.url_id]
        assert selection_session.closed
        assert db is not selection_session
        with self._lock:
            self.worker_sessions.append(db)
            self.executed.append(selection)
            self.events.append(f"execute:{selection.url_id}")
        result = self.results.get(
            selection.url_id,
            {"status": "completed", "url_id": selection.url_id},
        )
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            result = result(db, selection)
        return result  # type: ignore[return-value]

    def flush(self, db: _Session) -> int:
        self.flush_sessions.append(db)
        self.flushes += 1
        self.events.append("flush")
        return len(self.executed)


class _PeriodicScheduler:
    def __init__(self, *, has_enabled_plans: bool = True) -> None:
        self.has_enabled_plans = has_enabled_plans

    def seconds_until_wakeup(self) -> float | None:
        return 0.0 if self.has_enabled_plans else None

    def status(self) -> dict[str, object]:
        return {"has_enabled_plans": self.has_enabled_plans}


class _PeriodicTasks:
    def __init__(
        self,
        outcomes: list[PeriodicTaskOutcome | None | object],
        *,
        scheduler: _PeriodicScheduler | None = None,
        events: list[str] | None = None,
    ) -> None:
        self.outcomes = deque(outcomes)
        self.scheduler = scheduler or _PeriodicScheduler()
        self.events = events if events is not None else []
        self.calls: list[_Session] = []
        self.call_times: list[float] = []
        self.has_pending_recovery = False
        self._lock = Lock()

    def run_next_due(self, db: _Session) -> PeriodicTaskOutcome | None:
        with self._lock:
            self.calls.append(db)
            self.call_times.append(time.monotonic())
            self.events.append("periodic")
            result = self.outcomes.popleft() if self.outcomes else None
        if callable(result):
            result = result(db)
        return result  # type: ignore[return-value]

    @property
    def call_count(self) -> int:
        with self._lock:
            return len(self.calls)


def _selection(identifier: int = 1) -> FrontierSelection:
    return FrontierSelection(
        url_id=identifier,
        sweep_started_at=100,
        last_processing_attempted_at=None,
        suppression_reason=None,
    )


def _periodic_outcome(
    plan_id: int,
    status: str,
    *,
    dispatched: bool,
) -> PeriodicTaskOutcome:
    return PeriodicTaskOutcome(
        plan_id=plan_id,
        site_ai_package_id=7,
        apex_domain_id=None,
        task_name=f"task-{plan_id}",
        status=status,  # type: ignore[arg-type]
        worker_dispatched=dispatched,
    )


def _pool(
    frontier: _Frontier,
    *,
    sessions: _Sessions | None = None,
    workers: int = 1,
    periodic_runner: _PeriodicTasks | None = None,
    periodic_workers: int = 1,
    idle_sleep_seconds: float = 0,
    periodic_poll_seconds: float = 0,
) -> CrawlPool:
    return CrawlPool(
        frontier,  # type: ignore[arg-type]
        session_factory=sessions or _Sessions(frontier.events),  # type: ignore[arg-type]
        workers=workers,
        periodic_runner=periodic_runner,  # type: ignore[arg-type]
        periodic_workers=periodic_workers,
        idle_sleep_seconds=idle_sleep_seconds,
        periodic_poll_seconds=periodic_poll_seconds,
    )


@pytest.mark.parametrize(
    ("keyword", "value", "exception"),
    [
        ("workers", 0, ValueError),
        ("workers", True, TypeError),
        ("periodic_workers", -1, ValueError),
        ("periodic_workers", 1.5, TypeError),
        ("idle_sleep_seconds", -0.1, ValueError),
        ("periodic_poll_seconds", True, TypeError),
    ],
)
def test_constructor_rejects_invalid_capacity(
    keyword: str,
    value: object,
    exception: type[Exception],
) -> None:
    arguments = {
        "session_factory": _Sessions(),
        "periodic_workers": 0,
        keyword: value,
    }
    with pytest.raises(exception):
        CrawlPool(_Frontier(), **arguments)  # type: ignore[arg-type]


def test_frontier_uses_distinct_closed_sessions_and_exact_selection() -> None:
    events: list[str] = []
    sessions = _Sessions(events)
    selection = _selection()
    frontier = _Frontier([selection], events=events)
    observed: list[dict[str, object]] = []

    def observe(payload: dict[str, object]) -> None:
        assert frontier.worker_sessions[0].closed
        events.append("observed")
        observed.append(payload)

    evidence = _pool(frontier, sessions=sessions).crawl(
        max_iterations=1,
        on_result=observe,
    )

    assert evidence == {
        "profile": "crawl-pool-run-v1",
        "stop_reason": "max_iterations",
        "workers": 1,
        "iterations": 1,
        "dispatched": 1,
        "completed": 1,
        "elapsed_seconds": evidence["elapsed_seconds"],
        "status_counts": {"completed": 1},
    }
    assert observed == [{"status": "completed", "url_id": 1}]
    assert frontier.executed == [selection]
    assert len(sessions.created) == 4
    assert len({id(session) for session in sessions.created}) == 4
    assert all(
        session.closed and session.close_calls == 1 for session in sessions.created
    )
    recovery, selection_db, worker, flush = sessions.created
    assert frontier.recovery_sessions == [recovery]
    assert frontier.selection_sessions == [selection_db]
    assert frontier.worker_sessions == [worker]
    assert frontier.flush_sessions == [flush]
    assert events.index("session_close:1") < events.index("session_open:2")
    assert events.index("session_close:2") < events.index("observed")
    assert events.index("observed") < events.index("flush")


def test_frontier_recovery_does_not_consume_dispatch_budget() -> None:
    selection = _selection(2)
    frontier = _Frontier(
        [selection],
        recoveries=[
            {
                "status": "settled_after_recovery",
                "url_id": 1,
                "worker_dispatched": False,
            },
            None,
        ],
    )
    observed: list[dict[str, object]] = []

    evidence = _pool(frontier).crawl(
        max_iterations=1,
        on_result=observed.append,
    )

    assert evidence["iterations"] == 1
    assert evidence["dispatched"] == 1
    assert evidence["status_counts"] == {
        "completed": 1,
        "settled_after_recovery": 1,
    }
    assert [payload["url_id"] for payload in observed] == [1, 2]
    assert frontier.recovery_calls == 2
    assert frontier.executed == [selection]
    assert frontier.events.index("recover:2") < frontier.events.index("reserve")


def test_blocked_low_id_recovery_still_dispatches_higher_ids() -> None:
    frontier = _Frontier(
        [_selection(2)],
        recovery_factory=lambda _call: {
            "status": "recovery_blocked",
            "url_id": 1,
            "worker_dispatched": False,
        },
    )

    evidence = _pool(frontier).crawl(
        stop_requested=lambda: frontier.recovery_calls >= 2,
    )

    assert evidence["stop_reason"] == "stopped"
    assert evidence["iterations"] == 1
    assert evidence["dispatched"] == 1
    assert evidence["completed"] == 1
    assert evidence["status_counts"] == {
        "completed": 1,
        "recovery_blocked": 2,
    }
    assert frontier.recovery_calls == 2
    assert frontier.executed == [_selection(2)]


def test_shutdown_waits_for_worker_session_before_flush() -> None:
    started = Event()
    release = Event()
    finished = Event()

    def blocking_result(_db: _Session, _selection: FrontierSelection):
        started.set()
        assert release.wait(timeout=2)
        finished.set()
        return {"status": "completed", "url_id": 1}

    events: list[str] = []
    frontier = _Frontier(
        [_selection()],
        results={1: blocking_result},
        events=events,
    )
    result: dict[str, object] = {}
    failure: list[BaseException] = []

    def run() -> None:
        try:
            result.update(_pool(frontier).crawl(max_iterations=1))
        except BaseException as exc:
            failure.append(exc)

    thread = Thread(target=run)
    thread.start()
    assert started.wait(timeout=2)
    assert frontier.flushes == 0
    release.set()
    thread.join(timeout=2)

    assert not thread.is_alive()
    assert failure == []
    assert result["completed"] == 1
    assert finished.is_set()
    worker_session = frontier.worker_sessions[0]
    assert worker_session.closed
    assert events.index(f"session_close:{worker_session.identifier}") < events.index(
        "flush"
    )


def test_frontier_and_periodic_submit_to_one_executor(monkeypatch) -> None:
    executors: list[RecordingExecutor] = []

    class RecordingExecutor(RealThreadPoolExecutor):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self.callables: list[str] = []
            executors.append(self)

        def submit(self, function, /, *args, **kwargs):
            self.callables.append(function.__name__)
            return super().submit(function, *args, **kwargs)

    monkeypatch.setattr(crawl_pool_module, "ThreadPoolExecutor", RecordingExecutor)
    periodic = _PeriodicTasks([_periodic_outcome(1, "committed", dispatched=True)])
    frontier = _Frontier([_selection()])

    evidence = _pool(
        frontier,
        workers=1,
        periodic_runner=periodic,
        periodic_workers=1,
    ).crawl(max_iterations=2)

    assert len(executors) == 1
    assert executors[0]._max_workers == 2
    assert executors[0].callables == ["_execute_periodic", "_execute_frontier"]
    assert evidence["iterations"] == 2
    assert evidence["status_counts"] == {"completed": 1}
    assert evidence["periodic_dispatched"] == 1
    assert evidence["periodic_status_counts"] == {"committed": 1}


def test_periodic_recovery_outcome_does_not_consume_dispatch_budget() -> None:
    periodic = _PeriodicTasks(
        [
            _periodic_outcome(1, "settled_after_recovery", dispatched=False),
            _periodic_outcome(2, "committed", dispatched=True),
        ]
    )

    evidence = _pool(
        _Frontier(),
        periodic_runner=periodic,
    ).crawl(max_iterations=1)

    assert periodic.call_count == 2
    assert evidence["iterations"] == 1
    assert evidence["periodic_dispatched"] == 1
    assert evidence["periodic_status_counts"] == {
        "committed": 1,
        "settled_after_recovery": 1,
    }


def test_periodic_polling_observes_configured_cadence() -> None:
    periodic = _PeriodicTasks([None, None])

    evidence = _pool(
        _Frontier(),
        periodic_runner=periodic,
        idle_sleep_seconds=0.002,
        periodic_poll_seconds=0.02,
    ).crawl(stop_requested=lambda: periodic.call_count >= 2)

    assert evidence["stop_reason"] == "stopped"
    assert periodic.call_count == 2
    assert periodic.call_times[1] - periodic.call_times[0] >= 0.015


def test_worker_failure_stops_dispatch_but_drains_and_flushes() -> None:
    frontier = _Frontier(
        [_selection(1), _selection(2)],
        results={
            1: RuntimeError("worker session failed"),
            2: {"status": "completed", "url_id": 2},
        },
    )

    with pytest.raises(RuntimeError, match="worker session failed"):
        _pool(frontier, workers=2).crawl(max_iterations=2)

    assert {selection.url_id for selection in frontier.executed} == {1, 2}
    assert all(session.closed for session in frontier.worker_sessions)
    assert frontier.flushes == 1
    assert frontier.flush_sessions[0].closed


def test_selection_session_close_failure_prevents_worker_and_still_flushes() -> None:
    failure = RuntimeError("selection close failed")
    sessions = _Sessions(close_failures={1: failure})
    frontier = _Frontier([_selection()])

    with pytest.raises(RuntimeError, match="selection close failed"):
        _pool(frontier, sessions=sessions).crawl(max_iterations=1)

    assert frontier.executed == []
    assert frontier.flushes == 1
    assert len(sessions.created) == 3
    assert all(session.closed for session in sessions.created)


def test_zero_budget_dispatches_nothing_and_flushes_once() -> None:
    frontier = _Frontier([_selection()])

    evidence = _pool(frontier).crawl(max_iterations=0)

    assert evidence["stop_reason"] == "max_iterations"
    assert evidence["iterations"] == 0
    assert frontier.recovery_calls == 0
    assert frontier.executed == []
    assert frontier.flushes == 1


def test_bounded_empty_frontier_reports_queue_exhaustion() -> None:
    frontier = _Frontier()

    evidence = _pool(frontier).crawl(max_iterations=1)

    assert evidence["stop_reason"] == "queue_exhausted"
    assert evidence["iterations"] == 0
    assert frontier.recovery_calls == 3
    assert len(frontier.selection_sessions) == 3
    assert frontier.flushes == 1


def test_periodic_capacity_is_disabled_without_runner() -> None:
    pool = _pool(_Frontier(), periodic_runner=None, periodic_workers=3)

    evidence = pool.crawl(max_iterations=0)

    assert pool.periodic_workers == 0
    assert "periodic_dispatched" not in evidence
    assert "periodic_status_counts" not in evidence
    assert "periodic_scheduler" not in evidence
