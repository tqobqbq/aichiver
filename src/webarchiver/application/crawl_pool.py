"""Threadpool crawl loop: apex-serial, politeness-gated, batched writes.

Design (docs/2026-07-10-get-post-split-and-sweep-frontier-design.md §6):
network waits and C-extension work release the GIL, so one process with a
thread pool gets 2–4 cores of effective parallelism. Two per-apex rules are
enforced together and are NOT interchangeable:

- Serial: at most one in-flight request per apex — protects the read-modify-
  write ApexSessionState (tier floor, cookies, UA) from thread races.
- Politeness: a minimum interval between request *starts* per apex, tracked
  in memory as ``next_allowed_at`` (completion time + interval + jitter).
  Serial alone is not rate limiting — concurrency 1 can still hammer a host.

Selection stays on the coordinating thread (the sweep is one shared, locked
structure); execution fans out to workers, each opening its own session.
Items whose apex is busy or not yet due wait in a bounded deferred list so
one hot apex cannot stall the scan for everyone else.
"""

from __future__ import annotations

import logging
import random
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from threading import Lock

from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.sweep_frontier import SweepItem, SweepOutcome
from webarchiver.db.session import SessionLocal

logger = logging.getLogger(__name__)


class ApexThrottle:
    """Per-apex serial + min-interval gate, process-local and lock-protected."""

    def __init__(
        self,
        *,
        min_interval_seconds: float,
        jitter_seconds: float = 0.0,
        rng: random.Random | None = None,
        clock=time.monotonic,
    ) -> None:
        if min_interval_seconds < 0 or jitter_seconds < 0:
            raise ValueError("politeness intervals must be >= 0")
        self.min_interval_seconds = float(min_interval_seconds)
        self.jitter_seconds = float(jitter_seconds)
        self._rng = rng or random.Random()
        self._clock = clock
        self._lock = Lock()
        self._in_flight: set[int] = set()
        self._next_allowed_at: dict[int, float] = {}

    def try_acquire(self, apex_id: int) -> bool:
        now = self._clock()
        with self._lock:
            if apex_id in self._in_flight:
                return False
            if now < self._next_allowed_at.get(apex_id, 0.0):
                return False
            self._in_flight.add(apex_id)
            return True

    def release(self, apex_id: int) -> None:
        """Completion stamps the politeness window for the apex's next start."""

        now = self._clock()
        pause = self.min_interval_seconds + (
            self._rng.uniform(0.0, self.jitter_seconds) if self.jitter_seconds else 0.0
        )
        with self._lock:
            self._in_flight.discard(apex_id)
            self._next_allowed_at[apex_id] = now + pause
            if len(self._next_allowed_at) > 100_000:
                self._next_allowed_at = {
                    apex: due for apex, due in self._next_allowed_at.items() if due > now
                }

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "profile": "apex-throttle-status-v1",
                "source": "process_local_memory",
                "in_flight_count": len(self._in_flight),
                "tracked_apex_count": len(self._next_allowed_at),
                "min_interval_seconds": self.min_interval_seconds,
                "jitter_seconds": self.jitter_seconds,
            }


class CrawlPool:
    """Coordinate select → throttle → execute over a worker pool."""

    def __init__(
        self,
        runner: FrontierRunner,
        *,
        workers: int = 4,
        min_interval_seconds: float = 2.0,
        jitter_seconds: float = 1.0,
        session_factory=SessionLocal,
        throttle: ApexThrottle | None = None,
        idle_sleep_seconds: float = 0.05,
    ) -> None:
        if workers < 1:
            raise ValueError("workers must be >= 1")
        self.runner = runner
        self.workers = workers
        self.throttle = throttle or ApexThrottle(
            min_interval_seconds=min_interval_seconds, jitter_seconds=jitter_seconds
        )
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
        dispatched = 0
        completed = 0
        idle_streak = 0
        stop_reason = "max_seconds"
        deferred: list[SweepItem] = []
        deferred_cap = self.workers * 2
        selection_db = self._session_factory()

        def settle(future: Future, item: SweepItem) -> None:
            nonlocal completed
            completed += 1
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

        try:
            with ThreadPoolExecutor(max_workers=self.workers) as executor:
                futures: dict[Future, SweepItem] = {}
                try:
                    while True:
                        if time.monotonic() >= deadline:
                            stop_reason = "max_seconds"
                            break
                        if max_iterations is not None and dispatched >= max_iterations:
                            stop_reason = "max_iterations"
                            break

                        launched = self._dispatch(
                            executor,
                            futures,
                            deferred,
                            budget=None if max_iterations is None else max_iterations - dispatched,
                        )

                        while (
                            len(futures) < self.workers
                            and len(deferred) < deferred_cap
                            and (max_iterations is None or dispatched + launched < max_iterations)
                        ):
                            item = self.runner.select_next(selection_db)
                            if item is None:
                                break
                            if self.throttle.try_acquire(item.apex_id):
                                futures[executor.submit(self._execute, item)] = item
                                launched += 1
                            else:
                                deferred.append(item)

                        dispatched += launched
                        if not futures:
                            if launched == 0 and not deferred:
                                idle_streak += 1
                                if idle_streak >= 3:
                                    stop_reason = "queue_exhausted"
                                    break
                            time.sleep(self._idle_sleep_seconds)
                            continue
                        idle_streak = 0

                        done, _pending = wait(
                            futures, timeout=self._idle_sleep_seconds, return_when=FIRST_COMPLETED
                        )
                        for future in done:
                            settle(future, futures.pop(future))
                finally:
                    # Loop exit — budget, exhaustion, or an unexpected raise:
                    # wait out in-flight work and settle every selection, so
                    # nothing stays wedged against the round barrier.
                    for future, item in list(futures.items()):
                        settle(future, item)
                    futures.clear()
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
        return {
            "profile": "crawl-pool-run-v1",
            "stop_reason": stop_reason,
            "workers": self.workers,
            "dispatched": dispatched,
            "completed": completed,
            "elapsed_seconds": round(time.monotonic() - started, 1),
            "status_counts": dict(sorted(status_counts.items())),
            "throttle": self.throttle.status(),
        }

    # -- internals ----------------------------------------------------------

    def _dispatch(
        self,
        executor: ThreadPoolExecutor,
        futures: dict[Future, SweepItem],
        deferred: list[SweepItem],
        *,
        budget: int | None,
    ) -> int:
        launched = 0
        still_waiting: list[SweepItem] = []
        for item in deferred:
            if (
                len(futures) < self.workers
                and (budget is None or launched < budget)
                and self.throttle.try_acquire(item.apex_id)
            ):
                futures[executor.submit(self._execute, item)] = item
                launched += 1
            else:
                still_waiting.append(item)
        deferred[:] = still_waiting
        return launched

    def _execute(self, item: SweepItem) -> dict[str, object]:
        db = self._session_factory()
        try:
            return self.runner.run_selected(db, item)
        finally:
            self.throttle.release(item.apex_id)
            db.close()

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
