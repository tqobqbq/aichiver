"""Resident frontier and periodic coordinator over one executor."""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import nullcontext
from threading import Condition, RLock
from typing import TypeVar

from sqlalchemy.orm import Session

from aichiver.crawl.frontier.runner import FrontierRunner
from aichiver.crawl.periodic.runner import PeriodicTaskRunner
from aichiver.crawl.capture_requests import CaptureRequestRunner

_T = TypeVar("_T")


class CrawlPool:
    """Coordinate frontier and periodic work with disposable DB sessions.

    Selection stays on the coordinator thread. Each selected URL runs in a
    shared executor with a fresh session; periodic polls use the same executor
    with their own concurrency limit. The pool owns no frontier policy.
    """

    def __init__(
        self,
        runner: FrontierRunner,
        *,
        session_factory: Callable[[], Session],
        workers: int = 4,
        idle_sleep_seconds: float = 0.05,
        periodic_runner: PeriodicTaskRunner | None = None,
        periodic_workers: int = 1,
        periodic_poll_seconds: float = 1.0,
        capture_requests: CaptureRequestRunner | None = None,
    ) -> None:
        self.runner = runner
        self.workers = workers
        self.periodic_runner = periodic_runner
        self.periodic_workers = periodic_workers if periodic_runner is not None else 0
        self._session_factory = session_factory
        self._idle_sleep_seconds = idle_sleep_seconds
        self._periodic_poll_seconds = periodic_poll_seconds
        self.capture_requests = capture_requests
        self._idle = Condition()
        self._in_flight = 0

    def wait_idle(self, *, deadline_monotonic: float) -> None:
        """Wait for already dispatched workers while the caller pauses dispatch."""

        with self._idle:
            while self._in_flight:
                remaining = deadline_monotonic - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("operator deadline expired waiting for resident work")
                self._idle.wait(remaining)

    def crawl(self, *, stop_requested: Callable[[], bool], control_lock: RLock | None = None) -> None:
        """Dispatch until stopped; a worker failure ends the call after draining.

        The control lock covers selection and dispatch only; execution and
        settlement never wait while holding it.
        """

        frontier: set[Future] = set()
        periodic: set[Future] = set()
        captures: set[Future] = set()
        next_capture_poll = 0.0
        next_poll = 0.0
        failures: list[BaseException] = []
        executor = ThreadPoolExecutor(max_workers=self.workers + self.periodic_workers + (self.capture_requests is not None))
        try:
            while not stop_requested():
                if control_lock is None or control_lock.acquire(blocking=False):
                    try:
                        if self.capture_requests is not None and not captures and time.monotonic() >= next_capture_poll:
                            next_capture_poll = time.monotonic() + self._periodic_poll_seconds
                            captures.add(self._submit(executor, self.capture_requests.run_next_due))
                        if len(periodic) < self.periodic_workers and time.monotonic() >= next_poll:
                            next_poll = time.monotonic() + self._periodic_poll_seconds
                            periodic.add(self._submit(executor, self.periodic_runner.run_next_due))
                        while len(frontier) < self.workers and not stop_requested():
                            selection = self._in_session(self.runner.reserve_next)
                            if selection is None:
                                break
                            frontier.add(self._submit(executor, self.runner.execute, selection))
                    finally:
                        if control_lock is not None:
                            control_lock.release()
                if not frontier and not periodic and not captures:
                    time.sleep(self._idle_sleep_seconds)
                    continue
                done, _ = wait(frontier | periodic | captures, timeout=self._idle_sleep_seconds, return_when=FIRST_COMPLETED)
                for future in done:
                    if future in captures:
                        captures.remove(future)
                        outcome = future.result()
                        if outcome is not None and outcome["status"] not in {"pending", "running"}:
                            next_capture_poll = 0.0
                    elif future in periodic:
                        periodic.remove(future)
                        outcome = future.result()
                        if outcome is not None and outcome.status != "stale":
                            next_poll = 0.0  # A task ran, so another may be due.
                    else:
                        frontier.remove(future)
                        future.result()
        except BaseException as failure:
            failures.append(failure)
        finally:
            executor.shutdown(wait=True)
            failures.extend(
                failure for future in frontier | periodic | captures if (failure := future.exception()) is not None
            )
            try:
                with control_lock or nullcontext():
                    self._in_session(self.runner.flush)
            except BaseException as failure:
                failures.append(failure)
        if len(failures) == 1:
            raise failures[0]
        if failures:
            raise BaseExceptionGroup("crawl pool failed during execution or shutdown", failures)

    def _submit(self, executor: ThreadPoolExecutor, operation: Callable[..., _T], *args: object) -> Future[_T]:
        with self._idle:
            self._in_flight += 1
        future = executor.submit(self._in_session, operation, *args)
        future.add_done_callback(self._worker_finished)
        return future

    def _worker_finished(self, _future: Future) -> None:
        with self._idle:
            self._in_flight -= 1
            self._idle.notify_all()

    def _in_session(self, operation: Callable[..., _T], *args: object) -> _T:
        with self._session_factory() as db:
            return operation(db, *args)


__all__ = ["CrawlPool"]
