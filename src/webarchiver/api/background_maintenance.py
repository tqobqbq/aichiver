"""FastAPI background maintenance service.

The frontier scheduling model relies on a few periodic maintenance tasks that
are otherwise only run on explicit operator API hits:

* ``FrontierRunner.expire_stale_leases`` — reclaims worker leases whose owner
  crashed before completing the attempt; until this runs, the corresponding
  ``HostBudgetState.in_flight_count`` slot stays consumed.
* ``FrontierRunner.sync_frontier_ready_queue`` — keeps the compact hot ready
  queue warm from the bounded execution projection so normal ``run_next`` calls
  do not have to do projection sync work on every cold queue miss.
* ``TopicLearningService.recompute_branch_yield_metrics`` — refreshes host and
  path branch-yield aggregates consumed by frontier ranking and host pacing.
* ``FrontierRunner.frontier_worker_tick`` — optionally drives already-acquired
  shard worker leases through a small static worker assignment list.

This module exposes a small ``BackgroundMaintenanceService`` plus a
``maintenance_lifespan`` async context manager so ``create_app()`` can opt in
to the background loop with one call. The service is **disabled by default**;
production deployments enable it via ``WEBARCHIVER_BACKGROUND_MAINTENANCE_ENABLED=true``
so that test suites, one-off CLI invocations, and Alembic shells never spin up
unexpected background traffic against the database.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy import text

logger = logging.getLogger(__name__)

_DEFAULT_LEASE_RECLAIM_INTERVAL_SECONDS = 5.0
_DEFAULT_LEASE_RECLAIM_BATCH_SIZE = 100
_DEFAULT_READY_QUEUE_SYNC_INTERVAL_SECONDS = 5.0
_DEFAULT_READY_QUEUE_SYNC_BATCH_SIZE = 500
_DEFAULT_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS = 60.0
_DEFAULT_FRONTIER_WORKER_TICK_INTERVAL_SECONDS = 1.0


@dataclass(frozen=True)
class BackgroundWorkerTickAssignment:
    """A static worker lease generation that this process is allowed to tick.

    The background service deliberately does not acquire or rebalance worker
    leases. Operators must acquire the lease first and pass the current
    generation here, which keeps this loop from silently taking ownership in
    multi-instance deployments without leader election.
    """

    worker_id: str
    shard_id: int
    worker_lease_generation: int
    crawl_job_id: int | None = None

    def __post_init__(self) -> None:
        if not self.worker_id:
            raise ValueError("worker_id is required")
        if isinstance(self.shard_id, bool) or self.shard_id < 0:
            raise ValueError("shard_id must be >= 0")
        if isinstance(self.worker_lease_generation, bool) or self.worker_lease_generation < 1:
            raise ValueError("worker_lease_generation must be >= 1")
        if self.crawl_job_id is not None and (isinstance(self.crawl_job_id, bool) or self.crawl_job_id < 1):
            raise ValueError("crawl_job_id must be >= 1")


@dataclass
class BackgroundMaintenanceConfig:
    """Configuration for the in-process background maintenance loop."""

    enabled: bool = False
    lease_reclaim_interval_seconds: float = _DEFAULT_LEASE_RECLAIM_INTERVAL_SECONDS
    lease_reclaim_batch_size: int = _DEFAULT_LEASE_RECLAIM_BATCH_SIZE
    ready_queue_sync_interval_seconds: float = _DEFAULT_READY_QUEUE_SYNC_INTERVAL_SECONDS
    ready_queue_sync_batch_size: int = _DEFAULT_READY_QUEUE_SYNC_BATCH_SIZE
    branch_yield_recompute_interval_seconds: float = _DEFAULT_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS
    frontier_worker_tick_interval_seconds: float = _DEFAULT_FRONTIER_WORKER_TICK_INTERVAL_SECONDS
    frontier_worker_tick_assignments: tuple[BackgroundWorkerTickAssignment, ...] = field(default_factory=tuple)
    advisory_locks_enabled: bool = False

    def __post_init__(self) -> None:
        if self.lease_reclaim_interval_seconds <= 0:
            raise ValueError("lease_reclaim_interval_seconds must be > 0")
        if isinstance(self.lease_reclaim_batch_size, bool) or self.lease_reclaim_batch_size < 1:
            raise ValueError("lease_reclaim_batch_size must be >= 1")
        if self.ready_queue_sync_interval_seconds <= 0:
            raise ValueError("ready_queue_sync_interval_seconds must be > 0")
        if isinstance(self.ready_queue_sync_batch_size, bool) or self.ready_queue_sync_batch_size < 1:
            raise ValueError("ready_queue_sync_batch_size must be >= 1")
        if self.branch_yield_recompute_interval_seconds <= 0:
            raise ValueError("branch_yield_recompute_interval_seconds must be > 0")
        if self.frontier_worker_tick_interval_seconds <= 0:
            raise ValueError("frontier_worker_tick_interval_seconds must be > 0")
        self.frontier_worker_tick_assignments = tuple(self.frontier_worker_tick_assignments)


@dataclass
class _TaskStatus:
    name: str
    tick_count: int = 0
    error_count: int = 0
    last_error: str | None = None
    advisory_lock_skipped_count: int = 0
    advisory_lock_last_key: str | None = None
    advisory_lock_last_acquired: bool | None = None

    def snapshot(self, *, enabled: bool, advisory_locks_enabled: bool = False) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": "active" if enabled else "disabled",
            "tick_count": self.tick_count,
            "error_count": self.error_count,
            "last_error": self.last_error,
            "advisory_lock": {
                "enabled": advisory_locks_enabled,
                "skipped_count": self.advisory_lock_skipped_count,
                "last_key": self.advisory_lock_last_key,
                "last_acquired": self.advisory_lock_last_acquired,
            },
        }


class BackgroundMaintenanceService:
    """Run periodic frontier maintenance from inside the FastAPI process."""

    def __init__(
        self,
        *,
        frontier_runner: Any,
        topic_learning_service: Any | None = None,
        session_factory: Callable[[], Any],
        config: BackgroundMaintenanceConfig | None = None,
    ) -> None:
        self._frontier_runner = frontier_runner
        self._topic_learning_service = topic_learning_service
        self._session_factory = session_factory
        self._config = config or BackgroundMaintenanceConfig()
        self._stop_event: asyncio.Event | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._lease_reclaim_status = _TaskStatus(name="lease_reclaim")
        self._ready_queue_sync_status = _TaskStatus(name="ready_queue_sync")
        self._branch_yield_recompute_status = _TaskStatus(name="branch_yield_recompute")
        self._frontier_worker_tick_status = _TaskStatus(name="frontier_worker_tick")

    @property
    def config(self) -> BackgroundMaintenanceConfig:
        return self._config

    def status_snapshot(self) -> dict[str, Any]:
        frontier_worker_tick_enabled = self._config.enabled and bool(self._config.frontier_worker_tick_assignments)
        branch_yield_recompute_enabled = self._config.enabled and self._topic_learning_service is not None
        frontier_worker_tick = self._frontier_worker_tick_status.snapshot(
            enabled=frontier_worker_tick_enabled,
            advisory_locks_enabled=self._config.advisory_locks_enabled,
        )
        frontier_worker_tick["assignment_count"] = len(self._config.frontier_worker_tick_assignments)
        return {
            "enabled": self._config.enabled,
            "lease_reclaim": self._lease_reclaim_status.snapshot(
                enabled=self._config.enabled,
                advisory_locks_enabled=self._config.advisory_locks_enabled,
            ),
            "ready_queue_sync": self._ready_queue_sync_status.snapshot(
                enabled=self._config.enabled,
                advisory_locks_enabled=self._config.advisory_locks_enabled,
            ),
            "branch_yield_recompute": self._branch_yield_recompute_status.snapshot(
                enabled=branch_yield_recompute_enabled,
                advisory_locks_enabled=self._config.advisory_locks_enabled,
            ),
            "frontier_worker_tick": frontier_worker_tick,
        }

    def tick_lease_reclaim(self) -> None:
        """Run one synchronous tick of stale-lease reclaim."""

        try:
            self._run_with_optional_advisory_lock(
                status=self._lease_reclaim_status,
                lock_key="background-maintenance:lease-reclaim",
                work=lambda session: (
                    self._frontier_runner.expire_stale_leases(
                        session,
                        limit=self._config.lease_reclaim_batch_size,
                    )
                ),
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._lease_reclaim_status.error_count += 1
            self._lease_reclaim_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background lease reclaim tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._lease_reclaim_status.last_error = None
        finally:
            self._lease_reclaim_status.tick_count += 1

    def tick_ready_queue_sync(self) -> None:
        """Run one synchronous tick of frontier ready-queue projection sync."""

        def sync_ready_queue(session: Any) -> None:
            self._frontier_runner.sync_frontier_ready_queue(
                session,
                limit=self._config.ready_queue_sync_batch_size,
            )
            commit = getattr(session, "commit", None)
            if callable(commit):
                commit()

        try:
            self._run_with_optional_advisory_lock(
                status=self._ready_queue_sync_status,
                lock_key="background-maintenance:ready-queue-sync",
                work=sync_ready_queue,
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._ready_queue_sync_status.error_count += 1
            self._ready_queue_sync_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background ready queue sync tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._ready_queue_sync_status.last_error = None
        finally:
            self._ready_queue_sync_status.tick_count += 1

    def tick_branch_yield_recompute(self) -> None:
        """Run one synchronous tick of topic branch-yield aggregate recompute."""

        if self._topic_learning_service is None:
            self._branch_yield_recompute_status.last_error = None
            self._branch_yield_recompute_status.tick_count += 1
            return

        try:
            self._run_with_optional_advisory_lock(
                status=self._branch_yield_recompute_status,
                lock_key="background-maintenance:branch-yield-recompute",
                work=lambda session: self._topic_learning_service.recompute_branch_yield_metrics(session),
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._branch_yield_recompute_status.error_count += 1
            self._branch_yield_recompute_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background branch yield recompute tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._branch_yield_recompute_status.last_error = None
        finally:
            self._branch_yield_recompute_status.tick_count += 1

    def tick_frontier_worker(self) -> None:
        """Run one synchronous tick across configured frontier worker assignments."""

        assignments = self._config.frontier_worker_tick_assignments
        if not assignments:
            self._frontier_worker_tick_status.last_error = None
            self._frontier_worker_tick_status.tick_count += 1
            return
        last_error: str | None = None
        try:
            for assignment in assignments:
                try:
                    lock_key = self._frontier_worker_tick_lock_key(assignment)
                    self._run_with_optional_advisory_lock(
                        status=self._frontier_worker_tick_status,
                        lock_key=lock_key,
                        work=lambda session, assignment=assignment: (
                            self._frontier_runner.frontier_worker_tick(
                                session,
                                worker_id=assignment.worker_id,
                                shard_id=assignment.shard_id,
                                worker_lease_generation=assignment.worker_lease_generation,
                                crawl_job_id=assignment.crawl_job_id,
                            )
                        ),
                    )
                except Exception as exc:  # pragma: no cover - logged for ops visibility
                    self._frontier_worker_tick_status.error_count += 1
                    last_error = f"{type(exc).__name__}: {exc}"
                    logger.warning(
                        "background frontier worker tick failed: %s: %s",
                        type(exc).__name__,
                        exc,
                    )
        finally:
            if last_error is None:
                self._frontier_worker_tick_status.last_error = None
            else:
                self._frontier_worker_tick_status.last_error = last_error
            self._frontier_worker_tick_status.tick_count += 1

    def _frontier_worker_tick_lock_key(self, assignment: BackgroundWorkerTickAssignment) -> str:
        crawl_job_id = assignment.crawl_job_id if assignment.crawl_job_id is not None else ""
        return (
            "background-maintenance:frontier-worker:"
            f"{assignment.worker_id}:{assignment.shard_id}:{assignment.worker_lease_generation}:{crawl_job_id}"
        )

    def _run_with_optional_advisory_lock(
        self,
        *,
        status: _TaskStatus,
        lock_key: str,
        work: Callable[[Any], None],
    ) -> None:
        status.advisory_lock_last_key = lock_key
        if not self._config.advisory_locks_enabled:
            status.advisory_lock_last_acquired = None
            work_session: Any | None = None
            try:
                work_session = self._session_factory()
                work(work_session)
            except Exception:
                self._rollback_session(work_session)
                raise
            finally:
                self._close_session(work_session)
            return

        lock_session: Any | None = None
        work_session: Any | None = None
        try:
            lock_session = self._session_factory()
            acquired = self._acquire_advisory_lock(lock_session, status, lock_key)
            if not acquired:
                return
            try:
                work_session = self._session_factory()
                work(work_session)
            except Exception:
                self._rollback_session(work_session)
                raise
            finally:
                self._close_session(work_session)
        finally:
            self._rollback_session(lock_session)
            self._close_session(lock_session)

    def _acquire_advisory_lock(self, session: Any, status: _TaskStatus, key: str) -> bool:
        status.advisory_lock_last_key = key
        lock_id = self._advisory_lock_id(key)
        acquired = bool(
            session.execute(
                text("SELECT pg_try_advisory_xact_lock(:lock_id)"),
                {"lock_id": lock_id},
            ).scalar_one()
        )
        status.advisory_lock_last_acquired = acquired
        if not acquired:
            status.advisory_lock_skipped_count += 1
        return acquired

    @staticmethod
    def _advisory_lock_id(key: str) -> int:
        digest = hashlib.sha256(key.encode("utf-8")).digest()
        return int.from_bytes(digest[:8], byteorder="big", signed=False) & ((1 << 63) - 1)

    @staticmethod
    def _rollback_session(session: Any | None) -> None:
        if session is None:
            return
        rollback = getattr(session, "rollback", None)
        if callable(rollback):
            with contextlib.suppress(Exception):
                rollback()

    @staticmethod
    def _close_session(session: Any | None) -> None:
        if session is None:
            return
        close = getattr(session, "close", None)
        if callable(close):
            with contextlib.suppress(Exception):
                close()

    async def start(self) -> None:
        if not self._config.enabled:
            logger.info("background maintenance disabled; skipping loop start")
            return
        if self._tasks:
            return
        self._stop_event = asyncio.Event()
        self._tasks.append(asyncio.create_task(self._lease_reclaim_loop()))
        self._tasks.append(asyncio.create_task(self._ready_queue_sync_loop()))
        if self._topic_learning_service is not None:
            self._tasks.append(asyncio.create_task(self._branch_yield_recompute_loop()))
        if self._config.frontier_worker_tick_assignments:
            self._tasks.append(asyncio.create_task(self._frontier_worker_tick_loop()))

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        tasks = list(self._tasks)
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(BaseException):
                await task
        self._stop_event = None

    async def _lease_reclaim_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.lease_reclaim_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_lease_reclaim)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _ready_queue_sync_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.ready_queue_sync_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_ready_queue_sync)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _branch_yield_recompute_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.branch_yield_recompute_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_branch_yield_recompute)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _frontier_worker_tick_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.frontier_worker_tick_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_frontier_worker)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break


@contextlib.asynccontextmanager
async def maintenance_lifespan(service: BackgroundMaintenanceService):
    """Async context manager that drives ``start``/``stop`` for FastAPI lifespan."""

    await service.start()
    try:
        yield
    finally:
        await service.stop()


def build_default_background_maintenance_service() -> BackgroundMaintenanceService:
    """Build a service wired to the project's default frontier runner and DB.

    Heavy runtime imports stay inside this factory so tests can inject a
    lightweight service into ``create_app()`` without loading the full frontier
    and SQLAlchemy stack. The module-level ``api.app`` still calls this factory
    when ``webarchiver.api.app`` itself is imported.
    """

    from webarchiver.application.frontier import FrontierRunner
    from webarchiver.api.runtime import topic_learning_service
    from webarchiver.db.session import SessionLocal

    return BackgroundMaintenanceService(
        frontier_runner=FrontierRunner(),
        topic_learning_service=topic_learning_service,
        session_factory=SessionLocal,
        config=BackgroundMaintenanceConfig(
            enabled=_env_bool("WEBARCHIVER_BACKGROUND_MAINTENANCE_ENABLED"),
            lease_reclaim_interval_seconds=_env_float(
                "WEBARCHIVER_LEASE_RECLAIM_INTERVAL_SECONDS",
                default=_DEFAULT_LEASE_RECLAIM_INTERVAL_SECONDS,
            ),
            lease_reclaim_batch_size=_env_int(
                "WEBARCHIVER_LEASE_RECLAIM_BATCH_SIZE",
                default=_DEFAULT_LEASE_RECLAIM_BATCH_SIZE,
            ),
            ready_queue_sync_interval_seconds=_env_float(
                "WEBARCHIVER_READY_QUEUE_SYNC_INTERVAL_SECONDS",
                default=_DEFAULT_READY_QUEUE_SYNC_INTERVAL_SECONDS,
            ),
            ready_queue_sync_batch_size=_env_int(
                "WEBARCHIVER_READY_QUEUE_SYNC_BATCH_SIZE",
                default=_DEFAULT_READY_QUEUE_SYNC_BATCH_SIZE,
            ),
            branch_yield_recompute_interval_seconds=_env_float(
                "WEBARCHIVER_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS",
                default=_DEFAULT_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS,
            ),
            frontier_worker_tick_interval_seconds=_env_float(
                "WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS",
                default=_DEFAULT_FRONTIER_WORKER_TICK_INTERVAL_SECONDS,
            ),
            frontier_worker_tick_assignments=_env_worker_tick_assignments(
                "WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS",
            ),
            advisory_locks_enabled=_env_bool("WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED"),
        ),
    )


def _env_bool(name: str) -> bool:
    return os.getenv(name, "").lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, *, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_int(name: str, *, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_worker_tick_assignments(name: str) -> tuple[BackgroundWorkerTickAssignment, ...]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return ()
    assignments: list[BackgroundWorkerTickAssignment] = []
    for item in raw.split(","):
        text = item.strip()
        if not text:
            continue
        parts = [part.strip() for part in text.split(":")]
        if len(parts) not in {3, 4}:
            raise ValueError(
                f"{name} entries must use worker_id:shard_id:worker_lease_generation[:crawl_job_id]"
            )
        worker_id = parts[0]
        try:
            shard_id = int(parts[1])
            worker_lease_generation = int(parts[2])
            crawl_job_id = int(parts[3]) if len(parts) == 4 and parts[3] else None
        except ValueError as exc:
            raise ValueError(
                f"{name} entries must use integer shard_id, worker_lease_generation, and crawl_job_id"
            ) from exc
        assignments.append(
            BackgroundWorkerTickAssignment(
                worker_id=worker_id,
                shard_id=shard_id,
                worker_lease_generation=worker_lease_generation,
                crawl_job_id=crawl_job_id,
            )
        )
    return tuple(assignments)
