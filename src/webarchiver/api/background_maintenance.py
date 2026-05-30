"""Small optional background tasks for runtime-only scheduling.

This loop fills the process-local frontier queue and scans generated-site-
crawler due rows so operators can keep a lightweight health signal without
materializing scheduler state.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy import text


logger = logging.getLogger(__name__)

_DEFAULT_RUNTIME_FRONTIER_QUEUE_REFILL_INTERVAL_SECONDS = 5.0
_DEFAULT_RUNTIME_FRONTIER_QUEUE_REFILL_SIZE = 500
_DEFAULT_GENERATED_SITE_CRAWLER_DUE_SCAN_INTERVAL_SECONDS = 30.0
_DEFAULT_GENERATED_SITE_CRAWLER_DUE_SCAN_BATCH_SIZE = 100


@dataclass
class BackgroundMaintenanceConfig:
    """Configuration for the in-process background task loop."""

    enabled: bool = False
    runtime_frontier_queue_refill_interval_seconds: float = _DEFAULT_RUNTIME_FRONTIER_QUEUE_REFILL_INTERVAL_SECONDS
    runtime_frontier_queue_refill_size: int = _DEFAULT_RUNTIME_FRONTIER_QUEUE_REFILL_SIZE
    generated_site_crawler_due_scan_interval_seconds: float = (
        _DEFAULT_GENERATED_SITE_CRAWLER_DUE_SCAN_INTERVAL_SECONDS
    )
    generated_site_crawler_due_scan_batch_size: int = _DEFAULT_GENERATED_SITE_CRAWLER_DUE_SCAN_BATCH_SIZE
    advisory_locks_enabled: bool = False

    def __post_init__(self) -> None:
        if self.runtime_frontier_queue_refill_interval_seconds <= 0:
            raise ValueError("runtime_frontier_queue_refill_interval_seconds must be > 0")
        if (
            isinstance(self.runtime_frontier_queue_refill_size, bool)
            or self.runtime_frontier_queue_refill_size < 1
        ):
            raise ValueError("runtime_frontier_queue_refill_size must be >= 1")
        if self.generated_site_crawler_due_scan_interval_seconds <= 0:
            raise ValueError("generated_site_crawler_due_scan_interval_seconds must be > 0")
        if (
            isinstance(self.generated_site_crawler_due_scan_batch_size, bool)
            or self.generated_site_crawler_due_scan_batch_size < 1
        ):
            raise ValueError("generated_site_crawler_due_scan_batch_size must be >= 1")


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
    """Run periodic in-memory scheduler tasks from inside the FastAPI process."""

    def __init__(
        self,
        *,
        frontier_runner: Any,
        session_factory: Callable[[], Any],
        generated_site_crawler_service: Any | None = None,
        config: BackgroundMaintenanceConfig | None = None,
    ) -> None:
        self._frontier_runner = frontier_runner
        self._generated_site_crawler_service = generated_site_crawler_service
        self._session_factory = session_factory
        self._config = config or BackgroundMaintenanceConfig()
        self._stop_event: asyncio.Event | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._runtime_frontier_queue_status = _TaskStatus(name="runtime_frontier_queue")
        self._generated_site_crawler_due_scan_status = _TaskStatus(name="generated_site_crawler_due_scan")

    @property
    def config(self) -> BackgroundMaintenanceConfig:
        return self._config

    def status_snapshot(self) -> dict[str, Any]:
        generated_due_scan_enabled = self._config.enabled and self._generated_site_crawler_service is not None
        return {
            "enabled": self._config.enabled,
            "runtime_frontier_queue": self._runtime_frontier_queue_status.snapshot(
                enabled=self._config.enabled,
                advisory_locks_enabled=self._config.advisory_locks_enabled,
            ),
            "generated_site_crawler_due_scan": self._generated_site_crawler_due_scan_status.snapshot(
                enabled=generated_due_scan_enabled,
                advisory_locks_enabled=self._config.advisory_locks_enabled,
            ),
        }

    def tick_runtime_frontier_queue(self) -> None:
        """Run one synchronous runtime frontier queue refill."""

        def refill(session: Any) -> None:
            self._frontier_runner.refill_runtime_frontier_queue(
                session,
                min_size=self._config.runtime_frontier_queue_refill_size,
            )

        self._tick(
            status=self._runtime_frontier_queue_status,
            lock_key="background-maintenance:runtime-frontier-queue",
            work=refill,
            log_label="runtime frontier queue",
        )

    def tick_generated_site_crawler_due_scan(self) -> None:
        """Run one synchronous generated-site-crawler due scan."""

        if self._generated_site_crawler_service is None:
            self._generated_site_crawler_due_scan_status.last_error = None
            self._generated_site_crawler_due_scan_status.tick_count += 1
            return

        self._tick(
            status=self._generated_site_crawler_due_scan_status,
            lock_key="background-maintenance:generated-site-crawler-due-scan",
            work=lambda session: self._generated_site_crawler_service.list_due_schedule_crawlers(
                session,
                limit=self._config.generated_site_crawler_due_scan_batch_size,
            ),
            log_label="generated site crawler due scan",
        )

    def _tick(
        self,
        *,
        status: _TaskStatus,
        lock_key: str,
        work: Callable[[Any], None],
        log_label: str,
    ) -> None:
        try:
            self._run_with_optional_advisory_lock(status=status, lock_key=lock_key, work=work)
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            status.error_count += 1
            status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("background %s tick failed: %s: %s", log_label, type(exc).__name__, exc)
        else:
            status.last_error = None
        finally:
            status.tick_count += 1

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
        self._tasks.append(asyncio.create_task(self._runtime_frontier_queue_loop()))
        if self._generated_site_crawler_service is not None:
            self._tasks.append(asyncio.create_task(self._generated_site_crawler_due_scan_loop()))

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

    async def _runtime_frontier_queue_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.runtime_frontier_queue_refill_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_runtime_frontier_queue)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _generated_site_crawler_due_scan_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.generated_site_crawler_due_scan_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_generated_site_crawler_due_scan)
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
    """Build a service wired to the project's default runner and DB."""

    from webarchiver.api.runtime import archive_service, generated_site_crawler_service
    from webarchiver.db.session import SessionLocal

    return BackgroundMaintenanceService(
        frontier_runner=archive_service.frontier_runner,
        generated_site_crawler_service=generated_site_crawler_service,
        session_factory=SessionLocal,
        config=BackgroundMaintenanceConfig(
            enabled=_env_bool("WEBARCHIVER_BACKGROUND_MAINTENANCE_ENABLED"),
            runtime_frontier_queue_refill_interval_seconds=_env_float(
                "WEBARCHIVER_RUNTIME_FRONTIER_QUEUE_REFILL_INTERVAL_SECONDS",
                default=_DEFAULT_RUNTIME_FRONTIER_QUEUE_REFILL_INTERVAL_SECONDS,
            ),
            runtime_frontier_queue_refill_size=_env_int(
                "WEBARCHIVER_RUNTIME_FRONTIER_QUEUE_REFILL_SIZE",
                default=_DEFAULT_RUNTIME_FRONTIER_QUEUE_REFILL_SIZE,
            ),
            generated_site_crawler_due_scan_interval_seconds=_env_float(
                "WEBARCHIVER_GENERATED_SITE_CRAWLER_DUE_SCAN_INTERVAL_SECONDS",
                default=_DEFAULT_GENERATED_SITE_CRAWLER_DUE_SCAN_INTERVAL_SECONDS,
            ),
            generated_site_crawler_due_scan_batch_size=_env_int(
                "WEBARCHIVER_GENERATED_SITE_CRAWLER_DUE_SCAN_BATCH_SIZE",
                default=_DEFAULT_GENERATED_SITE_CRAWLER_DUE_SCAN_BATCH_SIZE,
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
