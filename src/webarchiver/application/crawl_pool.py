"""Threadpool crawl loop: politeness-gated selection, batched writes.

Design (docs/2026-07-10-get-post-split-and-sweep-frontier-design.md §6):
network waits and C-extension work release the GIL, so one process with a
thread pool gets 2–4 cores of effective parallelism.

Passive politeness lives at the platform-managed capture point
(``capture/politeness.py``): sweep and nested routed captures cross
``CaptureOrchestrator.capture``, which atomically reserves process-local
fixed-window quota before each top-level transport attempt. Active
``fetch_http``/``fetch_playwright`` calls only consume the plan slice budget;
they use the limiter only when the script explicitly calls
``reserve_rate_limit``. The routed script's reserve hook is authoritative,
because a script may replace the default windows, disable limiting, or override
the function entirely. The pool therefore does not apply a platform policy in
advance. A worker-side ``RateLimitDeferred`` result atomically returns that URL
to the process-local FIFO tail. The coordinator gives every queued URL at most
one attempt per admission cycle and waits only when the entire completed cycle
was denied. Execution fans out to workers, each opening its own session.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime

from webarchiver.application.crawl_plans import PlanRunner
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.plan_scheduler import ActivePlanScheduler
from webarchiver.application.sweep_frontier import SweepItem, SweepOutcome
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE
from webarchiver.capture.politeness import (
    ApexThrottle,
    Throttle,
    apex_throttle,
)
from webarchiver.db.session import SessionLocal

logger = logging.getLogger(__name__)


class CrawlPool:
    """Coordinate select → execute/admit → rotate over a worker pool.

    Sweep items and due active-crawl plan slices share one executor; plans
    get ``plan_workers`` dedicated slots (default 1) so neither side can
    starve the other.  Plan ids are supplied by an id-ordered scheduler with
    a bounded ready queue; an idle pool sleeps toward the earliest future
    ``next_run_at`` instead of treating it as permanent exhaustion.
    """

    def __init__(
        self,
        runner: FrontierRunner,
        *,
        workers: int = 4,
        session_factory=SessionLocal,
        throttle: Throttle | None = None,
        idle_sleep_seconds: float = 0.05,
        plan_runner: PlanRunner | None = None,
        plan_workers: int = 1,
        plan_poll_seconds: float = 1.0,
        plan_ready_capacity: int | None = None,
        plan_scan_batch_size: int = 256,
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
            capacity = self.plan_workers * 2 if plan_ready_capacity is None else plan_ready_capacity
            self.plan_scheduler = plan_scheduler or ActivePlanScheduler(
                ready_capacity=capacity,
                scan_batch_size=plan_scan_batch_size,
            )
        else:
            self.plan_scheduler = None
        if throttle is not None:
            # Compatibility/diagnostic handle only. Authoritative admission is
            # performed by the routed script at the capture point.
            self.throttle = throttle
        else:
            self.throttle = apex_throttle()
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
        in_flight_plans: set[int] = set()
        last_plan_poll = float("-inf")
        admission_cycle_attempted: set[int] = set()
        admission_cycle_results = 0
        admission_cycle_denied = 0
        admission_cycle_earliest_retry_at: float | None = None
        admission_cycle_parked = False
        # Absolute monotonic deadline. It represents either the sweep's own
        # minimum-round barrier or an all-denied admission-cycle retry.
        sweep_wakeup_at: float | None = None
        selection_db = self._session_factory()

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
            if payload is None or str(payload.get("status") or "") != "rate_limited":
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

        def settle(future: Future, item: SweepItem) -> None:
            nonlocal completed
            completed += 1
            try:
                payload = future.result()
            except Exception:  # worker died past run_selected's guards
                note_admission_result(None)
                status_counts["worker_error"] = status_counts.get("worker_error", 0) + 1
                logger.exception("crawl worker failed for %s", item.url)
                try:
                    self._requeue_unattempted(selection_db, item)
                except Exception:  # settled in memory; only the flush failed
                    logger.exception("settle flush failed for %s", item.url)
                return
            note_admission_result(payload)
            outcome = str(payload.get("status") or "ran")
            status_counts[outcome] = status_counts.get(outcome, 0) + 1
            if on_result is not None:
                on_result(payload)

        def settle_plan(future: Future, plan_id: int) -> None:
            in_flight_plans.discard(plan_id)
            try:
                outcome = future.result()
            except Exception:  # DB settlement failures may still escape PlanRunner
                plan_status_counts["worker_error"] = plan_status_counts.get("worker_error", 0) + 1
                logger.exception("plan worker failed for plan %s", plan_id)
                return
            plan_status_counts[outcome.status] = plan_status_counts.get(outcome.status, 0) + 1

        def submit_plans(executor: ThreadPoolExecutor, plan_futures: dict[Future, int]) -> None:
            nonlocal last_plan_poll, plans_dispatched
            scheduler = self.plan_scheduler
            if scheduler is None:
                return

            def dispatch_ready() -> None:
                nonlocal plans_dispatched
                while len(plan_futures) < self.plan_workers:
                    remaining = remaining_iterations()
                    if remaining is not None and remaining <= 0:
                        break
                    plan_id = scheduler.pop_ready()
                    if plan_id is None:
                        break
                    in_flight_plans.add(plan_id)
                    plan_futures[executor.submit(self._execute_plan, plan_id)] = plan_id
                    plans_dispatched += 1

            dispatch_ready()
            # There is no dispatch capacity while every plan slot is busy.
            # Do not reopen a strict-ID round on every coordinator tick when
            # all due IDs are already ready or in flight.
            if len(plan_futures) >= self.plan_workers:
                return
            now_mono = time.monotonic()
            wake_due = scheduler.seconds_until_wakeup() == 0.0
            unavailable_changed = scheduler.parked_exclude_ids != frozenset(in_flight_plans)
            if (
                scheduler.parked
                and not wake_due
                and not unavailable_changed
                and now_mono - last_plan_poll < self._plan_poll_seconds
            ):
                return
            last_plan_poll = now_mono
            scheduler.refill(
                selection_db,
                exclude_ids=in_flight_plans,
            )
            dispatch_ready()

        def submit(executor: ThreadPoolExecutor, futures: dict[Future, SweepItem], item: SweepItem) -> None:
            futures[executor.submit(self._execute, item)] = item

        def coordinator_wake_delays(plan_futures: dict[Future, int]) -> list[float]:
            """Relative delays for every source that can make new work runnable."""

            delays: list[float] = []
            scheduler = self.plan_scheduler
            if scheduler is not None and len(plan_futures) < self.plan_workers:
                if scheduler.has_active_plans:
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
                futures: dict[Future, SweepItem] = {}
                plan_futures: dict[Future, int] = {}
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
                                or launched < int(remaining_iterations() or 0)
                            )
                        ):
                            poll = self.runner.poll_next(
                                selection_db,
                                exclude_url_ids=admission_cycle_attempted,
                            )
                            if poll.kind == "barrier":
                                break
                            if poll.kind == "queue_cycle":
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
                                now_mono = time.monotonic()
                                wake_at = now_mono + max(0.0, float(poll.wait_seconds or 0.0))
                                sweep_wakeup_at = wake_at if wake_at > now_mono else None
                                break
                            if poll.kind == "rollover":
                                reset_admission_cycle()
                                admission_cycle_parked = False
                                break
                            if poll.kind != "item" or poll.item is None:
                                raise RuntimeError(f"unsupported sweep poll event: {poll.kind!r}")
                            item = poll.item
                            scan_budget -= 1
                            admission_cycle_attempted.add(item.url_id)
                            submit(executor, futures, item)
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
                                settle_plan(future, plan_futures.pop(future))
                finally:
                    # Loop exit — budget, exhaustion, or an unexpected raise:
                    # wait out in-flight work and settle every selection, so
                    # nothing stays wedged against the round barrier.
                    for future, item in list(futures.items()):
                        settle(future, item)
                    futures.clear()
                    for future, plan_id in list(plan_futures.items()):
                        settle_plan(future, plan_id)
                    plan_futures.clear()
        finally:
            # Exit safety net (§7): buffered outcomes survive even an abort.
            try:
                self.runner.flush(selection_db)
            finally:
                selection_db.close()
        evidence: dict[str, object] = {
            "profile": "crawl-pool-run-v1",
            "stop_reason": stop_reason,
            "workers": self.workers,
            "iterations": total_dispatched(),
            "dispatched": dispatched,
            "completed": completed,
            "elapsed_seconds": round(time.monotonic() - started, 1),
            "status_counts": dict(sorted(status_counts.items())),
            "throttle": self.throttle.status(),
        }
        if self.plan_workers > 0:
            evidence["plans_dispatched"] = plans_dispatched
            evidence["plan_status_counts"] = dict(sorted(plan_status_counts.items()))
            evidence["plan_scheduler"] = self.plan_scheduler.status()
        return evidence

    # -- internals ----------------------------------------------------------

    def _execute(self, item: SweepItem) -> dict[str, object]:
        db = self._session_factory()
        try:
            return self.runner.run_selected(db, item)
        finally:
            db.close()

    def _execute_plan(self, plan_id: int):
        db = self._session_factory()
        try:
            return self.plan_runner.run_plan_id(db, plan_id, require_due=True)
        finally:
            db.close()

    def _requeue_unattempted(self, db, item: SweepItem) -> None:
        """Release a selection without a durable attempt stamp.

        A non-durable outcome unblocks the round barrier and lets the
        watermark advance; the row stays due and is re-selected next round
        (or after restart, from the watermark). Coordinator denials are known
        to be unsent; after an escaped worker error the remote outcome may be
        unknown, so this method does not claim that no network side effect
        occurred.
        """
        self.runner.sweep.record_outcome(
            db,
            SweepOutcome(url_id=item.url_id, attempted_at=datetime.now(UTC), durable=False),
        )


__all__ = ["ApexThrottle", "CrawlPool"]
