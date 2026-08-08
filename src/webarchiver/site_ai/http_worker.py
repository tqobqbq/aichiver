"""Disposable cgroup workers for production HTTP helper calls.

The authored process never shares an HTTP client with the platform.  Each call
starts one worker, attaches it to a fresh resource lease before admitting the
request, receives at most one strictly bounded response frame, and then proves
that both the worker and its cgroup are empty.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
import ctypes
import json
import logging
import math
import multiprocessing
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
import os
import resource
import signal
from threading import Lock
import time
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import uuid4

from webarchiver.site_ai.db_broker_resources import (
    BrokerProcessResourceController,
    BrokerProcessResourceLease,
)
from webarchiver.site_ai.http_cookies import decode_cookie_jar, encode_cookie_jar

if TYPE_CHECKING:
    from webarchiver.site_ai.platform_helpers import FetchRequest, FetchResult


_PROTOCOL_VERSION = 2
_LOGGER = logging.getLogger(__name__)
_PUBLIC_ERRORS = {
    "blocked_url": ("blocked_url", "HTTP target is blocked"),
    "http_failed": ("http_failed", "HTTP helper failed"),
    "network_error": ("network_error", "HTTP helper failed"),
    "response_too_large": (
        "response_too_large",
        "HTTP response exceeds rpc_bytes",
    ),
    "timeout": ("timeout", "HTTP helper timed out"),
}
_WORKER_ERRORS = frozenset(_PUBLIC_ERRORS)
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_PR_SET_PDEATHSIG = 1


class HttpWorkerProtocolError(RuntimeError):
    """A contained worker returned a malformed or contradictory frame."""


class CgroupHttpTransportFactory:
    """Build an invocation-scoped HTTP transport from frozen limits."""

    def __init__(
        self,
        cleanup_seconds: float,
        *,
        proxy_url: str | None = None,
    ) -> None:
        self._cleanup_seconds = _positive_number(
            cleanup_seconds,
            "HTTP cleanup_seconds",
        )
        self._proxy_url = _validated_proxy_url(proxy_url)

    def __call__(
        self,
        limits: Mapping[str, object],
        *,
        resource_controller: BrokerProcessResourceController,
    ) -> CgroupHttpTransport:
        if not isinstance(limits, Mapping):
            raise TypeError("HTTP limits must be a mapping")
        if not callable(getattr(resource_controller, "create", None)):
            raise TypeError("HTTP resource controller requires create()")
        return CgroupHttpTransport(
            resource_controller=resource_controller,
            memory_bytes=_positive_int(limits.get("memory_bytes"), "memory_bytes"),
            pids=_positive_int(limits.get("pids"), "pids"),
            rpc_bytes=_positive_int(limits.get("rpc_bytes"), "rpc_bytes"),
            cleanup_seconds=self._cleanup_seconds,
            proxy_url=self._proxy_url,
        )


class CgroupHttpTransport:
    """Run each single-hop HTTP request in one disposable cgroup worker."""

    def __init__(
        self,
        *,
        resource_controller: BrokerProcessResourceController,
        memory_bytes: int,
        pids: int,
        rpc_bytes: int,
        cleanup_seconds: float,
        proxy_url: str | None = None,
    ) -> None:
        if not callable(getattr(resource_controller, "create", None)):
            raise TypeError("HTTP resource controller requires create()")
        self._resource_controller = resource_controller
        self._memory_bytes = _positive_int(memory_bytes, "memory_bytes")
        self._pids = _positive_int(pids, "pids")
        self._rpc_bytes = _positive_int(rpc_bytes, "rpc_bytes")
        self._cleanup_seconds = _positive_number(
            cleanup_seconds,
            "HTTP cleanup_seconds",
        )
        self._proxy_url = _validated_proxy_url(proxy_url)
        self._backend_id = f"http-{uuid4().hex}"
        self._lock = Lock()
        self._active: _HttpRun | None = None
        self._sealed = False
        self._boundary_failure: BaseException | None = None

    @property
    def backend_id(self) -> str:
        return self._backend_id

    @property
    def route_id(self) -> str:
        """Opaque host diagnostic route class without proxy coordinates."""

        return "pool:auto" if self._proxy_url is not None else "direct"

    def fetch(
        self,
        request: FetchRequest,
        *,
        timeout: float,
        max_response_bytes: int,
    ) -> FetchResult:
        timeout = _positive_number(timeout, "HTTP timeout")
        response_limit = min(
            _positive_int(max_response_bytes, "HTTP max_response_bytes"),
            self._rpc_bytes,
        )
        if response_limit < _MAX_ERROR_FRAME_BYTES:
            raise _helper_error(
                "rpc_limit",
                "HTTP response budget is exhausted",
            )
        deadline = time.monotonic() + timeout
        wire = _request_wire(
            request,
            timeout=timeout,
            proxy_url=self._proxy_url,
        )
        payload = _json_bytes(wire)
        if len(payload) > self._rpc_bytes:
            raise _helper_error("rpc_limit", "HTTP request exceeds rpc_bytes")
        if deadline <= time.monotonic():
            raise _helper_error("timeout", "HTTP helper timed out")

        run = self._start(
            payload,
            deadline=deadline,
            response_limit=response_limit,
        )
        response: bytes | None = None
        call_error: BaseException | None = None
        force_cleanup = False
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                force_cleanup = True
                call_error = _helper_error("timeout", "HTTP helper timed out")
            else:
                try:
                    ready = run.connection.poll(remaining)
                except (EOFError, OSError):
                    ready = False
                    force_cleanup = True
                if not ready:
                    force_cleanup = True
                    call_error = _helper_error("timeout", "HTTP helper timed out")
                else:
                    try:
                        response = run.connection.recv_bytes(
                            maxlength=response_limit,
                        )
                    except EOFError:
                        call_error = _helper_error(
                            "network_error",
                            "HTTP helper failed",
                        )
                    except OSError:
                        force_cleanup = True
                        call_error = _helper_error(
                            "network_error",
                            "HTTP helper failed",
                        )
                    if time.monotonic() > deadline:
                        response = None
                        force_cleanup = True
                        call_error = _helper_error(
                            "timeout",
                            "HTTP helper timed out",
                        )
        finally:
            self._settle_run(
                run,
                force=force_cleanup,
                timeout=self._cleanup_seconds,
                message="HTTP worker cleanup could not be proved",
            )

        if call_error is not None:
            raise call_error
        if response is None:
            raise HttpWorkerProtocolError("HTTP worker returned no response frame")
        return _decode_worker_response(response)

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
            message="HTTP worker cancellation could not be proved",
        )

    def prove_settled(self, *, timeout: float) -> bool:
        timeout = max(0.0, _finite_number(timeout, "HTTP settlement timeout"))
        with self._lock:
            run = self._active
        if run is not None:
            self._settle_run(
                run,
                force=True,
                timeout=timeout,
                message="HTTP worker settlement could not be proved",
            )
        with self._lock:
            failure = self._boundary_failure
        if failure is not None:
            raise _termination_unknown(
                "HTTP worker boundary previously failed",
                failure,
            )
        return True

    def close(self) -> None:
        self.close_ingress()
        self.cancel()

    def _start(
        self,
        payload: bytes,
        *,
        deadline: float,
        response_limit: int,
    ) -> _HttpRun:
        with self._lock:
            if self._sealed:
                raise _helper_error("helper_closed", "HTTP helper is closed")
            if self._boundary_failure is not None:
                raise _termination_unknown(
                    "HTTP worker boundary is unavailable",
                    self._boundary_failure,
                )
            if self._active is not None:
                raise RuntimeError("HTTP helper already has an active worker")

        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe(duplex=True)
        run_id = uuid4().hex
        process: BaseProcess | None = None
        lease: BrokerProcessResourceLease | None = None
        try:
            process = context.Process(
                target=_http_worker,
                args=(child, os.getpid(), self._rpc_bytes, response_limit),
                name=f"site-ai-http-{run_id}",
                daemon=False,
            )
            lease = self._resource_controller.create(
                run_id,
                memory_bytes=self._memory_bytes,
                pids=self._pids,
            )
        except BaseException:
            failures: list[BaseException] = []
            _capture(failures, parent.close)
            _capture(failures, child.close)
            if process is not None:
                _capture(failures, process.close)
            if lease is not None:
                _capture(failures, lease.close)
            if failures:
                failure = _termination_unknown(
                    "HTTP worker construction cleanup could not be proved",
                    failures[-1],
                )
                self._record_boundary_failure(failure)
                raise failure
            raise
        assert process is not None and lease is not None
        run = _HttpRun(process=process, lease=lease, connection=parent)
        admitted = False
        try:
            process.start()
            child.close()
            if process.pid is None:
                raise RuntimeError("HTTP worker has no process identity")
            lease.attach(process.pid)
            with self._lock:
                if self._sealed:
                    closed = True
                elif self._active is not None:
                    raise RuntimeError("HTTP helper already has an active worker")
                else:
                    self._active = run
                    admitted = True
                    closed = False
            if closed:
                raise _helper_error("helper_closed", "HTTP helper is closed")
            if deadline <= time.monotonic():
                raise _helper_error("timeout", "HTTP helper timed out")
            parent.send_bytes(payload)
            return run
        except BaseException:
            child.close()
            try:
                run.settle(
                    force=True,
                    deadline=time.monotonic() + self._cleanup_seconds,
                )
            except BaseException as cleanup_error:
                failure = _termination_unknown(
                    "HTTP worker startup cleanup could not be proved",
                    cleanup_error,
                )
                self._record_boundary_failure(failure)
                raise failure
            finally:
                if admitted:
                    with self._lock:
                        if self._active is run:
                            self._active = None
            raise

    def _settle_run(
        self,
        run: _HttpRun,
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
            failure = _termination_unknown(message, exc)
            self._record_boundary_failure(failure)
            raise failure
        finally:
            if run.settled:
                with self._lock:
                    if self._active is run:
                        self._active = None
                    self._boundary_failure = None

    def _record_boundary_failure(self, failure: BaseException) -> None:
        with self._lock:
            if self._boundary_failure is None:
                self._boundary_failure = failure


class _HttpRun:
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
        _finite_number(deadline, "HTTP cleanup deadline")
        with self._lock:
            if self._settled:
                return
            failures: list[BaseException] = []
            process_started = not self._process_closed
            if not self._process_reaped and process_started:
                if force:
                    _capture(failures, self.lease.kill)
                else:
                    _capture(
                        failures,
                        lambda: self.process.join(
                            min(0.05, max(0.0, deadline - time.monotonic()))
                        ),
                    )
                alive = _process_alive(self.process, failures)
                if alive is not False:
                    _capture(failures, self.process.kill)
                # Kill the whole lease even when the leader exited: a worker
                # descendant must not survive a successful response.
                _capture(failures, self.lease.kill)
                _capture(
                    failures,
                    lambda: self.process.join(
                        max(0.0, deadline - time.monotonic())
                    ),
                )
                alive = _process_alive(self.process, failures)
                exitcode = _process_exitcode(self.process, failures)
                if alive is not False or exitcode is None:
                    failures.append(RuntimeError("HTTP worker was not reaped"))
                else:
                    self._process_reaped = True
            elif not process_started:
                self._process_reaped = True

            if not self._lease_empty:
                before = len(failures)
                _capture(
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
                    failures.append(RuntimeError("HTTP worker cleanup is incomplete"))
                failure = _termination_unknown(
                    "HTTP process tree cleanup could not be proved",
                    failures[-1],
                )
                raise failure

    def _record_cleanup_debt(self, operation: str, error: BaseException) -> None:
        error_kind = type(error).__name__
        self._cleanup_debt.append(f"{operation}: {error_kind}")
        _LOGGER.warning(
            "Site-AI HTTP cleanup debt; operation=%s error_kind=%s",
            operation,
            error_kind,
        )


def _http_worker(
    connection: Connection,
    expected_parent_pid: int,
    request_limit: int,
    response_limit: int,
) -> None:
    request_limit = _positive_int(request_limit, "HTTP worker request limit")
    response_limit = _positive_int(response_limit, "HTTP worker response limit")
    try:
        _arm_parent_death_signal(expected_parent_pid)
        raw = connection.recv_bytes(maxlength=request_limit)
        request = _decode_worker_request(raw)
        _prepare_worker_environment()

        import httpx

        from webarchiver.capture.network_policy import (
            NetworkTargetBlocked,
            require_public_http_url,
        )

        try:
            require_public_http_url(request["url"])
        except NetworkTargetBlocked:
            _send_worker_error(connection, "blocked_url", response_limit)
            return

        try:
            client_options: dict[str, object] = {
                "timeout": httpx.Timeout(request["timeout"]),
                "follow_redirects": False,
                "trust_env": False,
                "cookies": request["cookies"],
            }
            if request["proxy_url"] is not None:
                client_options["proxy"] = request["proxy_url"]
            with httpx.Client(**client_options) as client:
                with client.stream(
                    request["method"],
                    request["url"],
                    headers=request["headers"] or None,
                    content=(
                        request["body"]
                        if request["method"] == "POST"
                        else None
                    ),
                ) as response:
                    response_wire = {
                        "status_code": response.status_code,
                        "content_type": response.headers.get("content-type"),
                        "final_url": str(response.url),
                        "headers": dict(response.headers),
                        "cookies": encode_cookie_jar(client.cookies.jar),
                    }
                    body_limit = _body_limit(
                        response_wire,
                        response_limit=response_limit,
                    )
                    if body_limit is None:
                        _send_worker_error(
                            connection,
                            "response_too_large",
                            response_limit,
                        )
                        return
                    body = bytearray()
                    if not (
                        response.status_code in _REDIRECT_STATUSES
                        and "location" in response.headers
                    ):
                        for chunk in response.iter_bytes(
                            chunk_size=min(64 * 1024, max(1, body_limit + 1))
                        ):
                            if len(body) + len(chunk) > body_limit:
                                _send_worker_error(
                                    connection,
                                    "response_too_large",
                                    response_limit,
                                )
                                return
                            body.extend(chunk)
                    payload = _success_payload(response_wire, bytes(body))
                    if len(payload) > response_limit:
                        raise HttpWorkerProtocolError(
                            "HTTP response frame bound was miscomputed"
                        )
                    connection.send_bytes(payload)
        except httpx.TimeoutException:
            _send_worker_error(connection, "timeout", response_limit)
        except httpx.HTTPError:
            _send_worker_error(connection, "network_error", response_limit)
    except BaseException:
        try:
            _send_worker_error(connection, "http_failed", response_limit)
        except BaseException:
            pass
    finally:
        connection.close()


def _request_wire(
    request: FetchRequest,
    *,
    timeout: float,
    proxy_url: str | None = None,
) -> dict[str, object]:
    from webarchiver.site_ai.platform_helpers import FetchRequest

    if not isinstance(request, FetchRequest):
        raise TypeError("HTTP transport requires FetchRequest")
    if not isinstance(request.url, str) or not request.url:
        raise _helper_error("invalid_arguments", "HTTP URL is invalid")
    if request.method not in {"GET", "POST"}:
        raise _helper_error("invalid_arguments", "HTTP method is invalid")
    if not isinstance(request.body, bytes):
        raise _helper_error("invalid_arguments", "HTTP body must be bytes")
    if request.content_type is not None and not isinstance(request.content_type, str):
        raise _helper_error("invalid_arguments", "HTTP content type is invalid")
    if not isinstance(request.headers, Mapping) or not all(
        isinstance(name, str) and isinstance(value, str)
        for name, value in request.headers.items()
    ):
        raise _helper_error("invalid_arguments", "HTTP headers are invalid")
    headers = dict(request.headers)
    cookies = encode_cookie_jar(decode_cookie_jar(request.cookies))
    if request.method == "GET":
        if request.body or request.content_type is not None:
            raise _helper_error(
                "invalid_arguments",
                "HTTP GET cannot have a body or content type",
            )
    elif request.content_type is not None and not any(
        name.casefold() == "content-type" for name in headers
    ):
        headers["Content-Type"] = request.content_type
    return {
        "version": _PROTOCOL_VERSION,
        "op": "fetch",
        "url": request.url,
        "method": request.method,
        "body": base64.b64encode(request.body).decode("ascii"),
        "content_type": request.content_type,
        "headers": headers,
        "cookies": cookies,
        "timeout": timeout,
        "proxy_url": _validated_proxy_url(proxy_url),
    }


def _decode_worker_request(payload: bytes) -> dict[str, object]:
    value = _strict_json(payload)
    if not isinstance(value, dict) or set(value) != {
        "version",
        "op",
        "url",
        "method",
        "body",
        "content_type",
        "headers",
        "cookies",
        "timeout",
        "proxy_url",
    }:
        raise ValueError("invalid HTTP worker request envelope")
    if (
        type(value.get("version")) is not int
        or value.get("version") != _PROTOCOL_VERSION
        or value.get("op") != "fetch"
    ):
        raise ValueError("invalid HTTP worker request version")
    url = value.get("url")
    method = value.get("method")
    content_type = value.get("content_type")
    headers = value.get("headers")
    cookies = value.get("cookies")
    proxy_url = value.get("proxy_url")
    if not isinstance(url, str) or not url or method not in {"GET", "POST"}:
        raise ValueError("invalid HTTP worker request target")
    try:
        body = base64.b64decode(value.get("body"), validate=True)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid HTTP worker request body") from exc
    if content_type is not None and not isinstance(content_type, str):
        raise ValueError("invalid HTTP worker content type")
    if not isinstance(headers, dict) or not all(
        isinstance(name, str) and isinstance(item, str)
        for name, item in headers.items()
    ):
        raise ValueError("invalid HTTP worker headers")
    if method == "GET" and (body or content_type is not None):
        raise ValueError("invalid HTTP GET request")
    value["body"] = body
    value["headers"] = dict(headers)
    if not isinstance(cookies, list):
        raise ValueError("invalid HTTP worker cookies")
    value["cookies"] = decode_cookie_jar(cookies)
    value["timeout"] = _positive_number(value.get("timeout"), "HTTP timeout")
    value["proxy_url"] = _validated_proxy_url(proxy_url)
    return value


def _success_payload(response: Mapping[str, object], body: bytes) -> bytes:
    return _json_bytes(
        {
            "version": _PROTOCOL_VERSION,
            "ok": True,
            "response": {
                "body": base64.b64encode(body).decode("ascii"),
                **response,
            },
        }
    )


def _body_limit(
    response: Mapping[str, object],
    *,
    response_limit: int,
) -> int | None:
    overhead = len(_success_payload(response, b""))
    if overhead > response_limit:
        return None
    return ((response_limit - overhead) // 4) * 3


def _decode_worker_response(payload: bytes) -> FetchResult:
    value = _strict_json(payload)
    if (
        not isinstance(value, dict)
        or type(value.get("version")) is not int
        or value.get("version") != _PROTOCOL_VERSION
    ):
        raise HttpWorkerProtocolError("HTTP worker response version is invalid")
    if value.get("ok") is False:
        if set(value) != {"version", "ok", "error"}:
            raise HttpWorkerProtocolError("HTTP worker error frame is invalid")
        code = value.get("error")
        if not isinstance(code, str) or code not in _WORKER_ERRORS:
            raise HttpWorkerProtocolError("HTTP worker error code is invalid")
        raise _helper_error(*_PUBLIC_ERRORS[code])
    if value.get("ok") is not True or set(value) != {
        "version",
        "ok",
        "response",
    }:
        raise HttpWorkerProtocolError("HTTP worker success frame is invalid")
    response = value.get("response")
    if not isinstance(response, dict) or set(response) != {
        "body",
        "status_code",
        "content_type",
        "final_url",
        "headers",
        "cookies",
    }:
        raise HttpWorkerProtocolError("HTTP worker response object is invalid")
    try:
        body = base64.b64decode(response.get("body"), validate=True)
    except (TypeError, ValueError) as exc:
        raise HttpWorkerProtocolError("HTTP worker body is invalid") from exc
    status_code = response.get("status_code")
    content_type = response.get("content_type")
    final_url = response.get("final_url")
    headers = response.get("headers")
    cookies = response.get("cookies")
    if (
        isinstance(status_code, bool)
        or not isinstance(status_code, int)
        or not 100 <= status_code <= 599
    ):
        raise HttpWorkerProtocolError("HTTP worker status is invalid")
    if content_type is not None and not isinstance(content_type, str):
        raise HttpWorkerProtocolError("HTTP worker content type is invalid")
    if not isinstance(final_url, str) or not final_url:
        raise HttpWorkerProtocolError("HTTP worker final URL is invalid")
    if not isinstance(headers, dict) or not all(
        isinstance(name, str) and isinstance(item, str)
        for name, item in headers.items()
    ):
        raise HttpWorkerProtocolError("HTTP worker headers are invalid")
    if not isinstance(cookies, list):
        raise HttpWorkerProtocolError("HTTP worker cookies are invalid")
    try:
        normalized_cookies = encode_cookie_jar(decode_cookie_jar(cookies))
    except TypeError as exc:
        raise HttpWorkerProtocolError("HTTP worker cookies are invalid") from exc

    from webarchiver.site_ai.platform_helpers import FetchResult

    return FetchResult(
        body=body,
        status_code=status_code,
        content_type=content_type,
        final_url=final_url,
        headers=dict(headers),
        cookies=normalized_cookies,
    )


def _send_worker_error(
    connection: Connection,
    code: str,
    response_limit: int,
) -> None:
    if code not in _WORKER_ERRORS:
        code = "http_failed"
    payload = _error_payload(code)
    if len(payload) > response_limit:
        raise HttpWorkerProtocolError("HTTP error frame exceeds its response limit")
    connection.send_bytes(payload)


def _error_payload(code: str) -> bytes:
    return _json_bytes(
        {
            "version": _PROTOCOL_VERSION,
            "ok": False,
            "error": code,
        }
    )


def _prepare_worker_environment() -> None:
    kept = {
        name: value
        for name in ("LANG", "PATH")
        if (value := os.environ.get(name))
    }
    os.environ.clear()
    os.environ.update(kept)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    null = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(null, 1)
        os.dup2(null, 2)
    finally:
        os.close(null)


def _arm_parent_death_signal(expected_parent_pid: int) -> None:
    """Kill a worker that loses its supervisor around the spawn handshake."""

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
        raise OSError(error, "cannot arm HTTP parent-death signal")
    if os.getppid() != expected_parent_pid:
        os.kill(os.getpid(), signal.SIGKILL)


def _strict_json(payload: bytes) -> object:
    try:
        return json.loads(
            payload,
            object_pairs_hook=_strict_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise HttpWorkerProtocolError("HTTP worker frame is invalid JSON") from exc


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON constant is forbidden: {value}")


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _json_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _helper_error(code: str, message: str) -> BaseException:
    from webarchiver.site_ai.helper_rpc import HelperCallError

    return HelperCallError(code, message)


def _termination_unknown(message: str, cause: BaseException) -> BaseException:
    from webarchiver.site_ai.helper_rpc import HelperBackendTerminationUnknown

    failure = HelperBackendTerminationUnknown(message)
    failure.__cause__ = cause
    return failure


def _capture(failures: list[BaseException], operation: object) -> None:
    try:
        assert callable(operation)
        operation()
    except BaseException as exc:
        failures.append(exc)


def _process_alive(
    process: BaseProcess,
    failures: list[BaseException],
) -> bool | None:
    try:
        return bool(process.is_alive())
    except BaseException as exc:
        failures.append(exc)
        return None


def _process_exitcode(
    process: BaseProcess,
    failures: list[BaseException],
) -> int | None:
    try:
        value = process.exitcode
    except BaseException as exc:
        failures.append(exc)
        return None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _validated_proxy_url(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError("HTTP worker proxy URL is invalid")
    try:
        parts = urlsplit(value)
        _ = parts.port
    except (TypeError, ValueError) as exc:
        raise ValueError("HTTP worker proxy URL is invalid") from exc
    if parts.scheme.casefold() not in {
        "http",
        "https",
        "socks4",
        "socks5",
        "socks5h",
    } or not parts.hostname:
        raise ValueError("HTTP worker proxy URL is invalid")
    return value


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


_MAX_ERROR_FRAME_BYTES = max(
    len(_error_payload(code))
    for code in _WORKER_ERRORS
)


__all__ = [
    "CgroupHttpTransport",
    "CgroupHttpTransportFactory",
    "HttpWorkerProtocolError",
]
