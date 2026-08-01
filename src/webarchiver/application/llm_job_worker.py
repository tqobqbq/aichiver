from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import logging
import os
from typing import Any, Callable

from webarchiver.application.llm_jobs import LlmJobService, llm_job_service


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LlmJobWorkerConfig:
    enabled: bool = True
    poll_interval_seconds: float = 1.0

    def __post_init__(self) -> None:
        if self.poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be > 0")


class LlmJobWorker:
    """Consume recoverable LLM jobs without holding an HTTP request open."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any],
        jobs: LlmJobService = llm_job_service,
        config: LlmJobWorkerConfig | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._jobs = jobs
        self._config = config or LlmJobWorkerConfig()
        self._stop_event: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._processed = 0
        self._failures = 0
        self._last_job_id: int | None = None
        self._last_error: str | None = None

    def status_snapshot(self) -> dict[str, object]:
        return {
            "name": "llm_job_worker",
            "status": "active" if self._task is not None else "disabled",
            "enabled": self._config.enabled,
            "processed": self._processed,
            "failures": self._failures,
            "last_job_id": self._last_job_id,
            "last_error": self._last_error,
        }

    async def start(self) -> None:
        if not self._config.enabled or self._task is not None:
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="webarchiver-llm-jobs")

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        task, self._task = self._task, None
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._stop_event = None

    def run_once(self) -> dict[str, object] | None:
        db = self._session_factory()
        try:
            result = self._jobs.run(db)
        except Exception:
            rollback = getattr(db, "rollback", None)
            if callable(rollback):
                with contextlib.suppress(Exception):
                    rollback()
            raise
        finally:
            close = getattr(db, "close", None)
            if callable(close):
                close()
        return result

    async def _run_loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                result = await asyncio.to_thread(self.run_once)
            except Exception as exc:  # pragma: no cover - surfaced in health and logs
                self._failures += 1
                self._last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("LLM job worker tick failed: %s", self._last_error)
                await self._wait_for_poll()
                continue
            self._last_error = None
            if result is None:
                await self._wait_for_poll()
                continue
            self._processed += 1
            job_id = result.get("id")
            self._last_job_id = job_id if isinstance(job_id, int) else None

    async def _wait_for_poll(self) -> None:
        assert self._stop_event is not None
        try:
            await asyncio.wait_for(
                self._stop_event.wait(),
                timeout=self._config.poll_interval_seconds,
            )
        except asyncio.TimeoutError:
            pass


def build_default_llm_job_worker() -> LlmJobWorker:
    from webarchiver.db.session import SessionLocal

    raw_interval = os.getenv("WEBARCHIVER_LLM_JOB_POLL_INTERVAL_SECONDS", "").strip()
    try:
        interval = float(raw_interval) if raw_interval else 1.0
    except ValueError:
        interval = 1.0
    if interval <= 0:
        interval = 1.0
    enabled = os.getenv("WEBARCHIVER_LLM_JOB_WORKER_ENABLED", "true").casefold() in {
        "1",
        "true",
        "yes",
        "on",
    }
    return LlmJobWorker(
        session_factory=SessionLocal,
        config=LlmJobWorkerConfig(enabled=enabled, poll_interval_seconds=interval),
    )
