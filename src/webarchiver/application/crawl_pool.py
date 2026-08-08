"""Resident frontier and crawl-plan scheduler over one worker pool.

The coordinator acquires route gates before selecting a URL and keeps that
scope alive through worker settlement. Non-durable outcomes return to the FIFO
tail; a complete denied pass is briefly parked to avoid a retry spin.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import AbstractContextManager
from dataclasses import dataclass, field

from webarchiver.application.crawl_plans import PlanRunner
from webarchiver.application.frontier import FrontierRunner, RoutedSweepPoll
from webarchiver.application.plan_scheduler import ActivePlanScheduler
from webarchiver.application.sweep_frontier import SweepItem
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE
from webarchiver.db.session import SessionLocal
from webarchiver.route_packages.execution_context import bind_execution_scope

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _RoutedTask:
    routed: RoutedSweepPoll
    scope: AbstractContextManager[RoutedSweepPoll]
    _closed: bool = field(default=False, init=False, repr=False)

    @property
    def item(self) -> SweepItem:
        item = self.routed.item
        if item is None:
            raise RuntimeError("routed crawl task has no sweep item")
        return item

    def close(self, failure: BaseException | None = None) -> None:
        if self._closed:
            return
        self._closed = True
        if failure is None:
            self.scope.__exit__(None, None, None)
        else:
            self.scope.__exit__(type(failure), failure, failure.__traceback__)


@dataclass(frozen=True, slots=True)
class _WorkerResult:
    payload: dict[str, object]
    session_close_failure: BaseException | None = None


class CrawlPool:
    """Coordinate select → execute/admit → rotate over a worker pool.

    Sweep items and due active-crawl plan slices share one executor; plans
    get ``plan_workers`` dedicated slots (default 1) so neither side can
    starve the other. Each plan worker enters the global execution gate before
    asking the shared fixed-tail scheduler for an id; an idle pool sleeps
    toward the earliest future ``next_run_at``.
    """

    def __init__(
        self,
        runner: FrontierRunner,
        *,
        workers: int = 4,
        session_factory=SessionLocal,
        idle_sleep_seconds: float = 0.05,
        plan_runner: PlanRunner | None = None,
        plan_workers: int = 1,
        plan_poll_seconds: float = 1.0,
        plan_scheduler: ActivePlanScheduler | None = None,
        sweep_scan_quantum: int | None = None,
    ) -> None:
        if workers < 1:
            raise ValueError("workers must be >= 1")
        if plan_workers < 0:
            raise ValueError("plan_workers must be >= 0")
        if plan_poll_seconds < 0:
            raise ValueError("plan_poll_seconds must be >= 0")
        if idle_sleep_seconds < 0:
            raise ValueError("idle_sleep_seconds must be >= 0")
        if sweep_scan_quantum is not None and (
            isinstance(sweep_scan_quantum, bool) or sweep_scan_quantum < 1
        ):
            raise ValueError("sweep_scan_quantum must be >= 1")
        self.runner = runner
        self.workers = workers
        self.plan_runner = plan_runner
        self.plan_workers = plan_workers if plan_runner is not None else 0
        self._plan_poll_seconds = float(plan_poll_seconds)
        if self.plan_workers > 0:
            self.plan_scheduler = plan_scheduler or ActivePlanScheduler()
        else:
            self.plan_scheduler = None
        self._session_factory = session_factory
        self._idle_sleep_seconds = idle_sleep_seconds
        self._sweep_scan_quantum = int(sweep_scan_quantum or max(1, workers * 2))

    def crawl(
        self,
        *,
        max_iterations: int | None = None,
        on_result=None,
        stop_requested: Callable[[], bool] | None = None,
    ) -> dict[str, object]:
        """Run as a resident scheduler until explicitly stopped.

        The production/default mode has no wall-clock deadline and does not
        exit merely because the frontier and plan table are temporarily idle.
        ``max_iterations`` is an explicit diagnostic/test boundary counting
        both dispatched sweep items and active-plan slices. ``stop_requested``
        is a cooperative service-shutdown hook, not a time limit.

        Returns compact run evidence: iteration and status counts plus the
        stop reason. ``on_result(payload)`` observes each completed item.
        """

        started = time.monotonic()
        status_counts: dict[str, int] = {}
        plan_status_counts: dict[str, int] = {}
        dispatched = 0
        completed = 0
        plans_dispatched = 0
        idle_streak = 0
        stop_reason = "stopped"
        next_plan_poll_at = float("-inf")
        admission_cycle_attempted: set[int] = set()
        admission_cycle_results = 0
        admission_cycle_denied = 0
        admission_cycle_earliest_retry_at: float | None = None
        admission_cycle_parked = False
        # Absolute monotonic deadline. It represents either the sweep's own
        # minimum-round barrier or an all-denied admission-cycle retry.
        sweep_wakeup_at: float | None = None

        def total_dispatched() -> int:
            return dispatched + plans_dispatched

        def remaining_iterations() -> int | None:
            if max_iterations is None:
                return None
            return max(0, int(max_iterations) - total_dispatched())

        def reset_admission_cycle() -> None:
            nonlocal admission_cycle_results
            nonlocal admission_cycle_denied
            nonlocal admission_cycle_earliest_retry_at
            admission_cycle_attempted.clear()
            admission_cycle_results = 0
            admission_cycle_denied = 0
            admission_cycle_earliest_retry_at = None

        def note_admission_result(payload: dict[str, object] | None) -> None:
            nonlocal admission_cycle_results
            nonlocal admission_cycle_denied
            nonlocal admission_cycle_earliest_retry_at
            admission_cycle_results += 1
            if payload is None or str(payload.get("status") or "") not in {
                "rate_limited",
                "capture_deferred",
                "routing_indeterminate",
                "platform_persistence_failed",
                "worker_error",
            }:
                return
            admission_cycle_denied += 1
            raw_retry_after = payload.get("retry_after_seconds")
            if raw_retry_after is None:
                return
            try:
                retry_after = max(0.0, float(raw_retry_after))
            except (TypeError, ValueError):
                return
            retry_at = time.monotonic() + retry_after
            admission_cycle_earliest_retry_at = (
                retry_at
                if admission_cycle_earliest_retry_at is None
                else min(admission_cycle_earliest_retry_at, retry_at)
            )

        def return_unattempted(
            task: _RoutedTask,
            failure: BaseException,
        ) -> None:
            recovery_failures: list[BaseException] = []
            try:
                self._requeue_unattempted(task.item)
            except BaseException as requeue_failure:
                recovery_failures.append(requeue_failure)
            try:
                task.close(failure)
            except BaseException as close_failure:
                recovery_failures.append(close_failure)
            if recovery_failures:
                raise BaseExceptionGroup(
                    "crawl task failed and could not be safely recovered",
                    [failure, *recovery_failures],
                ) from None

        def settle(future: Future, task: _RoutedTask) -> None:
            nonlocal completed
            item = task.item
            completed += 1
            try:
                worker_result = future.result()
            except BaseException as failure:
                return_unattempted(task, failure)
                if not isinstance(failure, Exception):
                    raise
                note_admission_result({"status": "worker_error"})
                status_counts["worker_error"] = status_counts.get("worker_error", 0) + 1
                logger.exception("crawl worker failed for %s", item.url)
                return
            if not isinstance(worker_result, _WorkerResult):
                failure = RuntimeError("crawl worker returned an invalid result envelope")
                return_unattempted(task, failure)
                raise failure
            close_failure = worker_result.session_close_failure
            try:
                task.close()
            except BaseException as scope_failure:
                if close_failure is not None:
                    raise BaseExceptionGroup(
                        "crawl result settled but worker and route cleanup both failed",
                        [close_failure, scope_failure],
                    ) from None
                raise
            payload = worker_result.payload
            note_admission_result(payload)
            outcome = str(payload.get("status") or "ran")
            status_counts[outcome] = status_counts.get(outcome, 0) + 1
            if close_failure is not None:
                raise close_failure
            if on_result is not None:
                on_result(payload)

        def settle_plan(future: Future) -> None:
            nonlocal plans_dispatched
            try:
                outcome = future.result()
            except Exception:
                plan_status_counts["worker_error"] = plan_status_counts.get("worker_error", 0) + 1
                logger.exception("active-plan worker failed")
                return
            # Maintenance, an indeterminate route read, or an idle due scan
            # selects no item and therefore consumes no scheduler iteration.
            if outcome is None:
                return
            plans_dispatched += 1
            plan_status_counts[outcome.status] = plan_status_counts.get(outcome.status, 0) + 1

        def plan_poll_delay(now_mono: float | None = None) -> float:
            """Seconds until another plan poll batch may start.

            ``next_run_at`` and the retry queue describe *why* a new database
            poll is useful; neither may bypass the process-local poll cadence.
            Using a monotonic start-to-start deadline also prevents completed
            cancellation rounds whose durable schedule remains due from
            turning into a tight database loop.
            """

            if self._plan_poll_seconds == 0:
                return 0.0
            current = time.monotonic() if now_mono is None else now_mono
            return max(0.0, next_plan_poll_at - current)

        def submit_plans(executor: ThreadPoolExecutor, plan_futures: dict[Future, None]) -> None:
            nonlocal next_plan_poll_at
            scheduler = self.plan_scheduler
            if scheduler is None:
                return
            if len(plan_futures) >= self.plan_workers:
                return
            available = self.plan_workers - len(plan_futures)
            remaining = remaining_iterations()
            if remaining is not None:
                available = min(available, max(0, remaining - len(plan_futures)))
            if available <= 0:
                return
            now_mono = time.monotonic()
            if plan_poll_delay(now_mono) > 0:
                return
            next_plan_poll_at = now_mono + self._plan_poll_seconds
            for _ in range(available):
                plan_futures[executor.submit(self._execute_plan)] = None

        def submit(
            executor: ThreadPoolExecutor,
            futures: dict[Future, _RoutedTask],
            task: _RoutedTask,
        ) -> None:
            try:
                future = executor.submit(self._execute, task.routed)
            except BaseException as failure:
                return_unattempted(task, failure)
                raise
            futures[future] = task

        def coordinator_wake_delays(plan_futures: dict[Future, None]) -> list[float]:
            """Relative delays for every source that can make new work runnable."""

            delays: list[float] = []
            scheduler = self.plan_scheduler
            if scheduler is not None and len(plan_futures) < self.plan_workers:
                cadence_delay = plan_poll_delay()
                if cadence_delay > 0:
                    # A due row, a retry, and a future schedule all wait for
                    # the same poll deadline. Returning that positive delay is
                    # essential: returning zero here would merely move the
                    # former DB spin into the coordinator loop.
                    delays.append(cadence_delay)
                elif scheduler.retry_count:
                    delays.append(0.0)
                elif scheduler.has_active_plans:
                    until_wakeup = scheduler.seconds_until_wakeup()
                    if until_wakeup is not None:
                        plan_delay = until_wakeup
                        if self._plan_poll_seconds > 0:
                            plan_delay = min(plan_delay, self._plan_poll_seconds)
                        delays.append(max(0.0, plan_delay))
                else:
                    # No active row yet. Poll cheaply for later registrations;
                    # zero means use the ordinary coordinator cadence.
                    plan_delay = (
                        self._plan_poll_seconds
                        if self._plan_poll_seconds > 0
                        else self._idle_sleep_seconds
                    )
                    delays.append(max(0.0, plan_delay))
            if sweep_wakeup_at is not None:
                delays.append(max(0.0, sweep_wakeup_at - time.monotonic()))
            return delays

        try:
            with ThreadPoolExecutor(max_workers=self.workers + self.plan_workers) as executor:
                futures: dict[Future, _RoutedTask] = {}
                plan_futures: dict[Future, None] = {}
                try:
                    while True:
                        if stop_requested is not None and stop_requested():
                            stop_reason = "stopped"
                            break
                        remaining = remaining_iterations()
                        if remaining is not None and remaining <= 0:
                            stop_reason = "max_iterations"
                            break

                        submit_plans(executor, plan_futures)

                        launched = 0
                        selection_blocked = False
                        now_mono = time.monotonic()
                        if sweep_wakeup_at is not None:
                            if FAST_LANE.size() > 0:
                                # Fast feedback is a true front insertion.  It
                                # may extend a parked all-denied cycle and must
                                # not be hidden behind a long limiter deadline.
                                sweep_wakeup_at = None
                                admission_cycle_parked = False
                            elif now_mono >= sweep_wakeup_at:
                                sweep_wakeup_at = None
                                if admission_cycle_parked:
                                    reset_admission_cycle()
                                    admission_cycle_parked = False
                        scan_budget = self._sweep_scan_quantum
                        while (
                            len(futures) < self.workers
                            and scan_budget > 0
                            and sweep_wakeup_at is None
                            and (
                                remaining_iterations() is None
                                or launched + len(plan_futures)
                                < int(remaining_iterations() or 0)
                            )
                        ):
                            routed_scope = self.runner.route_next_session(
                                self._session_factory,
                                exclude_url_ids=admission_cycle_attempted,
                            )
                            routed = routed_scope.__enter__()
                            poll = routed.poll
                            if poll is None:
                                routed_scope.__exit__(None, None, None)
                                selection_blocked = True
                                sweep_wakeup_at = time.monotonic() + max(
                                    self._idle_sleep_seconds,
                                    0.001,
                                )
                                break
                            if poll.kind == "barrier":
                                routed_scope.__exit__(None, None, None)
                                if not futures:
                                    raise RuntimeError(
                                        "sweep barrier has no tracked in-flight selection"
                                    )
                                break
                            if poll.kind == "queue_cycle":
                                routed_scope.__exit__(None, None, None)
                                # A cycle is complete only after every selected
                                # worker result has been classified.  Async
                                # workers may have already returned denied items
                                # to the tail while siblings are still running.
                                if futures:
                                    break
                                if not admission_cycle_attempted:
                                    raise RuntimeError(
                                        "sweep reported a queue cycle without attempted URLs"
                                    )
                                if admission_cycle_results != len(admission_cycle_attempted):
                                    raise RuntimeError(
                                        "admission cycle lost a worker result"
                                    )
                                if admission_cycle_denied == admission_cycle_results:
                                    now_mono = time.monotonic()
                                    retry_at = admission_cycle_earliest_retry_at
                                    if retry_at is None:
                                        retry_at = now_mono + max(
                                            self._idle_sleep_seconds,
                                            0.001,
                                        )
                                    if retry_at > now_mono:
                                        sweep_wakeup_at = retry_at
                                        admission_cycle_parked = True
                                        break
                                # At least one URL left the queue, or all retry
                                # deadlines have elapsed. Start a fresh pass over
                                # the FIFO currently left in memory.
                                reset_admission_cycle()
                                admission_cycle_parked = False
                                continue
                            if poll.kind == "round_wait":
                                routed_scope.__exit__(None, None, None)
                                now_mono = time.monotonic()
                                wake_at = now_mono + max(0.0, float(poll.wait_seconds or 0.0))
                                sweep_wakeup_at = wake_at if wake_at > now_mono else None
                                break
                            if poll.kind == "rollover":
                                routed_scope.__exit__(None, None, None)
                                reset_admission_cycle()
                                admission_cycle_parked = False
                                break
                            if poll.kind != "item" or poll.item is None:
                                routed_scope.__exit__(None, None, None)
                                raise RuntimeError(f"unsupported sweep poll event: {poll.kind!r}")
                            item = poll.item
                            scan_budget -= 1
                            admission_cycle_attempted.add(item.url_id)
                            submit(
                                executor,
                                futures,
                                _RoutedTask(routed=routed, scope=routed_scope),
                            )
                            launched += 1

                        dispatched += launched
                        if not futures and not plan_futures:
                            # A quantum is a fairness yield to active-plan
                            # scheduling, not an idle condition. Continue the
                            # next coordinator tick immediately so denied early
                            # apexes cannot delay later runnable URLs.
                            if scan_budget == 0 and sweep_wakeup_at is None:
                                idle_streak = 0
                                continue
                            if launched == 0 and sweep_wakeup_at is None:
                                if not selection_blocked:
                                    idle_streak += 1
                                scheduler = self.plan_scheduler
                                bounded_run = max_iterations is not None
                                if idle_streak >= 3 and bounded_run and not (
                                    scheduler is not None and scheduler.has_active_plans
                                ):
                                    stop_reason = "queue_exhausted"
                                    break
                            elif sweep_wakeup_at is not None:
                                idle_streak = 0
                            wake_delays = coordinator_wake_delays(plan_futures)
                            positive_delays = [delay for delay in wake_delays if delay > 0]
                            if wake_delays and len(positive_delays) != len(wake_delays):
                                # A due plan (or elapsed sweep deadline) is an
                                # immediate coordinator wake, even if another
                                # source is parked far in the future.
                                sleep_seconds = 0.0
                            else:
                                sleep_seconds = (
                                    min(positive_delays)
                                    if positive_delays
                                    else self._idle_sleep_seconds
                                )
                            if (
                                (stop_requested is not None or sweep_wakeup_at is not None)
                                and self._idle_sleep_seconds > 0
                            ):
                                # Periodic cap observes cooperative shutdown and
                                # new FAST_LANE front insertions while an
                                # all-denied retry deadline is far away.
                                sleep_seconds = min(sleep_seconds, self._idle_sleep_seconds)
                            if sleep_seconds > 0:
                                time.sleep(sleep_seconds)
                            continue
                        idle_streak = 0

                        wake_delays = coordinator_wake_delays(plan_futures)
                        wait_timeout = self._idle_sleep_seconds
                        if wake_delays:
                            wait_timeout = min(wait_timeout, *wake_delays)
                        done, _pending = wait(
                            {**futures, **plan_futures},
                            timeout=max(0.0, wait_timeout),
                            return_when=FIRST_COMPLETED,
                        )
                        for future in done:
                            if future in futures:
                                settle(future, futures.pop(future))
                            else:
                                plan_futures.pop(future)
                                settle_plan(future)
                finally:
                    # Loop exit — budget, exhaustion, or an unexpected raise:
                    # wait out in-flight work and settle every selection, so
                    # nothing stays wedged against the round barrier.
                    cleanup_failures: list[BaseException] = []
                    for future, task in list(futures.items()):
                        try:
                            settle(future, task)
                        except BaseException as failure:
                            cleanup_failures.append(failure)
                    futures.clear()
                    for future in list(plan_futures):
                        try:
                            settle_plan(future)
                        except BaseException as failure:
                            cleanup_failures.append(failure)
                    plan_futures.clear()
                    if cleanup_failures:
                        raise BaseExceptionGroup(
                            "crawl pool shutdown could not settle every task",
                            cleanup_failures,
                        )
        finally:
            # Marker-backed completions survive when maintenance prevents this
            # best-effort cursor flush; restart consumes them without rerunning.
            self._flush_frontier()
        evidence: dict[str, object] = {
            "profile": "crawl-pool-run-v1",
            "stop_reason": stop_reason,
            "workers": self.workers,
            "iterations": total_dispatched(),
            "dispatched": dispatched,
            "completed": completed,
            "elapsed_seconds": round(time.monotonic() - started, 1),
            "status_counts": dict(sorted(status_counts.items())),
        }
        if self.plan_workers > 0:
            evidence["plans_dispatched"] = plans_dispatched
            evidence["plan_status_counts"] = dict(sorted(plan_status_counts.items()))
            evidence["plan_scheduler"] = self.plan_scheduler.status()
        return evidence

    # -- internals ----------------------------------------------------------

    def _execute(self, routed: RoutedSweepPoll) -> _WorkerResult:
        with bind_execution_scope(routed.execution_scope):
            db = self._session_factory()
            try:
                payload = self.runner.run_routed(db, routed)
            except BaseException as failure:
                try:
                    db.close()
                except BaseException as close_failure:
                    raise BaseExceptionGroup(
                        "crawl invocation and worker session cleanup both failed",
                        [failure, close_failure],
                    ) from None
                raise
            try:
                db.close()
            except BaseException as close_failure:
                return _WorkerResult(payload, close_failure)
            return _WorkerResult(payload)

    def _execute_plan(self):
        with self.runner.execution_scope() as global_scope:
            if not global_scope.can_execute:
                return None
            with bind_execution_scope(global_scope):
                db = self._session_factory()
                try:
                    return self.plan_runner.run_next_due(
                        db,
                        scheduler=self.plan_scheduler,
                        global_scope=global_scope,
                    )
                finally:
                    db.close()

    def _requeue_unattempted(self, item: SweepItem) -> None:
        """Return an unverified worker selection to the ordinary FIFO tail."""

        self.runner.sweep.defer_selected_to_back(item)

    def _flush_frontier(self) -> int:
        with self.runner.execution_scope() as global_scope:
            if not global_scope.can_execute:
                return 0
            with bind_execution_scope(global_scope):
                db = self._session_factory()
                try:
                    return self.runner.flush(db, global_scope=global_scope)
                finally:
                    db.close()


__all__ = ["CrawlPool"]
