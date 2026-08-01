from __future__ import annotations

from dataclasses import asdict
import json
import multiprocessing
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from urllib.parse import unquote, urlsplit

from webarchiver.application.plan_process import terminate_process_group
from webarchiver.db.session import SessionLocal
from webarchiver.settings import get_settings
from webarchiver.worker.contracts import (
    ApplySchemaRequest,
    CaptureRequest,
    TrialCaptureRequest,
    WorkerExecutionOutcomeUnknown,
    WorkerResult,
)
from webarchiver.worker.resource_limits import MEMORY_LIMIT_ENV, worker_memory_limit_log
from webarchiver.worker.runtime import run_apply_schema, run_capture
from webarchiver.worker.trial_subprocess import RESULT_OUTPUT_LIMIT_CHARS, RESULT_PATH_ENV


def _execute_capture(request: CaptureRequest) -> WorkerResult:
    db = SessionLocal()
    try:
        from webarchiver.application.runtime_settings import apply_runtime_overrides

        apply_runtime_overrides(db, activate_restart_required=True)
        memory_log = worker_memory_limit_log("capture", "spawn_process", get_settings().worker_memory_limit_mb)
        return _with_logs(run_capture(db, request), prefix=[memory_log])
    finally:
        db.close()


def _execute_apply_schema(request: ApplySchemaRequest) -> WorkerResult:
    db = SessionLocal()
    try:
        from webarchiver.application.runtime_settings import apply_runtime_overrides

        apply_runtime_overrides(db, activate_restart_required=True)
        memory_log = worker_memory_limit_log("apply_schema", "spawn_process", get_settings().worker_memory_limit_mb)
        return _with_logs(run_apply_schema(db, request), prefix=[memory_log])
    finally:
        db.close()


def _execute_worker_process(connection, operation: str, request: object) -> None:
    """Execute one operation in its own session and send exactly one result."""

    try:
        if os.name == "posix":
            os.setsid()
        execute = {
            "capture": _execute_capture,
            "apply_schema": _execute_apply_schema,
        }[operation]
        _send_worker_result(connection, execute(request))
    finally:
        connection.close()


TRIAL_RESULT_PREFIX = "WEBARCHIVER_WORKER_RESULT\t"
TRIAL_DATABASE_URL_REDACTION = "[REDACTED_TRIAL_DATABASE_URL]"
TRIAL_CAPTURE_WORKER_FAILED = "trial capture worker failed"
TRIAL_WORKER_OUTPUT_LIMIT_CHARS = 65536
TRIAL_WORKER_REAP_TIMEOUT_SECONDS = 1.0
WORKER_RESULT_LIMIT_BYTES = 65536
TRIAL_SUBPROCESS_ENV_ALLOWLIST = {
    "PYTHONPATH",
    "PATH",
    "VIRTUAL_ENV",
    "PYTHONHOME",
    "PYTHONNOUSERSITE",
    "LANG",
    "LC_ALL",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
}


def _worker_log(stage: str, event: str, worker: str, **fields: object) -> dict[str, object]:
    log: dict[str, object] = {"stage": stage, "event": event, "worker": worker}
    log.update(fields)
    return log


def _with_logs(
    result: WorkerResult,
    *,
    prefix: list[dict[str, object]],
    suffix: list[dict[str, object]] | None = None,
) -> WorkerResult:
    return WorkerResult(
        ok=result.ok,
        payload=result.payload,
        error=result.error,
        logs=prefix + list(result.logs) + (suffix or []),
    )


def _coerce_worker_logs(value: object) -> list[dict[str, object]] | None:
    if value is None:
        return []
    if not isinstance(value, list):
        return None
    logs: list[dict[str, object]] = []
    for entry in value:
        if not isinstance(entry, dict):
            return None
        if any(not isinstance(key, str) for key in entry):
            return None
        logs.append(dict(entry))
    return logs


def _valid_worker_result(value: object) -> bool:
    return (
        isinstance(value, WorkerResult)
        and isinstance(value.ok, bool)
        and (value.payload is None or isinstance(value.payload, dict))
        and (value.error is None or isinstance(value.error, str))
        and _coerce_worker_logs(value.logs) is not None
    )


def _send_worker_result(connection, result: WorkerResult) -> None:
    if not _valid_worker_result(result):
        raise ValueError("worker returned an invalid result")
    payload = json.dumps(
        asdict(result),
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    if len(payload) > WORKER_RESULT_LIMIT_BYTES:
        raise ValueError("worker result exceeded output limit")
    connection.send_bytes(payload)


def _receive_worker_result(connection) -> WorkerResult:
    payload = json.loads(
        connection.recv_bytes(maxlength=WORKER_RESULT_LIMIT_BYTES).decode("utf-8")
    )
    if not isinstance(payload, dict) or set(payload) != {"ok", "payload", "error", "logs"}:
        raise ValueError("worker returned an invalid result envelope")
    logs = _coerce_worker_logs(payload["logs"])
    result = WorkerResult(
        ok=payload["ok"],
        payload=payload["payload"],
        error=payload["error"],
        logs=logs if logs is not None else payload["logs"],
    )
    if not _valid_worker_result(result):
        raise ValueError("worker returned an invalid result")
    return result


def _trial_subprocess_env(
    trial_database_url: str,
    result_path: str | None = None,
    memory_limit_mb: int | None = None,
) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key in TRIAL_SUBPROCESS_ENV_ALLOWLIST}
    env["WEBARCHIVER_DATABASE_URL"] = trial_database_url
    if result_path is not None:
        env[RESULT_PATH_ENV] = result_path
    if memory_limit_mb is not None:
        env[MEMORY_LIMIT_ENV] = str(memory_limit_mb)
    return env


def _parse_trial_worker_result(stdout: str) -> WorkerResult:
    for line in reversed(stdout.splitlines()):
        if line.startswith(TRIAL_RESULT_PREFIX):
            raw_payload = line[len(TRIAL_RESULT_PREFIX):]
            result = json.loads(raw_payload)
            if not isinstance(result, dict):
                return WorkerResult(ok=False, error="trial capture worker returned invalid result")
            if not {"ok", "payload", "error"}.issubset(result) or not set(result).issubset(
                {"ok", "payload", "error", "logs"}
            ):
                return WorkerResult(ok=False, error="trial capture worker returned invalid result")
            if not isinstance(result.get("ok"), bool):
                return WorkerResult(ok=False, error="trial capture worker returned invalid ok value")
            if result.get("error") is not None and not isinstance(result.get("error"), str):
                return WorkerResult(ok=False, error="trial capture worker returned invalid result")
            if result.get("payload") is not None and not isinstance(result.get("payload"), dict):
                return WorkerResult(ok=False, error="trial capture worker returned invalid result")
            logs = _coerce_worker_logs(result.get("logs"))
            if logs is None:
                return WorkerResult(ok=False, error="trial capture worker returned invalid result")
            return WorkerResult(
                ok=result["ok"],
                payload=result.get("payload"),
                error=result.get("error"),
                logs=logs,
            )
    return WorkerResult(ok=False, error="trial capture worker returned no result")


def _format_limited_output(output: str, truncated: bool) -> str:
    if not truncated:
        return output
    return output + ("\n... [truncated]" if not output.endswith("\n") else "... [truncated]")


def _limit_redacted_trial_worker_output(output: str, truncated: bool, limit: int = TRIAL_WORKER_OUTPUT_LIMIT_CHARS) -> str:
    if len(output) <= limit:
        return _format_limited_output(output, truncated)
    limited_output = output[:limit]
    redaction_start = output.find(TRIAL_DATABASE_URL_REDACTION)
    redaction_end = redaction_start + len(TRIAL_DATABASE_URL_REDACTION)
    if redaction_start != -1 and redaction_start < limit < redaction_end:
        prefix_limit = max(0, limit - len(TRIAL_DATABASE_URL_REDACTION))
        limited_output = output[:prefix_limit] + TRIAL_DATABASE_URL_REDACTION
    return _format_limited_output(limited_output, True)


def _coerce_trial_worker_stderr_bytes(output: bytes | str) -> bytes:
    if isinstance(output, bytes):
        return output
    return output.encode("utf-8", errors="replace")


def _trial_database_url_redaction_fragments(trial_database_url: str) -> set[bytes]:
    fragments: set[bytes] = set()

    def add_fragment(value: str | None) -> None:
        if value:
            fragments.add(value.encode("utf-8", errors="replace"))

    def add_credential_fragments(value: str | None, *, include_substrings: bool = False) -> None:
        if not value:
            return
        decoded_value = unquote(value)
        add_fragment(value)
        add_fragment(decoded_value)
        min_credential_fragment_length = 4
        if include_substrings:
            for candidate in (value, decoded_value):
                candidate_bytes = candidate.encode("utf-8", errors="replace")
                for start in range(len(candidate_bytes)):
                    for end in range(start + min_credential_fragment_length, len(candidate_bytes) + 1):
                        fragments.add(candidate_bytes[start:end])
        for candidate in (value, decoded_value):
            for part in candidate.replace("@", ":").split(":"):
                if len(part) >= min_credential_fragment_length:
                    add_fragment(part)

    def add_substrings(value: str) -> None:
        value_bytes = value.encode("utf-8", errors="replace")
        min_fragment_length = len("trial:secret")
        for start in range(len(value_bytes)):
            for end in range(start + min_fragment_length, len(value_bytes) + 1):
                fragments.add(value_bytes[start:end])

    split_url = urlsplit(trial_database_url)
    add_fragment(trial_database_url)
    decoded_trial_database_url = unquote(trial_database_url)
    add_fragment(decoded_trial_database_url)
    add_fragment(split_url.netloc)
    add_fragment(unquote(split_url.netloc))
    if split_url.netloc:
        scheme_stripped = split_url.netloc + split_url.path
        if split_url.query:
            scheme_stripped += f"?{split_url.query}"
        if split_url.fragment:
            scheme_stripped += f"#{split_url.fragment}"
        add_fragment(scheme_stripped)
        add_fragment(unquote(scheme_stripped))
    if split_url.password:
        add_credential_fragments(split_url.password, include_substrings=True)
    if split_url.username and split_url.password:
        userinfo = f"{split_url.username}:{split_url.password}"
        add_credential_fragments(userinfo)

    add_substrings(trial_database_url)
    add_substrings(decoded_trial_database_url)
    return fragments


def _redact_trial_database_url_bytes(output: bytes, trial_database_url: str) -> bytes:
    redaction_bytes = TRIAL_DATABASE_URL_REDACTION.encode("ascii")
    redacted_output = output
    for fragment in sorted(_trial_database_url_redaction_fragments(trial_database_url), key=len, reverse=True):
        redacted_output = redacted_output.replace(fragment, redaction_bytes)
    return redacted_output


def _redact_trial_database_url(value: str | None, trial_database_url: str) -> str | None:
    if value is None:
        return None
    return _redact_trial_database_url_bytes(value.encode("utf-8", errors="replace"), trial_database_url).decode(
        "utf-8",
        errors="replace",
    )


def _read_trial_worker_stderr(stderr_file, trial_database_url: str) -> str:
    stderr_file.flush()
    stderr_file.seek(0)
    raw_limit = TRIAL_WORKER_OUTPUT_LIMIT_CHARS + len(trial_database_url)
    output = _coerce_trial_worker_stderr_bytes(stderr_file.read(raw_limit + 1))
    raw_truncated = len(output) > raw_limit
    output_to_redact = output[:raw_limit]
    truncated = raw_truncated or len(output_to_redact) > TRIAL_WORKER_OUTPUT_LIMIT_CHARS
    redacted_output = _redact_trial_database_url_bytes(output_to_redact, trial_database_url)
    stderr_text = redacted_output.decode("utf-8", errors="replace")
    return _limit_redacted_trial_worker_output(stderr_text, truncated)


def _read_trial_worker_result_file(result_path: str) -> WorkerResult:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    result_fd = os.open(result_path, flags)
    try:
        result_stat = os.fstat(result_fd)
        if not stat.S_ISREG(result_stat.st_mode):
            return WorkerResult(ok=False, error="trial capture worker returned invalid result")
        if result_stat.st_size > RESULT_OUTPUT_LIMIT_CHARS + 1:
            return WorkerResult(ok=False, error="trial capture worker result exceeded output limit")
        with os.fdopen(result_fd, encoding="utf-8") as result_file:
            result_fd = -1
            result_text = result_file.read(RESULT_OUTPUT_LIMIT_CHARS + 1)
    finally:
        if result_fd >= 0:
            os.close(result_fd)
    if len(result_text) > RESULT_OUTPUT_LIMIT_CHARS and not result_text.endswith("\n"):
        return WorkerResult(ok=False, error="trial capture worker result exceeded output limit")
    result_line = result_text[:-1] if result_text.endswith("\n") else result_text
    if "\n" in result_line or not result_line.startswith(TRIAL_RESULT_PREFIX):
        return WorkerResult(ok=False, error="trial capture worker returned invalid result")
    return _parse_trial_worker_result(result_line)


def _kill_trial_process(process) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        try:
            process.kill()
        except OSError:
            pass


def _reap_trial_process(process) -> None:
    try:
        process.communicate(timeout=TRIAL_WORKER_REAP_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            process.wait(timeout=TRIAL_WORKER_REAP_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            pass
    except OSError:
        try:
            process.wait(timeout=TRIAL_WORKER_REAP_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            pass


class _RunningWorkerProcess:
    """Serialize termination attempts for one active child."""

    def __init__(self, process, *, grace_seconds: float) -> None:
        self.process = process
        self.grace_seconds = float(grace_seconds)
        self._lock = threading.Lock()
        self._closed = False

    def terminate(self) -> bool:
        with self._lock:
            if self._closed:
                return True
            if self.process.pid is None:
                return True
            return terminate_process_group(
                self.process,
                grace_seconds=self.grace_seconds,
            )

    def reaped(self) -> bool:
        with self._lock:
            if self._closed:
                return True
            if self.process.pid is None:
                return True
            self.process.join(timeout=0)
            return not self.process.is_alive()

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self.process.close()
                self._closed = True


class WorkerExecutionService:
    """Run each trusted worker request in a bounded, killable spawn child."""

    def __init__(
        self,
        *,
        process_target: Callable[[object, str, object], None] = _execute_worker_process,
    ) -> None:
        settings = get_settings()
        self.capture_timeout = float(settings.worker_capture_timeout_seconds)
        self.apply_schema_timeout = float(settings.worker_apply_schema_timeout_seconds)
        self.memory_limit_mb = int(settings.worker_memory_limit_mb)
        self.terminate_grace_seconds = float(settings.worker_terminate_grace_seconds)
        self._context = multiprocessing.get_context("spawn")
        self._process_target = process_target
        self._slots = threading.BoundedSemaphore(int(settings.worker_max_processes))
        self._state_lock = threading.Lock()
        self._active: set[_RunningWorkerProcess] = set()
        self._closed = False

    def __enter__(self) -> "WorkerExecutionService":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.shutdown()

    def shutdown(self) -> None:
        with self._state_lock:
            self._closed = True
            active = tuple(self._active)
        for running in active:
            if running.terminate():
                self._retire(running)

    def execute_capture(self, request: CaptureRequest) -> WorkerResult:
        return self._execute(
            "capture",
            request,
            timeout=float(get_settings().worker_capture_timeout_seconds),
        )

    def execute_apply_schema(self, request: ApplySchemaRequest) -> WorkerResult:
        return self._execute("apply_schema", request, timeout=self.apply_schema_timeout)

    def _execute(
        self,
        operation: str,
        request: CaptureRequest | ApplySchemaRequest,
        *,
        timeout: float,
    ) -> WorkerResult:
        deadline = time.monotonic() + timeout
        logs = [
            _worker_log(
                operation,
                "worker_submitted",
                "spawn_process",
                timeout_seconds=timeout,
            )
        ]
        if not self._slots.acquire(timeout=max(0.0, deadline - time.monotonic())):
            self._raise_outcome_unknown(
                operation,
                "capacity wait timed out before execution",
                logs,
                event="worker_capacity_timeout",
            )

        receive_connection = send_connection = None
        running: _RunningWorkerProcess | None = None
        registered = False
        try:
            with self._state_lock:
                if self._closed:
                    raise RuntimeError("worker execution service is shut down")
                receive_connection, send_connection = self._context.Pipe(duplex=False)
                process = self._context.Process(
                    target=self._process_target,
                    args=(send_connection, operation, request),
                )
                running = _RunningWorkerProcess(
                    process,
                    grace_seconds=self.terminate_grace_seconds,
                )
                self._active.add(running)
                registered = True
                try:
                    process.start()
                except BaseException as exc:
                    terminated = running.terminate()
                    self._raise_outcome_unknown(
                        operation,
                        f"worker failed to start ({type(exc).__name__})",
                        logs,
                        event="worker_start_failed",
                        error_kind=type(exc).__name__,
                        terminated=terminated,
                    )
            send_connection.close()
            send_connection = None

            remaining = max(0.0, deadline - time.monotonic())
            try:
                result_ready = receive_connection.poll(remaining)
            except Exception as exc:
                terminated = running.terminate()
                self._raise_outcome_unknown(
                    operation,
                    f"worker result channel failed ({type(exc).__name__})",
                    logs,
                    event="worker_result_channel_failed",
                    error_kind=type(exc).__name__,
                    terminated=terminated,
                )
            if not result_ready:
                terminated = running.terminate()
                self._raise_outcome_unknown(
                    operation,
                    "execution timed out after possible durable side effects",
                    logs,
                    event="worker_timeout",
                    timeout_seconds=timeout,
                    terminated=terminated,
                )
            try:
                result = _receive_worker_result(receive_connection)
            except Exception as exc:
                terminated = running.terminate()
                self._raise_outcome_unknown(
                    operation,
                    f"worker exited without a complete result ({type(exc).__name__})",
                    logs,
                    event="worker_result_missing",
                    error_kind=type(exc).__name__,
                    terminated=terminated,
                )
            if not _valid_worker_result(result):
                terminated = running.terminate()
                self._raise_outcome_unknown(
                    operation,
                    "worker returned an invalid result",
                    logs,
                    event="worker_result_invalid",
                    terminated=terminated,
                )

            process.join(timeout=1.0)
            terminated = not process.is_alive() or running.terminate()
            if not terminated or not running.reaped():
                self._raise_outcome_unknown(
                    operation,
                    "worker result arrived but the child could not be reaped",
                    logs,
                    event="worker_reap_failed",
                    terminated=terminated,
                )
            return _with_logs(
                result,
                prefix=logs,
                suffix=[
                    _worker_log(
                        operation,
                        "worker_completed",
                        "spawn_process",
                        ok=result.ok,
                    )
                ],
            )
        except Exception:
            raise
        except BaseException as failure:
            try:
                if registered and running is not None:
                    running.terminate()
            except BaseException as termination_failure:
                raise BaseExceptionGroup(
                    "worker execution interruption and child termination both failed",
                    [failure, termination_failure],
                ) from None
            raise
        finally:
            if send_connection is not None:
                send_connection.close()
            if receive_connection is not None:
                receive_connection.close()
            if registered and running is not None:
                self._retire(running)
            else:
                self._slots.release()

    def _retire(self, running: _RunningWorkerProcess) -> bool:
        with self._state_lock:
            if running not in self._active:
                return True
            if not running.reaped():
                return False
            self._active.remove(running)
            try:
                running.close()
            except Exception:
                pass
            finally:
                self._slots.release()
        return True

    @staticmethod
    def _raise_outcome_unknown(
        operation: str,
        reason: str,
        logs: list[dict[str, object]],
        *,
        event: str,
        **fields: object,
    ) -> None:
        raise WorkerExecutionOutcomeUnknown(
            operation,
            reason,
            logs=logs + [_worker_log(operation, event, "spawn_process", **fields)],
        )

    def execute_trial_capture(self, request: TrialCaptureRequest) -> WorkerResult:
        try:
            request_input = json.dumps(asdict(request))
        except TypeError as exc:
            error = f"trial capture request is not JSON serializable: {exc}"
            return WorkerResult(
                ok=False,
                error=_redact_trial_database_url(error, request.trial_database_url),
                logs=[
                    _worker_log(
                        "trial_capture",
                        "worker_request_serialization_failed",
                        "subprocess",
                        error_kind=type(exc).__name__,
                    )
                ],
            )
        result_path = ""
        logs: list[dict[str, object]] = []
        try:
            with tempfile.NamedTemporaryFile(mode="w+t", encoding="utf-8", delete=False) as result_file:
                result_path = result_file.name
            with tempfile.TemporaryFile(mode="w+b") as stderr_file:
                try:
                    process = subprocess.Popen(
                        [sys.executable, "-m", "webarchiver.worker.trial_subprocess"],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=stderr_file,
                        text=True,
                        env=_trial_subprocess_env(
                            request.trial_database_url,
                            result_path=result_path,
                            memory_limit_mb=self.memory_limit_mb,
                        ),
                        start_new_session=True,
                    )
                except Exception as exc:
                    error = f"trial capture worker failed to start: {exc}"
                    return WorkerResult(
                        ok=False,
                        error=_redact_trial_database_url(error, request.trial_database_url),
                        logs=[
                            _worker_log(
                                "trial_capture",
                                "worker_start_failed",
                                "subprocess",
                                error_kind=type(exc).__name__,
                            )
                        ],
                    )
                logs.append(
                    _worker_log(
                        "trial_capture",
                        "worker_started",
                        "subprocess",
                        timeout_seconds=self.capture_timeout,
                    )
                )
                try:
                    process.communicate(input=request_input, timeout=self.capture_timeout)
                except OSError as exc:
                    _kill_trial_process(process)
                    _reap_trial_process(process)
                    error = f"trial capture worker stdin failed: {exc}"
                    return WorkerResult(
                        ok=False,
                        error=_redact_trial_database_url(error, request.trial_database_url),
                        logs=logs
                        + [
                            _worker_log(
                                "trial_capture",
                                "worker_stdin_failed",
                                "subprocess",
                                error_kind=type(exc).__name__,
                                kill_requested=True,
                            )
                        ],
                    )
                except subprocess.TimeoutExpired:
                    _kill_trial_process(process)
                    _reap_trial_process(process)
                    return WorkerResult(
                        ok=False,
                        error="trial capture timeout",
                        logs=logs
                        + [
                            _worker_log(
                                "trial_capture",
                                "worker_timeout",
                                "subprocess",
                                timeout_seconds=self.capture_timeout,
                                kill_requested=True,
                            )
                        ],
                    )
                stderr_text = _read_trial_worker_stderr(stderr_file, request.trial_database_url)
                returncode = process.returncode
                if returncode != 0:
                    return WorkerResult(
                        ok=False,
                        error=TRIAL_CAPTURE_WORKER_FAILED,
                        logs=logs
                        + [
                            _worker_log(
                                "trial_capture",
                                "worker_failed",
                                "subprocess",
                                returncode=returncode,
                                stderr_present=bool(stderr_text),
                            )
                        ],
                    )
                try:
                    result = _read_trial_worker_result_file(result_path)
                except Exception as exc:
                    error = f"trial capture worker returned invalid result: {exc}"
                    return WorkerResult(
                        ok=False,
                        error=_redact_trial_database_url(error, request.trial_database_url),
                        logs=logs
                        + [
                            _worker_log(
                                "trial_capture",
                                "worker_result_invalid",
                                "subprocess",
                                error_kind=type(exc).__name__,
                            )
                        ],
                    )
                if not result.ok:
                    return WorkerResult(
                        ok=False,
                        error=TRIAL_CAPTURE_WORKER_FAILED,
                        logs=logs
                        + list(result.logs)
                        + [
                            _worker_log(
                                "trial_capture",
                                "worker_completed",
                                "subprocess",
                                returncode=returncode,
                                ok=False,
                            )
                        ],
                    )
                return WorkerResult(
                    ok=True,
                    payload={},
                    error=None,
                    logs=logs
                    + list(result.logs)
                    + [
                        _worker_log(
                            "trial_capture",
                            "worker_completed",
                            "subprocess",
                            returncode=returncode,
                            ok=True,
                        )
                    ],
                )
        finally:
            if result_path:
                try:
                    os.unlink(result_path)
                except OSError:
                    pass
