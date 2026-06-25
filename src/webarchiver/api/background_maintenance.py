"""Small optional background tasks for runtime-only scheduling.

This loop fills the process-local frontier queue so operators can keep a
lightweight health signal without materializing scheduler state.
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
_DEFAULT_SITE_AI_CRAWLER_ARTIFACT_GC_INTERVAL_SECONDS = 3600.0
_DEFAULT_SITE_AI_CRAWLER_ARTIFACT_GC_KEEP = 1


@dataclass
class BackgroundMaintenanceConfig:
    """Configuration for the in-process background task loop."""

    enabled: bool = False
    runtime_frontier_queue_refill_interval_seconds: float = _DEFAULT_RUNTIME_FRONTIER_QUEUE_REFILL_INTERVAL_SECONDS
    runtime_frontier_queue_refill_size: int = _DEFAULT_RUNTIME_FRONTIER_QUEUE_REFILL_SIZE
    site_ai_crawler_artifact_gc_enabled: bool = False
    site_ai_crawler_artifact_gc_interval_seconds: float = _DEFAULT_SITE_AI_CRAWLER_ARTIFACT_GC_INTERVAL_SECONDS
    site_ai_crawler_artifact_gc_keep: int = _DEFAULT_SITE_AI_CRAWLER_ARTIFACT_GC_KEEP
    advisory_locks_enabled: bool = False

    def __post_init__(self) -> None:
        if self.runtime_frontier_queue_refill_interval_seconds <= 0:
            raise ValueError("runtime_frontier_queue_refill_interval_seconds must be > 0")
        if (
            isinstance(self.runtime_frontier_queue_refill_size, bool)
            or self.runtime_frontier_queue_refill_size < 1
        ):
            raise ValueError("runtime_frontier_queue_refill_size must be >= 1")
        if self.site_ai_crawler_artifact_gc_interval_seconds <= 0:
            raise ValueError("site_ai_crawler_artifact_gc_interval_seconds must be > 0")
        if (
            isinstance(self.site_ai_crawler_artifact_gc_keep, bool)
            or self.site_ai_crawler_artifact_gc_keep < 0
        ):
            raise ValueError("site_ai_crawler_artifact_gc_keep must be >= 0")


@dataclass
class _TaskStatus:
    name: str
    tick_count: int = 0
    error_count: int = 0
    last_error: str | None = None
    advisory_lock_skipped_count: int = 0
    advisory_lock_last_key: str | None = None
    advisory_lock_last_acquired: bool | None = None
    last_result: Any = None

    def snapshot(self, *, enabled: bool, advisory_locks_enabled: bool = False) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": "active" if enabled else "disabled",
            "tick_count": self.tick_count,
            "error_count": self.error_count,
            "last_error": self.last_error,
            "last_result": self.last_result,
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
        config: BackgroundMaintenanceConfig | None = None,
    ) -> None:
        self._frontier_runner = frontier_runner
        self._session_factory = session_factory
        self._config = config or BackgroundMaintenanceConfig()
        self._stop_event: asyncio.Event | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._runtime_frontier_queue_status = _TaskStatus(name="runtime_frontier_queue")
        self._site_ai_crawler_artifact_gc_status = _TaskStatus(name="site_ai_crawler_artifact_gc")

    @property
    def config(self) -> BackgroundMaintenanceConfig:
        return self._config

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "enabled": self._config.enabled,
            "runtime_frontier_queue": self._runtime_frontier_queue_status.snapshot(
                enabled=self._config.enabled,
                advisory_locks_enabled=self._config.advisory_locks_enabled,
            ),
            "site_ai_crawler_artifact_gc": self._site_ai_crawler_artifact_gc_status.snapshot(
                enabled=self._config.enabled and self._config.site_ai_crawler_artifact_gc_enabled,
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

    def tick_site_ai_crawler_artifact_gc(self) -> None:
        """Run one Site-AI package artifact GC pass (§5.5 codec retention)."""

        def prune(_session: Any) -> dict[str, Any]:
            from webarchiver.site_ai.package_lineage import prune_superseded_crawler_artifacts
            from webarchiver.site_ai.package_paths import site_packages_root

            root = site_packages_root()
            packages = 0
            pruned_files = 0
            pruned_stems: list[str] = []
            if not root.is_dir():
                return {"packages": packages, "pruned_files": pruned_files, "pruned": pruned_stems}
            for package_dir in sorted(path for path in root.iterdir() if path.is_dir()):
                if not (package_dir / "manifest.json").is_file():
                    continue
                packages += 1
                result = prune_superseded_crawler_artifacts(
                    package_dir,
                    keep=self._config.site_ai_crawler_artifact_gc_keep,
                    dry_run=False,
                )
                pruned_files += len(result.get("files", []))
                pruned_stems.extend(str(item) for item in result.get("pruned", []))
            return {"packages": packages, "pruned_files": pruned_files, "pruned": sorted(pruned_stems)}

        self._tick(
            status=self._site_ai_crawler_artifact_gc_status,
            lock_key="background-maintenance:site-ai-crawler-artifact-gc",
            work=prune,
            log_label="site AI crawler artifact GC",
        )

    def _tick(
        self,
        *,
        status: _TaskStatus,
        lock_key: str,
        work: Callable[[Any], Any],
        log_label: str,
    ) -> None:
        try:
            status.last_result = self._run_with_optional_advisory_lock(status=status, lock_key=lock_key, work=work)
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
        work: Callable[[Any], Any],
    ) -> Any:
        status.advisory_lock_last_key = lock_key
        if not self._config.advisory_locks_enabled:
            status.advisory_lock_last_acquired = None
            work_session: Any | None = None
            try:
                work_session = self._session_factory()
                return work(work_session)
            except Exception:
                self._rollback_session(work_session)
                raise
            finally:
                self._close_session(work_session)

        lock_session: Any | None = None
        work_session: Any | None = None
        try:
            lock_session = self._session_factory()
            acquired = self._acquire_advisory_lock(lock_session, status, lock_key)
            if not acquired:
                return None
            try:
                work_session = self._session_factory()
                return work(work_session)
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
        if self._config.site_ai_crawler_artifact_gc_enabled:
            self._tasks.append(asyncio.create_task(self._site_ai_crawler_artifact_gc_loop()))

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

    async def _site_ai_crawler_artifact_gc_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.site_ai_crawler_artifact_gc_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_site_ai_crawler_artifact_gc)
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

    from webarchiver.api.runtime import archive_service
    from webarchiver.db.session import SessionLocal

    return BackgroundMaintenanceService(
        frontier_runner=archive_service.frontier_runner,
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
            site_ai_crawler_artifact_gc_enabled=_env_bool("WEBARCHIVER_SITE_AI_CRAWLER_ARTIFACT_GC_ENABLED"),
            site_ai_crawler_artifact_gc_interval_seconds=_env_float(
                "WEBARCHIVER_SITE_AI_CRAWLER_ARTIFACT_GC_INTERVAL_SECONDS",
                default=_DEFAULT_SITE_AI_CRAWLER_ARTIFACT_GC_INTERVAL_SECONDS,
            ),
            site_ai_crawler_artifact_gc_keep=_env_int(
                "WEBARCHIVER_SITE_AI_CRAWLER_ARTIFACT_GC_KEEP",
                default=_DEFAULT_SITE_AI_CRAWLER_ARTIFACT_GC_KEEP,
                allow_zero=True,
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


def _env_int(name: str, *, default: int, allow_zero: bool = False) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 or (allow_zero and value == 0) else default
