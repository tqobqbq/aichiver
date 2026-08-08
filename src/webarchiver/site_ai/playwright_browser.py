"""Cgroup-bounded Playwright transport for production invocation helpers."""

from __future__ import annotations

from collections.abc import Mapping
import base64
import ctypes
import importlib
import json
import logging
import math
import multiprocessing
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
import os
from pathlib import Path
import resource
import signal
import sys
from threading import Lock
import time
from typing import Any
from uuid import uuid4

from webarchiver.site_ai.db_broker_resources import (
    BrokerProcessResourceController,
    BrokerProcessResourceLease,
    BrokerResourceError,
)
from webarchiver.site_ai.helper_rpc import (
    HelperBackendTerminationUnknown,
    HelperCallError,
)
from webarchiver.site_ai.platform_helpers import FetchResult

_PR_SET_PDEATHSIG = 1
_LOGGER = logging.getLogger(__name__)


class PlaywrightBrowserFactory:
    """Build one invocation-scoped browser transport from frozen limits."""

    def __init__(
        self,
        *,
        bubblewrap: str | Path,
        cleanup_seconds: float,
    ) -> None:
        self._bubblewrap = _executable_path(bubblewrap, "bubblewrap")
        self._cleanup_seconds = _positive_number(
            cleanup_seconds,
            "browser cleanup_seconds",
        )

    def __call__(
        self,
        limits: Mapping[str, object],
        *,
        resource_controller: BrokerProcessResourceController,
    ) -> PlaywrightBrowserTransport:
        if not isinstance(limits, Mapping):
            raise TypeError("browser limits must be a mapping")
        if not callable(getattr(resource_controller, "create", None)):
            raise TypeError("browser resource controller requires create()")
        return PlaywrightBrowserTransport(
            resource_controller=resource_controller,
            memory_bytes=_positive_int(limits.get("memory_bytes"), "memory_bytes"),
            pids=_positive_int(limits.get("pids"), "pids"),
            scratch_bytes=_positive_int(
                limits.get("scratch_bytes"),
                "scratch_bytes",
            ),
            bubblewrap=self._bubblewrap,
            cleanup_seconds=self._cleanup_seconds,
        )


class PlaywrightBrowserTransport:
    """Spawn one disposable Playwright worker for each browser fetch."""

    def __init__(
        self,
        *,
        resource_controller: BrokerProcessResourceController,
        memory_bytes: int,
        pids: int,
        scratch_bytes: int,
        bubblewrap: Path,
        cleanup_seconds: float,
    ) -> None:
        self._resource_controller = resource_controller
        resource_group = getattr(resource_controller, "group", None)
        if not callable(getattr(resource_group, "reserve_browser_scratch", None)):
            raise TypeError("browser requires an invocation resource group")
        self._resource_group = resource_group
        self._memory_bytes = _positive_int(memory_bytes, "memory_bytes")
        self._pids = _positive_int(pids, "pids")
        self._scratch_bytes = _positive_int(scratch_bytes, "scratch_bytes")
        self._bubblewrap = _executable_path(bubblewrap, "bubblewrap")
        self._cleanup_seconds = _positive_number(
            cleanup_seconds,
            "browser cleanup_seconds",
        )
        self._backend_id = f"playwright-{uuid4().hex}"
        self._lock = Lock()
        self._active: _BrowserRun | None = None
        self._sealed = False
        self._boundary_failure: BaseException | None = None

    @property
    def backend_id(self) -> str:
        return self._backend_id

    def fetch(
        self,
        url: str,
        *,
        timeout: float,
        max_response_bytes: int,
        url_validator: Any,
    ) -> FetchResult:
        timeout = _positive_number(timeout, "browser timeout")
        max_response_bytes = _positive_int(
            max_response_bytes,
            "browser max_response_bytes",
        )
        if not isinstance(url, str) or not url:
            raise HelperCallError("invalid_arguments", "browser URL is invalid")
        if not callable(url_validator):
            raise TypeError("browser URL validator must be callable")
        url_validator(url)
        deadline = time.monotonic() + timeout
        try:
            with self._resource_group.reserve_browser_scratch(
                total_bytes=self._scratch_bytes,
                deadline=deadline,
            ) as scratch_bytes:
                run = self._start(
                    url=url,
                    deadline=deadline,
                    max_response_bytes=max_response_bytes,
                    scratch_bytes=scratch_bytes,
                )
                payload: bytes | None = None
                call_error: HelperCallError | None = None
                force_cleanup = False
                try:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not run.connection.poll(remaining):
                        force_cleanup = True
                        call_error = HelperCallError(
                            "timeout",
                            "browser helper timed out",
                        )
                    else:
                        try:
                            payload = run.connection.recv_bytes(
                                maxlength=max(max_response_bytes, 1024)
                            )
                        except (EOFError, OSError):
                            call_error = HelperCallError(
                                "browser_failed",
                                "browser helper failed",
                            )
                finally:
                    self._settle_run(
                        run,
                        force=force_cleanup,
                        timeout=self._cleanup_seconds,
                        message="browser worker cleanup could not be proved",
                    )
        except BrokerResourceError as exc:
            self._record_boundary_failure(exc)
            raise HelperBackendTerminationUnknown(
                "browser scratch boundary is unavailable"
            ) from exc

        if call_error is not None:
            raise call_error
        assert payload is not None
        return _decode_worker_response(payload)

    def close_ingress(self) -> None:
        with self._lock:
            self._sealed = True

    def cancel(self) -> None:
        with self._lock:
            run = self._active
        if run is None:
            return
        self._settle_run(
            run,
            force=True,
            timeout=self._cleanup_seconds,
            message="browser worker cancellation could not be proved",
        )

    def prove_settled(self, *, timeout: float) -> bool:
        timeout = max(0.0, _finite_number(timeout, "browser settlement timeout"))
        with self._lock:
            run = self._active
        if run is not None:
            self._settle_run(
                run,
                force=True,
                timeout=timeout,
                message="browser worker settlement could not be proved",
            )
        with self._lock:
            failure = self._boundary_failure
        if failure is not None:
            raise HelperBackendTerminationUnknown(
                "browser boundary previously failed"
            ) from failure
        return True

    def close(self) -> None:
        self.close_ingress()
        self.cancel()

    def _start(
        self,
        *,
        url: str,
        deadline: float,
        max_response_bytes: int,
        scratch_bytes: int,
    ) -> _BrowserRun:
        with self._lock:
            if self._sealed:
                raise HelperCallError("helper_closed", "browser helper is closed")
            if self._boundary_failure is not None:
                raise HelperBackendTerminationUnknown(
                    "browser boundary is unavailable"
                ) from self._boundary_failure
            if self._active is not None:
                raise RuntimeError("browser helper already has an active worker")

        run_id = uuid4().hex
        context = multiprocessing.get_context("spawn")
        parent: Connection | None = None
        child: Connection | None = None
        process: BaseProcess | None = None
        try:
            parent, child = context.Pipe(duplex=True)
            process = context.Process(
                target=_browser_worker,
                args=(child, os.getpid(), self._bubblewrap),
                name=f"site-ai-browser-{run_id}",
                daemon=False,
            )
            lease = self._resource_controller.create(
                run_id,
                memory_bytes=self._memory_bytes,
                pids=self._pids,
            )
        except BaseException:
            _close_browser_resource(parent)
            _close_browser_resource(child)
            _close_browser_resource(process)
            raise
        assert parent is not None and child is not None and process is not None
        run = _BrowserRun(process=process, lease=lease, connection=parent)
        try:
            process.start()
            child.close()
            if process.pid is None:
                raise RuntimeError("browser worker has no process identity")
            lease.attach(process.pid)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HelperCallError("timeout", "browser helper timed out")
            parent.send_bytes(
                _json_bytes(
                    {
                        # This is also the launch gate: the trusted worker
                        # cannot import or start Playwright until its leader
                        # has been attached to the resource cgroup.
                        "op": "bootstrap",
                        "url": url,
                        "timeout": remaining,
                        "max_response_bytes": max_response_bytes,
                        "scratch_bytes": scratch_bytes,
                    }
                )
            )
        except BaseException:
            _close_browser_resource(child)
            try:
                run.settle(
                    force=True,
                    deadline=time.monotonic() + self._cleanup_seconds,
                )
            except BaseException as cleanup_error:
                with self._lock:
                    if self._active is None:
                        self._active = run
                self._record_boundary_failure(cleanup_error)
                raise HelperBackendTerminationUnknown(
                    "browser startup cleanup could not be proved"
                ) from cleanup_error
            raise
        with self._lock:
            unavailable = self._sealed or self._active is not None
            sealed = self._sealed
            if not unavailable:
                self._active = run
                return run
        try:
            run.settle(
                force=True,
                deadline=time.monotonic() + self._cleanup_seconds,
            )
        except BaseException as exc:
            with self._lock:
                if self._active is None:
                    self._active = run
            self._record_boundary_failure(exc)
            raise
        if sealed:
            raise HelperCallError("helper_closed", "browser helper is closed")
        raise RuntimeError("browser helper already has an active worker")

    def _settle_run(
        self,
        run: _BrowserRun,
        *,
        force: bool,
        timeout: float,
        message: str,
    ) -> None:
        try:
            run.settle(
                force=force,
                deadline=time.monotonic() + max(0.0, timeout),
            )
        except BaseException as exc:
            failure = (
                exc
                if isinstance(exc, HelperBackendTerminationUnknown)
                else HelperBackendTerminationUnknown(message)
            )
            if failure is not exc:
                failure.__cause__ = exc
            self._record_boundary_failure(failure)
            raise failure
        if run.settled:
            with self._lock:
                if self._active is run:
                    self._active = None
                self._boundary_failure = None

    def _record_boundary_failure(self, failure: BaseException) -> None:
        with self._lock:
            if self._boundary_failure is None:
                self._boundary_failure = failure


class _BrowserRun:
    def __init__(
        self,
        *,
        process: BaseProcess,
        lease: BrokerProcessResourceLease,
        connection: Connection,
    ) -> None:
        self.process = process
        self.lease = lease
        self.connection = connection
        self._lock = Lock()
        self._settled = False

        self._process_reaped = False
        self._process_closed = False
        self._lease_empty = False
        self._lease_closed = False
        self._connection_closed = False
        self._cleanup_debt: list[str] = []

    @property
    def settled(self) -> bool:
        with self._lock:
            return self._settled

    @property
    def cleanup_debt(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._cleanup_debt)

    def settle(self, *, force: bool, deadline: float) -> None:
        with self._lock:
            if self._settled:
                return
            failures: list[BaseException] = []
            process_started = not self._process_closed
            if not self._process_reaped and process_started:
                if force:
                    _capture_cleanup(failures, self.lease.kill)
                else:
                    _capture_cleanup(
                        failures,
                        lambda: self.process.join(
                            min(0.05, max(0.0, deadline - time.monotonic()))
                        ),
                    )
                alive = _browser_process_alive(self.process, failures)
                if alive is not False:
                    _capture_cleanup(failures, self.process.kill)
                _capture_cleanup(failures, self.lease.kill)
                _capture_cleanup(
                    failures,
                    lambda: self.process.join(max(0.0, deadline - time.monotonic())),
                )
                alive = _browser_process_alive(self.process, failures)
                exitcode = _browser_process_exitcode(self.process, failures)
                if alive is not False or exitcode is None:
                    failures.append(RuntimeError("browser worker was not reaped"))
                else:
                    self._process_reaped = True
            elif not process_started:
                self._process_reaped = True

            if not self._lease_empty:
                before = len(failures)
                _capture_cleanup(
                    failures,
                    lambda: self.lease.wait_empty(deadline=deadline),
                )
                self._lease_empty = len(failures) == before
            if self._lease_empty and not self._lease_closed:
                try:
                    self.lease.close()
                    self._lease_closed = True
                except BaseException as exc:
                    self._record_cleanup_debt("empty cgroup removal", exc)
            if not self._connection_closed:
                try:
                    self.connection.close()
                    self._connection_closed = True
                except BaseException as exc:
                    self._record_cleanup_debt("pipe handle close", exc)
            if self._process_reaped and not self._process_closed:
                try:
                    self.process.close()
                    self._process_closed = True
                except BaseException as exc:
                    self._record_cleanup_debt("process handle close", exc)

            self._settled = self._lease_empty
            if self._settled:
                for failure in failures:
                    self._record_cleanup_debt("dead worker handle cleanup", failure)
            if not self._settled:
                if not failures:
                    failures.append(
                        RuntimeError("browser worker cleanup is incomplete")
                    )
                failure = HelperBackendTerminationUnknown(
                    "browser process tree cleanup could not be proved"
                )
                failure.__cause__ = failures[-1]
                raise failure

    def _record_cleanup_debt(self, operation: str, error: BaseException) -> None:
        error_kind = type(error).__name__
        self._cleanup_debt.append(f"{operation}: {error_kind}")
        _LOGGER.warning(
            "Site-AI browser cleanup debt; operation=%s error_kind=%s",
            operation,
            error_kind,
        )


def _capture_cleanup(
    failures: list[BaseException],
    operation: Any,
) -> None:
    try:
        operation()
    except BaseException as exc:
        failures.append(exc)


def _close_browser_resource(resource: object | None) -> None:
    if resource is None:
        return
    close = getattr(resource, "close", None)
    if callable(close):
        try:
            close()
        except BaseException:
            pass


def _browser_process_alive(
    process: BaseProcess,
    failures: list[BaseException],
) -> bool | None:
    try:
        return process.is_alive()
    except BaseException as exc:
        failures.append(exc)
        return None


def _browser_process_exitcode(
    process: BaseProcess,
    failures: list[BaseException],
) -> int | None:
    try:
        return process.exitcode
    except BaseException as exc:
        failures.append(exc)
        return None


def _browser_worker(
    connection: Connection,
    expected_parent_pid: int,
    bubblewrap: Path,
) -> None:
    try:
        _arm_parent_death_signal(expected_parent_pid)
        raw = connection.recv_bytes()
        request = json.loads(raw)
        _validate_browser_request(request)
        _exec_browser_sandbox(connection, request, bubblewrap=bubblewrap)
    except BaseException:
        try:
            _send_worker_error(connection, "browser_failed")
        except BaseException:
            pass
    finally:
        connection.close()


def _exec_browser_sandbox(
    connection: Connection,
    request: object,
    *,
    bubblewrap: Path,
) -> None:
    assert isinstance(request, dict)
    scratch_bytes = _positive_int(
        request.get("scratch_bytes"),
        "browser scratch_bytes",
    )
    encoded_request = base64.urlsafe_b64encode(_json_bytes(request)).decode("ascii")
    source_root = Path(__file__).resolve(strict=True).parents[2]
    python = Path(sys.executable).resolve(strict=True)
    arguments = [
        os.fspath(bubblewrap),
        "--unshare-user",
        "--unshare-ipc",
        "--unshare-pid",
        "--unshare-uts",
        "--unshare-cgroup-try",
        "--share-net",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--hostname",
        "site-ai-browser",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--ro-bind",
        "/etc",
        "/etc",
        "--ro-bind",
        os.fspath(source_root),
        "/opt/webarchiver-src",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--dir",
        "/run",
        "--dir",
        "/var",
        "--size",
        str(scratch_bytes),
        "--tmpfs",
        "/scratch",
        "--chmod",
        "1777",
        "/scratch",
        "--symlink",
        "scratch",
        "/tmp",
        "--symlink",
        "/scratch",
        "/var/tmp",
        "--chdir",
        "/scratch",
        "--setenv",
        "HOME",
        "/scratch",
        "--setenv",
        "TMPDIR",
        "/scratch",
        "--setenv",
        "PATH",
        "/usr/local/bin:/usr/bin:/bin",
        "--setenv",
        "LANG",
        "C.UTF-8",
        "--setenv",
        "PYTHONPATH",
        "/opt/webarchiver-src",
        "--setenv",
        "PYTHONDONTWRITEBYTECODE",
        "1",
        "--uid",
        "65534",
        "--gid",
        "65534",
        "--cap-drop",
        "ALL",
    ]
    browsers = _playwright_browsers_path()
    if browsers is not None:
        arguments.extend(
            (
                "--ro-bind",
                os.fspath(browsers),
                "/opt/playwright-browsers",
                "--setenv",
                "PLAYWRIGHT_BROWSERS_PATH",
                "/opt/playwright-browsers",
            )
        )
    arguments.extend(
        (
            "--",
            os.fspath(python),
            "-m",
            "webarchiver.site_ai.playwright_browser",
            "--sandbox-worker",
            encoded_request,
        )
    )
    descriptor = connection.fileno()
    os.dup2(descriptor, 0)
    os.dup2(descriptor, 1)
    os.set_inheritable(0, True)
    os.set_inheritable(1, True)
    if descriptor not in {0, 1}:
        os.close(descriptor)
    os.execv(os.fspath(bubblewrap), arguments)


def _playwright_browsers_path() -> Path | None:
    raw = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    candidate = (
        Path(raw).expanduser()
        if raw and raw != "0"
        else Path.home() / ".cache" / "ms-playwright"
    )
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    return resolved if resolved.is_dir() and not resolved.is_symlink() else None


def _sandbox_worker_main(encoded_request: str) -> None:
    try:
        raw = base64.b64decode(encoded_request, altchars=b"-_", validate=True)
        request = json.loads(raw)
        connection = Connection(0, readable=True, writable=True)
        try:
            _run_browser_request(connection, request)
        finally:
            connection.close()
    except BaseException:
        raise SystemExit(1) from None


def _run_browser_request(connection: Connection, request: object) -> None:
    """Validate bootstrap before importing or starting Playwright."""

    url, timeout, max_response_bytes, scratch_bytes = _validate_browser_request(request)
    _prepare_worker_environment(timeout=timeout, scratch_bytes=scratch_bytes)

    from webarchiver.capture.network_policy import (
        NetworkTargetBlocked,
        require_public_http_url,
    )

    require_public_http_url(url)
    try:
        importlib.import_module("playwright.sync_api")
    except Exception:
        _send_worker_error(connection, "browser_unavailable")
        return
    from webarchiver.capture.playwright_capture import capture_with_playwright

    try:
        capture = capture_with_playwright(
            url,
            fallback_to_requests=False,
            ignore_capture_proxy=True,
            url_validator=require_public_http_url,
        )
    except NetworkTargetBlocked:
        _send_worker_error(connection, "blocked_url")
        return
    response = _capture_wire(capture, requested_url=url)
    payload = _json_bytes({"ok": True, "response": response})
    if len(payload) > max_response_bytes:
        _send_worker_error(connection, "response_too_large")
        return
    connection.send_bytes(payload)


def _validate_browser_request(
    request: object,
) -> tuple[str, float, int, int]:
    if not isinstance(request, dict) or set(request) != {
        "op",
        "url",
        "timeout",
        "max_response_bytes",
        "scratch_bytes",
    }:
        raise ValueError("invalid browser worker request")
    if request.get("op") != "bootstrap":
        raise ValueError("invalid browser worker operation")
    url = request.get("url")
    timeout = _positive_number(request.get("timeout"), "browser timeout")
    max_response_bytes = _positive_int(
        request.get("max_response_bytes"),
        "browser max_response_bytes",
    )
    scratch_bytes = _positive_int(
        request.get("scratch_bytes"),
        "browser scratch_bytes",
    )
    if not isinstance(url, str) or not url:
        raise ValueError("browser URL is invalid")
    return url, timeout, max_response_bytes, scratch_bytes


def _prepare_worker_environment(*, timeout: float, scratch_bytes: int) -> None:
    kept = {
        name: value
        for name in (
            "HOME",
            "LANG",
            "PATH",
            "PLAYWRIGHT_BROWSERS_PATH",
            "PYTHONPATH",
            "SSL_CERT_DIR",
            "SSL_CERT_FILE",
            "TMPDIR",
        )
        if (value := os.environ.get(name))
    }
    os.environ.clear()
    os.environ.update(kept)
    os.environ["WEBARCHIVER_DEFAULT_PLAYWRIGHT_TIMEOUT_SECONDS"] = str(timeout)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    stats = os.statvfs("/scratch")
    capacity = stats.f_frsize * stats.f_blocks
    if capacity > scratch_bytes + max(4096, stats.f_frsize):
        raise RuntimeError("browser scratch tmpfs exceeds its invocation lease")
    null = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(null, 1)
        os.dup2(null, 2)
    finally:
        os.close(null)


def _arm_parent_death_signal(expected_parent_pid: int) -> None:
    """Kill a worker that loses its supervisor before or after bootstrap."""

    if (
        isinstance(expected_parent_pid, bool)
        or not isinstance(expected_parent_pid, int)
        or expected_parent_pid <= 1
        or os.getppid() != expected_parent_pid
    ):
        os.kill(os.getpid(), signal.SIGKILL)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, "cannot arm browser parent-death signal")
    if os.getppid() != expected_parent_pid:
        os.kill(os.getpid(), signal.SIGKILL)


def _capture_wire(capture: object, *, requested_url: str) -> dict[str, object]:
    raw = getattr(capture, "raw_bytes", None)
    if raw is None:
        rendered = getattr(capture, "html", None)
        if rendered is None:
            rendered = getattr(capture, "text_content", None)
        raw = b"" if rendered is None else str(rendered).encode("utf-8")
    if not isinstance(raw, bytes):
        raise TypeError("browser capture body is invalid")
    metadata = getattr(capture, "metadata", None)
    metadata = metadata if isinstance(metadata, dict) else {}
    headers = metadata.get("headers")
    if not isinstance(headers, dict) or not all(
        isinstance(name, str) and isinstance(value, str)
        for name, value in headers.items()
    ):
        headers = {}
    state = metadata.get("storage_state")
    cookies = state.get("cookies") if isinstance(state, dict) else []
    if not isinstance(cookies, list) or not all(
        isinstance(cookie, dict) and all(isinstance(name, str) for name in cookie)
        for cookie in cookies
    ):
        cookies = []
    return {
        "body": base64.b64encode(raw).decode("ascii"),
        "status_code": getattr(capture, "status_code", None),
        "content_type": getattr(capture, "content_type", None),
        "final_url": getattr(capture, "final_url", None) or requested_url,
        "headers": headers,
        "cookies": cookies,
    }


def _decode_worker_response(payload: bytes) -> FetchResult:
    try:
        message = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HelperCallError("browser_failed", "browser helper failed") from exc
    if not isinstance(message, dict):
        raise HelperCallError("browser_failed", "browser helper failed")
    if message.get("ok") is not True:
        code = message.get("error")
        public = {
            "blocked_url": "browser target is blocked",
            "browser_unavailable": "browser helper is unavailable",
            "response_too_large": "browser response exceeds rpc_bytes",
        }
        if code in public:
            raise HelperCallError(str(code), public[str(code)])
        raise HelperCallError("browser_failed", "browser helper failed")
    if set(message) != {"ok", "response"} or not isinstance(
        message.get("response"), dict
    ):
        raise HelperCallError("browser_failed", "browser helper failed")
    value = message["response"]
    if set(value) != {
        "body",
        "status_code",
        "content_type",
        "final_url",
        "headers",
        "cookies",
    }:
        raise HelperCallError("browser_failed", "browser helper failed")
    try:
        body = base64.b64decode(value["body"], validate=True)
    except (TypeError, ValueError) as exc:
        raise HelperCallError("browser_failed", "browser helper failed") from exc
    headers = value["headers"]
    cookies = value["cookies"]
    if not isinstance(headers, dict) or not isinstance(cookies, list):
        raise HelperCallError("browser_failed", "browser helper failed")
    return FetchResult(
        body=body,
        status_code=value["status_code"],
        content_type=value["content_type"],
        final_url=value["final_url"],
        headers=headers,
        cookies=tuple(cookies),
    )


def _send_worker_error(connection: Connection, code: str) -> None:
    connection.send_bytes(_json_bytes({"ok": False, "error": code}))


def _json_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _positive_number(value: object, label: str) -> float:
    result = _finite_number(value, label)
    if result <= 0:
        raise ValueError(f"{label} must be positive")
    return result


def _finite_number(value: object, label: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"{label} must be finite")
    return float(value)


def _executable_path(value: str | Path, label: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{label} path must be absolute")
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"{label} executable is unavailable") from exc
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise ValueError(f"{label} executable is unavailable")
    return resolved


if __name__ == "__main__":  # pragma: no cover - isolated worker entry point
    if len(sys.argv) != 3 or sys.argv[1] != "--sandbox-worker":
        raise SystemExit(2)
    _sandbox_worker_main(sys.argv[2])


__all__ = [
    "PlaywrightBrowserFactory",
    "PlaywrightBrowserTransport",
]
