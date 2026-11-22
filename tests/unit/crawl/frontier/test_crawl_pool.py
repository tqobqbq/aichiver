from __future__ import annotations

from collections import deque
from threading import Event, Lock, RLock, Thread
import time

import pytest

from aichiver.crawl.frontier.pool import CrawlPool
from aichiver.crawl.frontier.state import FrontierSelection, Lane
from aichiver.crawl.periodic.runner import PeriodicTaskOutcome
from tests.helpers.crawl import IdleLane


class _Session:
    def __init__(self, identifier: int) -> None:
        self.identifier = identifier
        self.closed = False

    def __enter__(self) -> _Session:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.closed = True


class _Sessions:
    def __init__(self) -> None:
        self.created: list[_Session] = []
        self._lock = Lock()

    def __call__(self) -> _Session:
        with self._lock:
            session = _Session(len(self.created))
            self.created.append(session)
            return session


class _Frontier:
    def __init__(self, url_ids=(), *, execute=None) -> None:
        self.selections = deque(FrontierSelection(url_id, 100, Lane.NEW) for url_id in url_ids)
        self.execute_with = execute
        self.executed: list[tuple[int, _Session]] = []
        self.flush_sessions: list[_Session] = []
        self._lock = Lock()

    def reserve_next(self, db: _Session) -> FrontierSelection | None:
        with self._lock:
            return self.selections.popleft() if self.selections else None

    def execute(self, db: _Session, selection: FrontierSelection) -> dict[str, object]:
        with self._lock:
            self.executed.append((selection.url_id, db))
        if self.execute_with is not None:
            return self.execute_with(selection)
        return {"url_id": selection.url_id, "status": "completed"}

    def flush(self, db: _Session) -> None:
        self.flush_sessions.append(db)


class _Periodic:
    def __init__(self, outcomes=(), *, run=None) -> None:
        self.outcomes = deque(outcomes)
        self.run = run
        self.calls: list[float] = []

    def run_next_due(self, db: _Session):
        self.calls.append(time.monotonic())
        if self.run is not None:
            return self.run()
        return self.outcomes.popleft() if self.outcomes else None


def _outcome(plan_id: int) -> PeriodicTaskOutcome:
    return PeriodicTaskOutcome(plan_id, 0, None, "refresh", "committed")


def _pool(frontier, **kwargs) -> CrawlPool:
    return CrawlPool(frontier, **{
        "periodic_runner": IdleLane(), "capture_requests": IdleLane(), **kwargs,
    })


def _crawl_until(pool: CrawlPool, done, *, timeout: float = 5.0, background: bool = True) -> None:
    deadline = time.monotonic() + timeout
    pool.crawl(stop_requested=lambda: done() or time.monotonic() > deadline,
               control_lock=RLock(), background_crawl_enabled=background)


def test_every_selection_and_execution_uses_its_own_closed_session() -> None:
    sessions, frontier = _Sessions(), _Frontier([1, 2, 3])
    pool = _pool(frontier, session_factory=sessions, workers=2, idle_sleep_seconds=0.001)

    _crawl_until(pool, lambda: len(frontier.executed) == 3)

    assert sorted(url_id for url_id, _db in frontier.executed) == [1, 2, 3]
    assert len({id(db) for _url_id, db in frontier.executed}) == 3
    assert len(frontier.flush_sessions) == 1
    assert all(session.closed for session in sessions.created)


def test_a_periodic_task_that_ran_is_followed_by_an_immediate_poll() -> None:
    periodic = _Periodic([_outcome(1), _outcome(2)])
    pool = _pool(
        _Frontier(), session_factory=_Sessions(), idle_sleep_seconds=0.001,
        periodic_runner=periodic, periodic_poll_seconds=60,
    )

    _crawl_until(pool, lambda: len(periodic.calls) >= 3, timeout=2)

    assert len(periodic.calls) == 3  # two tasks ran, the third poll found nothing due


def test_an_idle_periodic_poll_waits_for_its_cadence() -> None:
    periodic = _Periodic()
    pool = _pool(
        _Frontier(), session_factory=_Sessions(), idle_sleep_seconds=0.001,
        periodic_runner=periodic, periodic_poll_seconds=60,
    )

    _crawl_until(pool, lambda: False, timeout=0.2)

    assert len(periodic.calls) == 1


def test_waiting_route_does_not_create_a_periodic_busy_loop() -> None:
    periodic = _Periodic([PeriodicTaskOutcome(1, 0, None, "refresh", "stale", reason_code="waiting")])
    pool = _pool(_Frontier(), session_factory=_Sessions(), idle_sleep_seconds=0.001,
                 periodic_runner=periodic, periodic_poll_seconds=60)
    _crawl_until(pool, lambda: False, timeout=0.2)
    assert len(periodic.calls) == 1


def test_zero_periodic_capacity_keeps_the_lane_disabled() -> None:
    periodic = _Periodic([_outcome(1)])
    pool = _pool(_Frontier(), session_factory=_Sessions(), periodic_runner=periodic, periodic_workers=0)
    _crawl_until(pool, lambda: False, timeout=0.05)
    assert periodic.calls == []


@pytest.mark.parametrize("status", ["pending", "running"])
def test_pending_capture_waits_for_its_cadence_in_manual_mode(status: str) -> None:
    captures = _Periodic([{"status": status}])
    periodic, frontier = _Periodic([_outcome(1)]), _Frontier([1])
    pool = _pool(frontier, session_factory=_Sessions(), idle_sleep_seconds=0.001,
                 periodic_runner=periodic, capture_requests=captures, periodic_poll_seconds=60)
    _crawl_until(pool, lambda: False, timeout=0.1, background=False)
    assert len(captures.calls) == 1
    assert periodic.calls == []
    assert frontier.executed == []


def test_completed_capture_immediately_polls_next_request_in_manual_mode() -> None:
    captures = _Periodic([{"status": "completed"}, {"status": "failed"}])
    pool = _pool(_Frontier([1]), session_factory=_Sessions(), idle_sleep_seconds=0.001,
                 capture_requests=captures, periodic_poll_seconds=60)
    _crawl_until(pool, lambda: len(captures.calls) >= 3, timeout=2, background=False)
    assert len(captures.calls) == 3
    assert pool.runner.executed == []


def test_worker_failure_stops_dispatch_but_drains_and_flushes() -> None:
    def fail(selection: FrontierSelection) -> dict[str, object]:
        raise RuntimeError(f"worker {selection.url_id} failed")

    frontier = _Frontier([1, 2, 3, 4], execute=fail)
    pool = _pool(frontier, session_factory=_Sessions(), workers=1, idle_sleep_seconds=0.001)

    with pytest.raises(RuntimeError, match="worker 1 failed"):
        pool.crawl(stop_requested=lambda: False, control_lock=RLock())

    assert len(frontier.flush_sessions) == 1
    assert frontier.selections  # dispatch stopped early


def test_a_held_control_lock_pauses_dispatch() -> None:
    frontier, captures = _Frontier([1]), _Periodic()
    pool = _pool(frontier, session_factory=_Sessions(), idle_sleep_seconds=0.001, capture_requests=captures)
    control_lock = RLock()
    stop = Event()
    control_lock.acquire()
    thread = Thread(target=pool.crawl, kwargs={"stop_requested": stop.is_set, "control_lock": control_lock})
    thread.start()
    try:
        time.sleep(0.05)
        assert frontier.executed == []
        assert captures.calls == []
    finally:
        control_lock.release()
    deadline = time.monotonic() + 2
    while not frontier.executed and time.monotonic() < deadline:
        time.sleep(0.005)
    stop.set()
    thread.join(2)
    assert [url_id for url_id, _db in frontier.executed] == [1]


@pytest.mark.parametrize("worker_kind", ["frontier", "periodic", "capture"])
def test_idle_wait_has_a_deadline_and_covers_every_worker_type(worker_kind: str) -> None:
    started, release, stop = Event(), Event(), Event()

    def block(*_args):
        started.set()
        assert release.wait(5)
        return {"status": "completed"} if worker_kind != "periodic" else None

    frontier = _Frontier([1] if worker_kind == "frontier" else [], execute=block)
    periodic = _Periodic(run=block) if worker_kind == "periodic" else IdleLane()
    captures = _Periodic(run=block) if worker_kind == "capture" else IdleLane()
    pool = _pool(frontier, session_factory=_Sessions(), idle_sleep_seconds=0.001,
                 periodic_runner=periodic, capture_requests=captures)
    control_lock = RLock()
    thread = Thread(target=pool.crawl, kwargs={"stop_requested": stop.is_set, "control_lock": control_lock})
    thread.start()
    try:
        assert started.wait(2)
        with control_lock:
            with pytest.raises(TimeoutError, match="waiting for resident work"):
                pool.wait_idle(deadline_monotonic=time.monotonic() + 0.02)
            release.set()
            pool.wait_idle(deadline_monotonic=time.monotonic() + 2)
    finally:
        stop.set()
        release.set()
        thread.join(2)
    assert not thread.is_alive()
