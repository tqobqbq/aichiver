from __future__ import annotations

from collections import deque
from threading import Event
import time
from types import SimpleNamespace

import pytest

from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable
from aichiver.crawl.coordinator import ResidentCoordinator
from aichiver.crawl.frontier.pool import CrawlPool
from aichiver.crawl.frontier.state import FrontierSelection, Lane
from tests.helpers.crawl import IdleLane


class _Session:
    def __enter__(self) -> _Session:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None


class _Frontier:
    def __init__(self, count: int = 2) -> None:
        self.selections = deque(FrontierSelection(index, 1, Lane.NEW) for index in range(1, count + 1))
        self.started = {index: Event() for index in range(1, count + 1)}
        self.release = {index: Event() for index in range(1, count + 1)}
        self.executed: list[int] = []
        self.flushes = 0

    def reserve_next(self, _db):
        return self.selections.popleft() if self.selections else None

    def execute(self, _db, selection):
        self.executed.append(selection.url_id)
        self.started[selection.url_id].set()
        assert self.release[selection.url_id].wait(5)
        return {"status": "completed"}

    def flush(self, _db):
        self.flushes += 1
        return 0

    def status(self):
        return {"executed": list(self.executed)}


class _Workflow:
    def __init__(self, *, blocking: bool = False) -> None:
        self.notice = Event()
        self.started = Event()
        self.release = Event()
        self.stopped = Event()
        if not blocking:
            self.release.set()

    def reconcile(self) -> None:
        self.started.set()
        assert self.release.wait(5)

    def wake(self):
        self.notice.set()

    def wait_for_work(self, timeout=None):
        self.notice.wait(timeout)
        self.notice.clear()

    def request_stop(self) -> None:
        self.stopped.set()
        self.release.set()


def _pool(frontier: _Frontier) -> CrawlPool:
    return CrawlPool(
        frontier, session_factory=_Session, workers=1, idle_sleep_seconds=0.001,
        periodic_runner=IdleLane(), capture_requests=IdleLane(),
    )


def _coordinator(pool, workflow, **kwargs) -> ResidentCoordinator:
    return ResidentCoordinator(pool, workflow, **{"runtime_failure_flush": lambda: None, "runtime_failure_delay": lambda: None, **kwargs})


def test_operator_pauses_dispatch_while_workers_and_long_authoring_finish() -> None:
    frontier = _Frontier()
    workflow = _Workflow(blocking=True)
    pool = _pool(frontier)
    coordinator = _coordinator(pool, workflow)
    coordinator.start()
    try:
        assert frontier.started[1].wait(2)
        assert workflow.started.wait(2)
        assert coordinator.control_lock.acquire(timeout=0.5)
        try:
            frontier.release[1].set()
            pool.wait_idle(deadline_monotonic=time.monotonic() + 2)
            assert frontier.executed == [1]
            assert not frontier.started[2].is_set()
        finally:
            coordinator.control_lock.release()

        assert frontier.started[2].wait(2)
        coordinator.request_stop()
        assert not coordinator.accepting
        assert not frontier.release[2].is_set()
        assert not workflow.release.is_set()
    finally:
        coordinator.request_stop()
        for release in frontier.release.values():
            release.set()
        workflow.release.set()
        coordinator.stop()

    assert frontier.executed == [1, 2]
    assert frontier.flushes == 1
    status = coordinator.status_snapshot()
    assert status["running"] is False
    assert status["workflow_running"] is False
    assert status["error"] is None
    assert status["workflow_error"] is None


@pytest.mark.parametrize("nested", [False, True])
def test_grouped_leadership_loss_stops_resident_dispatch(nested: bool) -> None:
    workflow = _Workflow(blocking=True)

    class UnavailableFrontier(_Frontier):
        def reserve_next(self, _db):
            assert workflow.started.wait(2)
            failure = CoordinatorLeadershipUnavailable("leadership lost")
            if nested:
                raise ExceptionGroup("selection failed", [ValueError("scan"), failure])
            raise failure

        def flush(self, _db):
            self.flushes += 1
            raise CoordinatorLeadershipUnavailable("leadership lost")

    frontier = UnavailableFrontier(count=0)
    coordinator = _coordinator(_pool(frontier), workflow)
    coordinator.start()
    try:
        assert workflow.stopped.wait(2)
        assert not coordinator.accepting
        assert coordinator.error == "leadership lost"
    finally:
        coordinator.stop()
    assert frontier.flushes == 1


@pytest.mark.parametrize("failure", [
    CoordinatorLeadershipUnavailable("leadership lost"),
    ExceptionGroup("worker failed", [CoordinatorLeadershipUnavailable("leadership lost")]),
    KeyboardInterrupt(),
    BaseExceptionGroup("worker failed", [SystemExit(1)]),
])
def test_fatal_workflow_failure_stops_all_dispatched_work(failure: BaseException) -> None:
    class Workflow(_Workflow):
        def reconcile(self) -> None:
            raise failure

    workflow = Workflow()
    coordinator = _coordinator(
        _pool(_Frontier(count=0)), workflow, background_crawl_enabled=False,
    )
    coordinator.start()
    try:
        assert workflow.stopped.wait(2)
        assert not coordinator.accepting
        assert coordinator.workflow_error is not None
    finally:
        coordinator.stop()


def test_ordinary_workflow_failure_does_not_stop_other_work() -> None:
    recovered = Event()

    class Workflow(_Workflow):
        attempts = 0

        def reconcile(self) -> None:
            self.attempts += 1
            if self.attempts == 1:
                raise ValueError("one job failed")
            recovered.set()

    workflow = Workflow()
    coordinator = _coordinator(
        _pool(_Frontier(count=0)), workflow,
        background_crawl_enabled=False,
    )
    coordinator.start()
    try:
        assert recovered.wait(2)
        assert coordinator.accepting
        assert not workflow.stopped.is_set()
    finally:
        coordinator.stop()
    assert coordinator.workflow_error is None


def test_workflow_waits_for_a_notice_without_idle_polling() -> None:
    repeated = Event()
    times: list[float] = []

    class Workflow(_Workflow):
        def reconcile(self) -> None:
            times.append(time.monotonic())
            if len(times) == 2:
                repeated.set()

    coordinator = _coordinator(
        _pool(_Frontier(count=0)), Workflow(),
    )
    coordinator.start()
    try:
        assert not repeated.wait(0.05)
        assert len(times) == 1
        coordinator.workflow.wake()
        assert repeated.wait(0.75)
    finally:
        coordinator.stop()


def test_manual_mode_keeps_workflow_active_without_frontier_or_periodic_dispatch() -> None:
    reconciled_twice = Event()
    reconciliations = []
    periodic_calls = []
    capture_calls = []
    capture_retried = Event()

    def retry_capture(_db):
        capture_calls.append(True)
        if len(capture_calls) == 1:
            return {"status": "pending"}
        capture_retried.set()
        return None

    class Workflow(_Workflow):
        def reconcile(self) -> None:
            reconciliations.append(True)
            if len(reconciliations) >= 2:
                reconciled_twice.set()

    frontier = _Frontier(count=1)
    frontier.release[1].set()
    pool = CrawlPool(
        frontier, session_factory=_Session, workers=1,
        periodic_runner=SimpleNamespace(
            scheduler=object(),
            run_next_due=lambda *_args, **_kwargs: periodic_calls.append(True),
        ),
        capture_requests=SimpleNamespace(run_next_due=retry_capture),
        periodic_poll_seconds=0.01,
    )
    coordinator = _coordinator(
        pool, Workflow(), background_crawl_enabled=False,
        runtime_failure_delay=lambda: 0.01,
    )
    coordinator.start()
    workflow_thread = coordinator._workflow_thread
    try:
        assert reconciled_twice.wait(2)
        assert capture_retried.wait(2)
        assert len(capture_calls) >= 2
        assert frontier.executed == []
        assert periodic_calls == []
        status = coordinator.status_snapshot()
        assert status["accepting"] is True
        assert status["background_crawl_enabled"] is False
        assert status["running"] is True
        assert status["workflow_running"] is True
        assert status["error"] is None
        assert status["workflow_error"] is None
        with pytest.raises(RuntimeError, match="already started or stopped"):
            coordinator.start()
    finally:
        coordinator.stop()

    assert workflow_thread is not None and not workflow_thread.is_alive()
    assert coordinator.status_snapshot()["workflow_running"] is False
    assert not coordinator.accepting
    with pytest.raises(RuntimeError, match="already started or stopped"):
        coordinator.start()


def test_runtime_failure_batches_flush_before_workflow_dispatch_without_crawling() -> None:
    calls = []
    reconciled = Event()

    class Workflow(_Workflow):
        def reconcile(self):
            calls.append("dispatch")
            reconciled.set()

    coordinator = _coordinator(
        _pool(_Frontier(count=0)), Workflow(), background_crawl_enabled=False,
        runtime_failure_flush=lambda: calls.append("flush"),
    )
    coordinator.start()
    try:
        assert reconciled.wait(1)
    finally:
        coordinator.stop()
    assert calls[:2] == ["flush", "dispatch"]
