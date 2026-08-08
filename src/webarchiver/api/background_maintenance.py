"""Small optional background tasks for runtime-only scheduling.

The frontier probe snapshots the process-local sweep status each tick so
operators keep a lightweight health signal; the sweep itself refills on
demand inside the crawl process and needs no background driver.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from dataclasses import dataclass
from typing import Any


logger = logging.getLogger(__name__)

_DEFAULT_FRONTIER_PROBE_INTERVAL_SECONDS = 5.0


@dataclass
class BackgroundMaintenanceConfig:
    """Configuration for the in-process background task loop."""

    enabled: bool = False
    frontier_probe_interval_seconds: float = _DEFAULT_FRONTIER_PROBE_INTERVAL_SECONDS

    def __post_init__(self) -> None:
        if self.frontier_probe_interval_seconds <= 0:
            raise ValueError("frontier_probe_interval_seconds must be > 0")


@dataclass
class _TaskStatus:
    name: str
    tick_count: int = 0
    error_count: int = 0
    last_error: str | None = None
    last_result: Any = None

    def snapshot(self, *, enabled: bool) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": "active" if enabled else "disabled",
            "tick_count": self.tick_count,
            "error_count": self.error_count,
            "last_error": self.last_error,
            "last_result": self.last_result,
        }


class BackgroundMaintenanceService:
    """Run periodic in-memory scheduler tasks from inside the FastAPI process."""

    def __init__(
        self,
        *,
        frontier_runner: Any,
        config: BackgroundMaintenanceConfig | None = None,
    ) -> None:
        self._frontier_runner = frontier_runner
        self._config = config or BackgroundMaintenanceConfig()
        self._stop_event: asyncio.Event | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._runtime_frontier_queue_status = _TaskStatus(name="runtime_frontier_queue")

    @property
    def config(self) -> BackgroundMaintenanceConfig:
        return self._config

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "enabled": self._config.enabled,
            "runtime_frontier_queue": self._runtime_frontier_queue_status.snapshot(
                enabled=self._config.enabled,
            ),
        }

    def tick_runtime_frontier_queue(self) -> None:
        """Snapshot the process-local sweep status (health probe)."""

        self._tick(
            status=self._runtime_frontier_queue_status,
            log_label="runtime frontier queue",
        )

    def _tick(
        self,
        *,
        status: _TaskStatus,
        log_label: str,
    ) -> None:
        try:
            status.last_result = self._frontier_runner.runtime_frontier_queue_status()
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            status.error_count += 1
            status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("background %s tick failed: %s: %s", log_label, type(exc).__name__, exc)
        else:
            status.last_error = None
        finally:
            status.tick_count += 1

    async def start(self) -> None:
        if not self._config.enabled:
            logger.info("background maintenance disabled; skipping loop start")
            return
        if self._tasks:
            return
        self._stop_event = asyncio.Event()
        self._tasks.append(asyncio.create_task(self._runtime_frontier_queue_loop()))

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
        interval = self._config.frontier_probe_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_runtime_frontier_queue)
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


def build_default_background_maintenance_service(
    *,
    frontier_runner: Any,
) -> BackgroundMaintenanceService:
    """Build the process-local frontier status probe."""

    return BackgroundMaintenanceService(
        frontier_runner=frontier_runner,
        config=BackgroundMaintenanceConfig(
            enabled=_env_bool("WEBARCHIVER_BACKGROUND_MAINTENANCE_ENABLED"),
            frontier_probe_interval_seconds=_env_float(
                "WEBARCHIVER_FRONTIER_PROBE_INTERVAL_SECONDS",
                default=_DEFAULT_FRONTIER_PROBE_INTERVAL_SECONDS,
            ),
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
