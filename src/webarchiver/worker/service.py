from __future__ import annotations

from dataclasses import asdict
import json
import multiprocessing
import os
import signal
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ProcessPoolExecutor, TimeoutError

from webarchiver.db.session import SessionLocal
from webarchiver.settings import get_settings
from webarchiver.worker.contracts import ApplySchemaRequest, CaptureRequest, TrialCaptureRequest, WorkerResult
from webarchiver.worker.runtime import run_apply_schema, run_capture
from webarchiver.worker.trial_subprocess import RESULT_OUTPUT_LIMIT_CHARS, RESULT_PATH_ENV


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


def _trial_subprocess_env(trial_database_url: str, result_path: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["WEBARCHIVER_DATABASE_URL"] = trial_database_url
    if result_path is not None:
        env[RESULT_PATH_ENV] = result_path
    return env


def _parse_trial_worker_result(stdout: str) -> WorkerResult:
    for line in reversed(stdout.splitlines()):
        if line.startswith(TRIAL_RESULT_PREFIX):
            raw_payload = line[len(TRIAL_RESULT_PREFIX):]
            result = json.loads(raw_payload)
            if not isinstance(result, dict):
                return WorkerResult(ok=False, error="trial capture worker returned invalid result")
            if not isinstance(result.get("ok"), bool):
                return WorkerResult(ok=False, error="trial capture worker returned invalid ok value")
            if result.get("error") is not None and not isinstance(result.get("error"), str):
                return WorkerResult(ok=False, error="trial capture worker returned invalid result")
            if result.get("payload") is not None and not isinstance(result.get("payload"), dict):
                return WorkerResult(ok=False, error="trial capture worker returned invalid result")
            return WorkerResult(
                ok=result["ok"],
                payload=result.get("payload"),
                error=result.get("error"),
            )
    return WorkerResult(ok=False, error="trial capture worker returned no result")


def _redact_trial_database_url(value: str | None, trial_database_url: str) -> str | None:
    if value is None:
        return None
    return value.replace(trial_database_url, TRIAL_DATABASE_URL_REDACTION)


def _read_limited_text_stream(stream, limit: int = TRIAL_WORKER_OUTPUT_LIMIT_CHARS) -> tuple[str, bool]:
    chunks: list[str] = []
    remaining = limit
    truncated = False
    while True:
        chunk = stream.read(4096)
        if not chunk:
            break
        capacity = remaining
        if remaining > 0:
            chunks.append(chunk[:remaining])
            remaining -= len(chunk[:remaining])
        if len(chunk) >= capacity:
            truncated = True
        elif remaining <= 0:
            truncated = True
    return "".join(chunks), truncated


def _format_limited_output(output: str, truncated: bool) -> str:
    if not truncated:
        return output
    return output + ("\n... [truncated]" if not output.endswith("\n") else "... [truncated]")


def _read_trial_worker_result_file(result_path: str) -> WorkerResult:
    with open(result_path, encoding="utf-8") as result_file:
        result_text = result_file.read(RESULT_OUTPUT_LIMIT_CHARS)
    return _parse_trial_worker_result(result_text)


def _kill_trial_process(process) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except Exception:
        process.kill()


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
        result_path = ""
        try:
            with tempfile.NamedTemporaryFile(mode="w+t", encoding="utf-8", delete=False) as result_file:
                result_path = result_file.name
            try:
                process = subprocess.Popen(
                    [sys.executable, "-m", "webarchiver.worker.trial_subprocess"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=_trial_subprocess_env(request.trial_database_url, result_path=result_path),
                    start_new_session=True,
                )
            except Exception as exc:
                error = f"trial capture worker failed to start: {exc}"
                return WorkerResult(ok=False, error=_redact_trial_database_url(error, request.trial_database_url))
            stderr_chunks: list[str] = []
            stderr_truncated = False

            def drain_stderr() -> None:
                nonlocal stderr_truncated
                if process.stderr is None:
                    return
                captured, truncated = _read_limited_text_stream(process.stderr)
                stderr_chunks.append(captured)
                stderr_truncated = truncated

            stderr_thread = threading.Thread(target=drain_stderr, daemon=True)
            stderr_thread.start()
            try:
                if process.stdin is not None:
                    process.stdin.write(request_input)
                    process.stdin.close()
            except OSError as exc:
                _kill_trial_process(process)
                process.wait()
                stderr_thread.join(timeout=1.0)
                error = f"trial capture worker stdin failed: {exc}"
                return WorkerResult(ok=False, error=_redact_trial_database_url(error, request.trial_database_url))
            try:
                returncode = process.wait(timeout=self.capture_timeout)
            except subprocess.TimeoutExpired:
                _kill_trial_process(process)
                process.wait()
                stderr_thread.join(timeout=1.0)
                return WorkerResult(ok=False, error="trial capture timeout")
            stderr_thread.join()
            stderr_text = _format_limited_output("".join(stderr_chunks), stderr_truncated)
            if returncode != 0:
                error = stderr_text.strip() or f"trial capture worker exited with code {returncode}"
                return WorkerResult(ok=False, error=_redact_trial_database_url(error, request.trial_database_url))
            try:
                result = _read_trial_worker_result_file(result_path)
            except Exception as exc:
                error = f"trial capture worker returned invalid result: {exc}"
                return WorkerResult(ok=False, error=_redact_trial_database_url(error, request.trial_database_url))
            return WorkerResult(
                ok=result.ok,
                payload=result.payload,
                error=_redact_trial_database_url(result.error, request.trial_database_url),
            )
        finally:
            if result_path:
                try:
                    os.unlink(result_path)
                except OSError:
                    pass
