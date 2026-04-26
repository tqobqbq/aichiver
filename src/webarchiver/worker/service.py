from __future__ import annotations

from dataclasses import asdict
import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor, TimeoutError

from webarchiver.db.session import SessionLocal
from webarchiver.settings import get_settings
from webarchiver.worker.contracts import ApplySchemaRequest, CaptureRequest, TrialCaptureRequest, WorkerResult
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


TRIAL_RESULT_PREFIX = "WEBARCHIVER_WORKER_RESULT\t"
TRIAL_DATABASE_URL_REDACTION = "[REDACTED_TRIAL_DATABASE_URL]"
TRIAL_WORKER_OUTPUT_LIMIT_CHARS = 65536


def _trial_subprocess_env(trial_database_url: str) -> dict[str, str]:
    env = os.environ.copy()
    env["WEBARCHIVER_DATABASE_URL"] = trial_database_url
    return env


def _parse_trial_worker_result(stdout: str) -> WorkerResult:
    for line in reversed(stdout.splitlines()):
        if line.startswith(TRIAL_RESULT_PREFIX):
            raw_payload = line[len(TRIAL_RESULT_PREFIX):]
            payload = json.loads(raw_payload)
            return WorkerResult(
                ok=bool(payload.get("ok")),
                payload=payload.get("payload"),
                error=payload.get("error"),
            )
    return WorkerResult(ok=False, error="trial capture worker returned no result")


def _redact_trial_database_url(value: str | None, trial_database_url: str) -> str | None:
    if value is None:
        return None
    return value.replace(trial_database_url, TRIAL_DATABASE_URL_REDACTION)


def _read_limited_trial_worker_output(output_file) -> str:
    output_file.flush()
    output_file.seek(0)
    output = output_file.read(TRIAL_WORKER_OUTPUT_LIMIT_CHARS)
    if len(output) >= TRIAL_WORKER_OUTPUT_LIMIT_CHARS:
        output += "\n... [truncated]" if not output.endswith("\n") else "... [truncated]"
    return output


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

    def execute_trial_capture(self, request: TrialCaptureRequest) -> WorkerResult:
        try:
            request_input = json.dumps(asdict(request))
        except TypeError as exc:
            error = f"trial capture request is not JSON serializable: {exc}"
            return WorkerResult(ok=False, error=_redact_trial_database_url(error, request.trial_database_url))
        stdout_text = ""
        stderr_text = ""
        try:
            with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as stdout_file, tempfile.TemporaryFile(
                mode="w+t", encoding="utf-8"
            ) as stderr_file:
                completed = subprocess.run(
                    [sys.executable, "-m", "webarchiver.worker.trial_subprocess"],
                    input=request_input,
                    text=True,
                    stdout=stdout_file,
                    stderr=stderr_file,
                    timeout=self.capture_timeout,
                    env=_trial_subprocess_env(request.trial_database_url),
                    check=False,
                )
                stdout_text = _read_limited_trial_worker_output(stdout_file)
                stderr_text = _read_limited_trial_worker_output(stderr_file)
        except subprocess.TimeoutExpired:
            return WorkerResult(ok=False, error="trial capture timeout")
        if completed.returncode != 0:
            error = stderr_text.strip() or f"trial capture worker exited with code {completed.returncode}"
            return WorkerResult(ok=False, error=_redact_trial_database_url(error, request.trial_database_url))
        try:
            result = _parse_trial_worker_result(stdout_text)
        except Exception as exc:
            error = f"trial capture worker returned invalid result: {exc}"
            return WorkerResult(ok=False, error=_redact_trial_database_url(error, request.trial_database_url))
        return WorkerResult(
            ok=result.ok,
            payload=result.payload,
            error=_redact_trial_database_url(result.error, request.trial_database_url),
        )
