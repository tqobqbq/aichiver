from __future__ import annotations

import multiprocessing
from concurrent.futures import ProcessPoolExecutor, TimeoutError

from webarchiver.db.session import SessionLocal
from webarchiver.settings import get_settings
from webarchiver.worker.contracts import ApplySchemaRequest, CaptureRequest, WorkerResult
from webarchiver.worker.runtime import run_apply_schema, run_capture


def _execute_capture(request: CaptureRequest) -> WorkerResult:
    db = SessionLocal()
    try:
        return run_capture(db, request)
    finally:
        db.close()


def _execute_apply_schema(request: ApplySchemaRequest) -> WorkerResult:
    db = SessionLocal()
    try:
        return run_apply_schema(db, request)
    finally:
        db.close()


class WorkerExecutionService:
    def __init__(self) -> None:
        settings = get_settings()
        # "spawn" is safer than the Linux default "fork" for many library stacks.
        self.executor = ProcessPoolExecutor(
            max_workers=settings.worker_max_processes,
            mp_context=multiprocessing.get_context("spawn"),
        )
        self.capture_timeout = settings.worker_capture_timeout_seconds
        self.apply_schema_timeout = settings.worker_apply_schema_timeout_seconds

    def __enter__(self) -> "WorkerExecutionService":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.shutdown()

    def shutdown(self, wait: bool = True, cancel_futures: bool = True) -> None:
        self.executor.shutdown(wait=wait, cancel_futures=cancel_futures)

    def execute_capture(self, request: CaptureRequest) -> WorkerResult:
        future = self.executor.submit(_execute_capture, request)
        try:
            return future.result(timeout=self.capture_timeout)
        except TimeoutError:
            future.cancel()
            return WorkerResult(ok=False, error="capture timeout")

    def execute_apply_schema(self, request: ApplySchemaRequest) -> WorkerResult:
        future = self.executor.submit(_execute_apply_schema, request)
        try:
            return future.result(timeout=self.apply_schema_timeout)
        except TimeoutError:
            future.cancel()
            return WorkerResult(ok=False, error="apply_schema timeout")
