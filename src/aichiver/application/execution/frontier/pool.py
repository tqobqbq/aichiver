"""Resident frontier and periodic coordinator over one executor."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import TypeVar

from sqlalchemy.orm import Session

from aichiver.application.execution.periodic.runner import (
    PeriodicTaskOutcome,
    PeriodicTaskRunner,
)
from aichiver.application.execution.frontier.runner import FrontierRunner
from aichiver.site_ai.extensions.frontier import FrontierSelection

_T = TypeVar("_T")
SessionFactory = Callable[[], Session]


class CrawlPool:
    """Coordinate frontier and periodic work with disposable DB sessions.

    Selection and recovery stay on the coordinator thread.  Each selected URL
    is executed in a shared executor with a fresh session, while periodic work
    uses the same executor with its own concurrency limit.  The pool owns no
    frontier routing, admission, requeue, or rollover policy.
    """

    def __init__(
        self,
        runner: FrontierRunner,
        *,
        session_factory: SessionFactory,
        workers: int = 4,
        idle_sleep_seconds: float = 0.05,
        periodic_runner: PeriodicTaskRunner | None = None,
        periodic_workers: int = 1,
        periodic_poll_seconds: float = 1.0,
    ) -> None:
        _positive_int(workers, label="workers")
        _non_negative_int(periodic_workers, label="periodic_workers")
        _non_negative_number(
            idle_sleep_seconds,
            label="idle_sleep_seconds",
        )
        _non_negative_number(
            periodic_poll_seconds,
            label="periodic_poll_seconds",
        )
        if not callable(session_factory):
            raise TypeError("session_factory must be callable")
        self.runner = runner
        self.workers = workers
        self.periodic_runner = periodic_runner
        self.periodic_workers = periodic_workers if periodic_runner is not None else 0
        self.periodic_scheduler = (
            periodic_runner.scheduler if self.periodic_workers > 0 else None
        )
        self._session_factory = session_factory
        self._idle_sleep_seconds = float(idle_sleep_seconds)
        self._periodic_poll_seconds = float(periodic_poll_seconds)

    def crawl(
        self,
        *,
        max_iterations: int | None = None,
        on_result: Callable[[dict[str, object]], object] | None = None,
        stop_requested: Callable[[], bool] | None = None,
    ) -> dict[str, object]:
        """Run until stopped, exhausted, or the worker-dispatch limit is met.

        ``max_iterations`` counts actual trusted-worker dispatches.  Frontier
        readback and periodic outcomes with ``worker_dispatched=False`` do not
        consume that budget.  With no limit the coordinator remains resident
        while the database is temporarily idle.
        """

        if max_iterations is not None:
            _non_negative_int(max_iterations, label="max_iterations")
        if on_result is not None and not callable(on_result):
            raise TypeError("on_result must be callable or None")
        if stop_requested is not None and not callable(stop_requested):
            raise TypeError("stop_requested must be callable or None")

        started = time.monotonic()
        status_counts: dict[str, int] = {}
        periodic_status_counts: dict[str, int] = {}
        frontier_dispatched = 0
        frontier_completed = 0
        periodic_dispatched = 0
        idle_streak = 0
        stop_reason = "stopped"
        next_periodic_poll_at = float("-inf")

        frontier_futures: dict[Future[dict[str, object]], FrontierSelection] = {}
        periodic_futures: set[Future[PeriodicTaskOutcome | None]] = set()
        failures: list[BaseException] = []

        def total_dispatched() -> int:
            return frontier_dispatched + periodic_dispatched

        def budget_available() -> int | None:
            if max_iterations is None:
                return None
            return max(
                0,
                max_iterations - total_dispatched() - len(periodic_futures),
            )

        def record_frontier(payload: dict[str, object]) -> None:
            payload = _frontier_payload(payload)
            status = str(payload["status"])
            status_counts[status] = status_counts.get(status, 0) + 1
            if on_result is not None:
                on_result(payload)

        def settle_frontier(future: Future[dict[str, object]]) -> None:
            nonlocal frontier_completed
            frontier_completed += 1
            record_frontier(future.result())

        def settle_periodic(
            future: Future[PeriodicTaskOutcome | None],
        ) -> None:
            nonlocal periodic_dispatched
            outcome = future.result()
            if outcome is None:
                return
            if type(outcome) is not PeriodicTaskOutcome:
                raise TypeError("periodic worker returned an invalid outcome")
            if outcome.worker_dispatched:
                periodic_dispatched += 1
            periodic_status_counts[outcome.status] = (
                periodic_status_counts.get(outcome.status, 0) + 1
            )

        def periodic_poll_delay(now: float | None = None) -> float:
            current = time.monotonic() if now is None else now
            return max(0.0, next_periodic_poll_at - current)

        def submit_periodic(executor: ThreadPoolExecutor) -> int:
            nonlocal next_periodic_poll_at
            if self.periodic_runner is None or self.periodic_scheduler is None:
                return 0
            available = self.periodic_workers - len(periodic_futures)
            budget = budget_available()
            if budget is not None:
                available = min(available, budget)
            if available <= 0:
                return 0
            now = time.monotonic()
            if periodic_poll_delay(now) > 0:
                return 0
            next_periodic_poll_at = now + max(
                self._periodic_poll_seconds,
                self._idle_delay,
            )
            for _ in range(available):
                periodic_futures.add(executor.submit(self._execute_periodic))
            return available

        def submit_frontier(executor: ThreadPoolExecutor) -> int:
            nonlocal frontier_dispatched
            available = self.workers - len(frontier_futures)
            budget = budget_available()
            if budget is not None:
                available = min(available, budget)
            launched = 0
            for _ in range(max(0, available)):
                selection = self._reserve_frontier()
                if selection is None:
                    break
                # _reserve_frontier closes the selection session before this
                # submission.  The immutable selection is the worker envelope.
                future = executor.submit(self._execute_frontier, selection)
                frontier_futures[future] = selection
                frontier_dispatched += 1
                launched += 1
            return launched

        def periodic_wakeup_delay() -> float | None:
            if self.periodic_runner is None or self.periodic_scheduler is None:
                return None
            if len(periodic_futures) >= self.periodic_workers:
                return None
            budget = budget_available()
            if budget is not None and budget <= 0:
                return None
            cadence = periodic_poll_delay()
            if cadence > 0:
                return cadence
            if self.periodic_runner.has_pending_recovery:
                return 0.0
            if self.periodic_scheduler.has_enabled_plans:
                due = self.periodic_scheduler.seconds_until_wakeup()
                if due is not None:
                    due = max(0.0, due)
                    if self._periodic_poll_seconds > 0:
                        return min(due, self._periodic_poll_seconds)
                    return due
            if self._periodic_poll_seconds > 0:
                return self._periodic_poll_seconds
            return self._idle_delay

        def coordinator_delay() -> float:
            delays = [self._idle_delay]
            periodic_delay = periodic_wakeup_delay()
            if periodic_delay is not None and periodic_delay > 0:
                delays.append(periodic_delay)
            return min(delays)

        executor: ThreadPoolExecutor | None = None
        try:
            executor = ThreadPoolExecutor(
                max_workers=self.workers + self.periodic_workers
            )
            try:
                while True:
                    if stop_requested is not None and stop_requested():
                        stop_reason = "stopped"
                        break
                    if (
                        max_iterations is not None
                        and total_dispatched() >= max_iterations
                    ):
                        stop_reason = "max_iterations"
                        break

                    recovery = self._recover_frontier()
                    recovered = recovery is not None
                    recovery_blocked = False
                    if recovery is not None:
                        recovery = _frontier_payload(recovery)
                        recovery_blocked = recovery["status"] == "recovery_blocked"
                        record_frontier(recovery)

                    periodic_launched = submit_periodic(executor)

                    frontier_launched = 0
                    if not recovered or recovery_blocked:
                        frontier_launched = submit_frontier(executor)

                    if not frontier_futures and not periodic_futures:
                        if recovered and not recovery_blocked:
                            idle_streak = 0
                            continue
                        if frontier_launched == 0 and periodic_launched == 0:
                            idle_streak += 1
                            if (
                                max_iterations is not None
                                and idle_streak >= 3
                                and not self._periodic_work_remains()
                                and not recovery_blocked
                            ):
                                stop_reason = "queue_exhausted"
                                break
                        else:
                            idle_streak = 0
                        time.sleep(coordinator_delay())
                        continue

                    idle_streak = 0
                    timeout = coordinator_delay()
                    done, _ = wait(
                        {*frontier_futures, *periodic_futures},
                        timeout=timeout,
                        return_when=FIRST_COMPLETED,
                    )
                    for future in done:
                        if future in frontier_futures:
                            frontier_futures.pop(future)
                            settle_frontier(future)
                        else:
                            periodic_futures.remove(future)
                            settle_periodic(future)
            except BaseException as failure:
                failures.append(failure)
            finally:
                for future in list(frontier_futures):
                    frontier_futures.pop(future)
                    try:
                        settle_frontier(future)
                    except BaseException as failure:
                        failures.append(failure)
                for future in list(periodic_futures):
                    periodic_futures.remove(future)
                    try:
                        settle_periodic(future)
                    except BaseException as failure:
                        failures.append(failure)
        except BaseException as failure:
            failures.append(failure)
        finally:
            if executor is not None:
                try:
                    executor.shutdown(wait=True)
                except BaseException as failure:
                    failures.append(failure)
            try:
                self._flush_frontier()
            except BaseException as failure:
                failures.append(failure)

        _raise_failures(failures)
        evidence: dict[str, object] = {
            "profile": "crawl-pool-run-v1",
            "stop_reason": stop_reason,
            "workers": self.workers,
            "iterations": total_dispatched(),
            "dispatched": frontier_dispatched,
            "completed": frontier_completed,
            "elapsed_seconds": round(time.monotonic() - started, 1),
            "status_counts": dict(sorted(status_counts.items())),
        }
        if self.periodic_workers > 0:
            evidence["periodic_dispatched"] = periodic_dispatched
            evidence["periodic_status_counts"] = dict(
                sorted(periodic_status_counts.items())
            )
            evidence["periodic_scheduler"] = self.periodic_scheduler.status()
        return evidence

    @property
    def _idle_delay(self) -> float:
        # A configured zero keeps tests and one-shot commands responsive while
        # retaining a small backoff for an empty or recovery-blocked database.
        return max(self._idle_sleep_seconds, 0.001)

    def _periodic_work_remains(self) -> bool:
        if self.periodic_runner is None or self.periodic_scheduler is None:
            return False
        return bool(
            self.periodic_runner.has_pending_recovery
            or self.periodic_scheduler.has_enabled_plans
        )

    def _recover_frontier(self) -> dict[str, object] | None:
        return self._in_session(
            self.runner.recover_pending,
            label="frontier recovery",
        )

    def _reserve_frontier(self) -> FrontierSelection | None:
        return self._in_session(
            self.runner.reserve_next,
            label="frontier selection",
        )

    def _execute_frontier(
        self,
        selection: FrontierSelection,
    ) -> dict[str, object]:
        return self._in_session(
            lambda db: self.runner.execute(db, selection),
            label="frontier execution",
        )

    def _execute_periodic(self) -> PeriodicTaskOutcome | None:
        runner = self.periodic_runner
        if runner is None:
            return None
        return self._in_session(
            runner.run_next_due,
            label="periodic execution",
        )

    def _flush_frontier(self) -> int:
        return self._in_session(
            self.runner.flush,
            label="frontier flush",
        )

    def _in_session(
        self,
        operation: Callable[[Session], _T],
        *,
        label: str,
    ) -> _T:
        db = self._session_factory()
        close = getattr(db, "close", None)
        if not callable(close):
            raise TypeError("session_factory must return a closeable session")
        try:
            result = operation(db)
        except BaseException as failure:
            try:
                close()
            except BaseException as close_failure:
                raise BaseExceptionGroup(
                    f"{label} and session cleanup both failed",
                    [failure, close_failure],
                ) from None
            raise
        close()
        return result


def _frontier_payload(value: object) -> dict[str, object]:
    if type(value) is not dict:
        raise TypeError("frontier runner returned an invalid result payload")
    status = value.get("status")
    if not isinstance(status, str) or not status:
        raise TypeError("frontier result status must be a non-empty string")
    return value


def _positive_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    if value < 1:
        raise ValueError(f"{label} must be >= 1")
    return value


def _non_negative_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    if value < 0:
        raise ValueError(f"{label} must be >= 0")
    return value


def _non_negative_number(value: object, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be a number")
    converted = float(value)
    if not math.isfinite(converted) or converted < 0:
        raise ValueError(f"{label} must be finite and >= 0")
    return converted


def _raise_failures(failures: list[BaseException]) -> None:
    if not failures:
        return
    if len(failures) == 1:
        raise failures[0]
    raise BaseExceptionGroup("crawl pool failed during execution or shutdown", failures)


__all__ = ["CrawlPool"]
