"""Threadpool crawl loop: politeness-gated selection, batched writes.

Design (docs/2026-07-10-get-post-split-and-sweep-frontier-design.md §6):
network waits and C-extension work release the GIL, so one process with a
thread pool gets 2–4 cores of effective parallelism.

Politeness itself lives at the fetch choke point (capture/politeness.py):
every network path — sweep workers, nested routed captures, plan runs —
crosses ``CaptureOrchestrator.capture``, which holds the apex's serial slot
and paces sends there. This pool only *peeks* the shared throttle
(``would_admit``) to avoid parking a worker on an apex that is busy or not yet
due; items that would block wait in a bounded deferred list so one hot apex
cannot stall the scan for everyone else. Selection stays on the coordinating
thread (the sweep is one shared, locked structure); execution fans out to
workers, each opening its own session.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime

from webarchiver.application.crawl_plans import PlanRunner, due_plans
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.sweep_frontier import SweepItem, SweepOutcome
from webarchiver.capture.politeness import ApexThrottle, apex_throttle, configure_apex_throttle
from webarchiver.db.session import SessionLocal

logger = logging.getLogger(__name__)


class CrawlPool:
    """Coordinate select → admit-peek → execute over a worker pool.

    Sweep items and due active-crawl plan slices share one executor; plans
    get ``plan_workers`` dedicated slots (default 1) so neither side can
    starve the other.
    """

    def __init__(
        self,
        runner: FrontierRunner,
        *,
        workers: int = 4,
        min_interval_seconds: float | None = None,
        jitter_seconds: float | None = None,
        session_factory=SessionLocal,
        throttle: ApexThrottle | None = None,
        idle_sleep_seconds: float = 0.05,
        plan_runner: PlanRunner | None = None,
        plan_workers: int = 0,
        plan_poll_seconds: float = 1.0,
    ) -> None:
        if workers < 1:
            raise ValueError("workers must be >= 1")
        if plan_workers < 0:
            raise ValueError("plan_workers must be >= 0")
        self.runner = runner
        self.workers = workers
        self.plan_runner = plan_runner
        self.plan_workers = plan_workers if plan_runner is not None else 0
        self._plan_poll_seconds = plan_poll_seconds
        if throttle is not None:
            self.throttle = throttle
        elif min_interval_seconds is not None:
            self.throttle = configure_apex_throttle(
                min_interval_seconds=min_interval_seconds,
                jitter_seconds=jitter_seconds or 0.0,
            )
        else:
            self.throttle = apex_throttle()
        self._session_factory = session_factory
        self._idle_sleep_seconds = idle_sleep_seconds

    def crawl(
        self,
        *,
        max_seconds: float = 60.0,
        max_iterations: int | None = None,
        on_result=None,
    ) -> dict[str, object]:
        """Run until the time/iteration budget or an exhausted frontier.

        Returns compact run evidence: iteration and status counts plus the
        stop reason. ``on_result(payload)`` observes each completed item.
        """

        started = time.monotonic()
        deadline = started + max_seconds
        status_counts: dict[str, int] = {}
        plan_status_counts: dict[str, int] = {}
        dispatched = 0
        completed = 0
        plans_dispatched = 0
        idle_streak = 0
        stop_reason = "max_seconds"
        deferred: list[SweepItem] = []
        deferred_cap = self.workers * 2
        # Dispatch bookkeeping, not politeness: one in-flight item per apex so
        # a same-apex submission never parks a worker on the fetch-side serial
        # slot. Coordinator-thread only.
        busy_apexes: set[str] = set()
        in_flight_plans: set[int] = set()
        last_plan_poll = float("-inf")
        selection_db = self._session_factory()

        def settle(future: Future, item: SweepItem) -> None:
            nonlocal completed
            completed += 1
            busy_apexes.discard(item.apex_key)
            try:
                payload = future.result()
            except Exception:  # worker died past run_selected's guards
                status_counts["worker_error"] = status_counts.get("worker_error", 0) + 1
                logger.exception("crawl worker failed for %s", item.url)
                try:
                    self._requeue_unattempted(selection_db, item)
                except Exception:  # settled in memory; only the flush failed
                    logger.exception("settle flush failed for %s", item.url)
                return
            outcome = str(payload.get("status") or "ran")
            status_counts[outcome] = status_counts.get(outcome, 0) + 1
            if on_result is not None:
                on_result(payload)

        def settle_plan(future: Future, plan_id: int) -> None:
            in_flight_plans.discard(plan_id)
            try:
                outcome = future.result()
            except Exception:  # PlanRunner.run_plan is total; only lookup can raise
                plan_status_counts["worker_error"] = plan_status_counts.get("worker_error", 0) + 1
                logger.exception("plan worker failed for plan %s", plan_id)
                return
            plan_status_counts[outcome.status] = plan_status_counts.get(outcome.status, 0) + 1

        def submit_due_plans(executor: ThreadPoolExecutor, plan_futures: dict[Future, int]) -> None:
            nonlocal last_plan_poll, plans_dispatched
            if self.plan_workers <= 0 or len(plan_futures) >= self.plan_workers:
                return
            now_mono = time.monotonic()
            if now_mono - last_plan_poll < self._plan_poll_seconds:
                return
            last_plan_poll = now_mono
            due = due_plans(
                selection_db,
                limit=self.plan_workers - len(plan_futures),
                exclude_ids=in_flight_plans,
            )
            for plan in due:
                plan_id = int(plan.id)
                in_flight_plans.add(plan_id)
                plan_futures[executor.submit(self._execute_plan, plan_id)] = plan_id
                plans_dispatched += 1

        def admit(item: SweepItem) -> bool:
            return item.apex_key not in busy_apexes and self.throttle.would_admit(item.apex_key)

        def submit(executor: ThreadPoolExecutor, futures: dict[Future, SweepItem], item: SweepItem) -> None:
            busy_apexes.add(item.apex_key)
            futures[executor.submit(self._execute, item)] = item

        try:
            with ThreadPoolExecutor(max_workers=self.workers + self.plan_workers) as executor:
                futures: dict[Future, SweepItem] = {}
                plan_futures: dict[Future, int] = {}
                try:
                    while True:
                        if time.monotonic() >= deadline:
                            stop_reason = "max_seconds"
                            break
                        if max_iterations is not None and dispatched >= max_iterations:
                            stop_reason = "max_iterations"
                            break

                        submit_due_plans(executor, plan_futures)

                        launched = 0
                        still_waiting: list[SweepItem] = []
                        for item in deferred:
                            budget = None if max_iterations is None else max_iterations - dispatched
                            if (
                                len(futures) < self.workers
                                and (budget is None or launched < budget)
                                and admit(item)
                            ):
                                submit(executor, futures, item)
                                launched += 1
                            else:
                                still_waiting.append(item)
                        deferred[:] = still_waiting

                        while (
                            len(futures) < self.workers
                            and len(deferred) < deferred_cap
                            and (max_iterations is None or dispatched + launched < max_iterations)
                        ):
                            item = self.runner.select_next(selection_db)
                            if item is None:
                                break
                            if admit(item):
                                submit(executor, futures, item)
                                launched += 1
                            else:
                                deferred.append(item)

                        dispatched += launched
                        if not futures and not plan_futures:
                            if launched == 0 and not deferred:
                                idle_streak += 1
                                if idle_streak >= 3 and not self._plans_pending(selection_db):
                                    stop_reason = "queue_exhausted"
                                    break
                            time.sleep(self._idle_sleep_seconds)
                            continue
                        idle_streak = 0

                        done, _pending = wait(
                            {**futures, **plan_futures},
                            timeout=self._idle_sleep_seconds,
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
                    for item in deferred:
                        try:
                            self._requeue_unattempted(selection_db, item)
                        except Exception:  # settled in memory; only the flush failed
                            logger.exception("deferred settle flush failed for %s", item.url)
                    deferred.clear()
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
            "dispatched": dispatched,
            "completed": completed,
            "elapsed_seconds": round(time.monotonic() - started, 1),
            "status_counts": dict(sorted(status_counts.items())),
            "throttle": self.throttle.status(),
        }
        if self.plan_workers > 0:
            evidence["plans_dispatched"] = plans_dispatched
            evidence["plan_status_counts"] = dict(sorted(plan_status_counts.items()))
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
            return self.plan_runner.run_plan_id(db, plan_id)
        finally:
            db.close()

    def _plans_pending(self, db) -> bool:
        return self.plan_workers > 0 and bool(due_plans(db, limit=1))

    def _requeue_unattempted(self, db, item: SweepItem) -> None:
        """Release a never-attempted selection without stamping the row.

        A non-durable outcome unblocks the round barrier and lets the
        watermark advance; the row stays due and is re-selected next round
        (or after restart, from the watermark).
        """
        self.runner.sweep.record_outcome(
            db,
            SweepOutcome(url_id=item.url_id, attempted_at=datetime.now(UTC), durable=False),
        )


__all__ = ["ApexThrottle", "CrawlPool"]
