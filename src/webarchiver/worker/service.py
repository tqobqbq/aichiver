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
from concurrent.futures import ProcessPoolExecutor, TimeoutError
from urllib.parse import unquote, urlsplit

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
TRIAL_WORKER_REAP_TIMEOUT_SECONDS = 1.0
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


def _trial_subprocess_env(trial_database_url: str, result_path: str | None = None) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key in TRIAL_SUBPROCESS_ENV_ALLOWLIST}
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
            if set(result) != {"ok", "payload", "error"}:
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


def _sanitize_trial_worker_result_value(value: object, trial_database_url: str) -> object:
    if isinstance(value, str):
        return _redact_trial_database_url(value, trial_database_url)
    if isinstance(value, list):
        return [_sanitize_trial_worker_result_value(item, trial_database_url) for item in value]
    if isinstance(value, dict):
        return {
            _sanitize_trial_worker_result_value(key, trial_database_url): _sanitize_trial_worker_result_value(
                item,
                trial_database_url,
            )
            for key, item in value.items()
        }
    return value


def _sanitize_trial_worker_payload(payload: dict[str, object] | None, trial_database_url: str) -> dict[str, object] | None:
    if payload is None:
        return None
    sanitized = _sanitize_trial_worker_result_value(payload, trial_database_url)
    return sanitized if isinstance(sanitized, dict) else None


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
            with tempfile.TemporaryFile(mode="w+b") as stderr_file:
                try:
                    process = subprocess.Popen(
                        [sys.executable, "-m", "webarchiver.worker.trial_subprocess"],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=stderr_file,
                        text=True,
                        env=_trial_subprocess_env(request.trial_database_url, result_path=result_path),
                        start_new_session=True,
                    )
                except Exception as exc:
                    error = f"trial capture worker failed to start: {exc}"
                    return WorkerResult(ok=False, error=_redact_trial_database_url(error, request.trial_database_url))
                try:
                    process.communicate(input=request_input, timeout=self.capture_timeout)
                except OSError as exc:
                    _kill_trial_process(process)
                    _reap_trial_process(process)
                    error = f"trial capture worker stdin failed: {exc}"
                    return WorkerResult(ok=False, error=_redact_trial_database_url(error, request.trial_database_url))
                except subprocess.TimeoutExpired:
                    _kill_trial_process(process)
                    _reap_trial_process(process)
                    return WorkerResult(ok=False, error="trial capture timeout")
                stderr_text = _read_trial_worker_stderr(stderr_file, request.trial_database_url)
                returncode = process.returncode
                if returncode != 0:
                    error = stderr_text.strip() or f"trial capture worker exited with code {returncode}"
                    return WorkerResult(ok=False, error=error)
                try:
                    result = _read_trial_worker_result_file(result_path)
                except Exception as exc:
                    error = f"trial capture worker returned invalid result: {exc}"
                    return WorkerResult(ok=False, error=_redact_trial_database_url(error, request.trial_database_url))
                return WorkerResult(
                    ok=result.ok,
                    payload=_sanitize_trial_worker_payload(result.payload, request.trial_database_url),
                    error=_redact_trial_database_url(result.error, request.trial_database_url),
                )
        finally:
            if result_path:
                try:
                    os.unlink(result_path)
                except OSError:
                    pass
