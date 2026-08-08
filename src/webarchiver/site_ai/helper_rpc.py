"""Invocation-scoped RPC boundary for package platform helpers.

The broker owns no business policy.  A production backend is created for the
current :class:`BrokeredTransaction`, so durable helper effects cannot escape
into another project transaction.  The backend is also responsible for its
network/browser workers and must provide a positive settlement proof.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
import hashlib
import hmac
import json
import logging
import math
import os
from pathlib import Path
import secrets
import socket
import struct
from threading import Condition, Thread
import time
import re
from typing import Protocol
from urllib.parse import urlsplit
from uuid import uuid4

from webarchiver.route_packages.execution_context import ExecutionFence
from webarchiver.site_ai.db_broker import (
    BackendTerminationUnknown,
    _decode_value,
    _encode_value,
)
from webarchiver.site_ai.db_broker_transaction import BrokeredTransaction
from webarchiver.site_ai.rpc_budget import InvocationRpcBudget, RpcLimitExceeded
from webarchiver.url_identity import canonical_wire_url

_HEADER = struct.Struct("!Q")
_PROTOCOL_VERSION = 1
_LOGGER = logging.getLogger(__name__)
_DIAGNOSTIC_TRACE_LIMIT = 64
_DIAGNOSTIC_ROUTE_RE = re.compile(
    r"^(?:direct|pool:auto|pool:[0-9a-f]{8,64}|browser:direct)$"
)
_DIAGNOSTIC_MIME_RE = re.compile(
    r"^[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+$"
)
HELPER_METHODS = frozenset(
    {
        "http.get",
        "http.post",
        "browser.fetch",
        "submit_url",
        "store_artifact",
        "archive_capture",
    }
)
_NETWORK_HELPER_METHODS = frozenset(
    {"http.get", "http.post", "browser.fetch", "archive_capture"}
)


class HelperRpcError(RuntimeError):
    """The package/helper capability channel is malformed or unavailable."""


class HelperClosed(HelperRpcError):
    """A package attempted helper work after invocation ingress was sealed."""


HelperLimitExceeded = RpcLimitExceeded


class HelperSettlementError(HelperRpcError):
    """Helper work settled, but the enclosing transaction must roll back."""


class HelperBackendTerminationUnknown(BackendTerminationUnknown):
    """The platform cannot prove an out-of-process helper backend ended."""


class HelperCallError(Exception):
    """A stable, package-visible helper failure without host diagnostics."""

    def __init__(self, code: str, message: str) -> None:
        if not isinstance(code, str) or not code or not code.replace("_", "").isalnum():
            raise ValueError("helper error code must be a simple identifier")
        if not isinstance(message, str) or not message:
            raise ValueError("helper error message must be non-empty")
        self.code = code
        self.public_message = message
        super().__init__(message)


class HelperBrokerState(StrEnum):
    OPEN = "open"
    SEALED = "sealed"
    PROVED = "proved"
    POISONED = "poisoned"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class HelperEndpoint:
    broker_id: str
    socket_path: Path
    token: str


@dataclass(frozen=True, slots=True)
class HelperBackendProof:
    backend_id: str
    settled: bool

    def __post_init__(self) -> None:
        if not isinstance(self.backend_id, str) or not self.backend_id:
            raise ValueError("helper backend proof requires an identity")
        if self.settled is not True:
            raise HelperBackendTerminationUnknown(
                "helper backend did not prove settlement"
            )


@dataclass(frozen=True, slots=True)
class HelperSettlementProof:
    broker_id: str
    backend_id: str
    ingress_sealed: bool
    rpc_thread_stopped: bool
    active_requests: int
    had_inflight_at_seal: bool
    call_failed: bool

    @property
    def settled(self) -> bool:
        return bool(
            self.ingress_sealed
            and self.rpc_thread_stopped
            and self.active_requests == 0
        )

    @property
    def committable(self) -> bool:
        return bool(
            self.settled and not self.had_inflight_at_seal and not self.call_failed
        )


@dataclass(frozen=True, slots=True)
class HelperCallDiagnostic:
    """One bounded host-only helper observation.

    The target is represented only by a digest and generic origin/path classes.
    Instances never cross the package RPC or model-visible validation feedback.
    """

    phase: str
    call_index: int
    method: str
    target_sha256: str | None
    target_class: str | None
    route_id: str | None
    requested_timeout_seconds: float | None
    effective_timeout_seconds: float | None
    started_ms: int
    finished_ms: int
    elapsed_ms: int
    result: str
    error_kind: str | None
    http_status: int | None
    content_type: str | None
    body_bytes: int | None

    def as_dict(self) -> dict[str, object]:
        return {
            "phase": self.phase,
            "call_index": self.call_index,
            "method": self.method,
            "target_sha256": self.target_sha256,
            "target_class": self.target_class,
            "route_id": self.route_id,
            "requested_timeout_seconds": self.requested_timeout_seconds,
            "effective_timeout_seconds": self.effective_timeout_seconds,
            "started_ms": self.started_ms,
            "finished_ms": self.finished_ms,
            "elapsed_ms": self.elapsed_ms,
            "result": self.result,
            "error_kind": self.error_kind,
            "http_status": self.http_status,
            "content_type": self.content_type,
            "body_bytes": self.body_bytes,
        }


class TransactionHelperBackend(Protocol):
    """Effectful backend bound to exactly one platform root transaction."""

    @property
    def backend_id(self) -> str: ...

    def invoke(
        self,
        method: str,
        parameters: Mapping[str, object],
        *,
        timeout: float,
        max_response_bytes: int,
    ) -> object: ...

    def close_ingress(self) -> None: ...

    def cancel(self) -> None: ...

    def prove_settled(self, *, timeout: float) -> HelperBackendProof: ...

    def close(self) -> None: ...


TransactionHelperFactory = Callable[
    [BrokeredTransaction, Mapping[str, object], ExecutionFence],
    TransactionHelperBackend,
]


class InvocationHelperBroker:
    """One authenticated helper endpoint with explicit seal/drain proof."""

    def __init__(
        self,
        backend: TransactionHelperBackend,
        *,
        deadline: float,
        budget: InvocationRpcBudget,
        apex_hostname: str | None = None,
    ) -> None:
        if (
            isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or not math.isfinite(deadline)
        ):
            raise ValueError("helper deadline must be finite")
        if not isinstance(budget, InvocationRpcBudget):
            raise TypeError("helper broker requires an invocation RPC budget")
        backend_id = getattr(backend, "backend_id", None)
        if not isinstance(backend_id, str) or not backend_id:
            raise TypeError("helper backend requires a stable identity")
        for name in ("invoke", "close_ingress", "cancel", "prove_settled", "close"):
            if not callable(getattr(backend, name, None)):
                raise TypeError(f"helper backend lacks {name}()")
        self.broker_id = uuid4().hex
        self.backend = backend
        self.deadline = float(deadline)
        self.budget = budget
        self._condition = Condition()
        self._state = HelperBrokerState.OPEN
        self._ingress_sealed = False
        self._active_requests = 0
        self._had_inflight_at_seal = False
        self._listener: socket.socket | None = None
        self._client: socket.socket | None = None
        self._thread: Thread | None = None
        self._token: str | None = None
        self._proof: HelperSettlementProof | None = None
        self._last_call_id = 0
        self._call_failed = False
        self._network_urls: list[tuple[str, str]] = []
        self._apex_hostname = _diagnostic_apex_hostname(apex_hostname)
        self._diagnostic_phase = "startup"
        self._diagnostic_origin = time.monotonic()
        self._diagnostic_digest_key = secrets.token_bytes(32)
        self._diagnostic_trace: list[HelperCallDiagnostic] = []
        self._diagnostic_trace_dropped = 0

    @property
    def state(self) -> HelperBrokerState:
        with self._condition:
            return self._state

    @property
    def settlement_proof(self) -> HelperSettlementProof | None:
        with self._condition:
            return self._proof

    @property
    def network_urls(self) -> tuple[str, ...]:
        """Return bounded host-only evidence of URLs requested by the package."""

        with self._condition:
            phase = self._diagnostic_phase
            return tuple(
                url for observed_phase, url in self._network_urls
                if observed_phase == phase
            )

    def reset_network_urls(self) -> None:
        """Start a fresh observation window for a lifecycle phase."""

        with self._condition:
            self._network_urls.clear()

    @property
    def diagnostic_trace(self) -> tuple[dict[str, object], ...]:
        """Return the invocation-only bounded trace without raw targets."""

        with self._condition:
            rows = [item.as_dict() for item in self._diagnostic_trace]
            dropped = self._diagnostic_trace_dropped
        if dropped:
            rows = rows[: _DIAGNOSTIC_TRACE_LIMIT - 1]
            rows.append(
                {
                    "phase": "trace",
                    "call_index": 0,
                    "method": "trace.overflow",
                    "target_sha256": None,
                    "target_class": None,
                    "route_id": None,
                    "requested_timeout_seconds": None,
                    "effective_timeout_seconds": None,
                    "started_ms": 0,
                    "finished_ms": 0,
                    "elapsed_ms": 0,
                    "result": "dropped",
                    "error_kind": None,
                    "http_status": None,
                    "content_type": None,
                    "body_bytes": dropped,
                }
            )
        return tuple(rows)

    def set_diagnostic_phase(self, phase: str) -> None:
        """Label subsequent helper calls with one host-owned lifecycle phase."""

        if not isinstance(phase, str) or not phase or len(phase) > 64:
            raise ValueError("helper diagnostic phase must be bounded text")
        if not all(character.isalnum() or character in "._-" for character in phase):
            raise ValueError("helper diagnostic phase contains invalid characters")
        with self._condition:
            self._diagnostic_phase = phase

    def listen(self, directory: str | Path) -> HelperEndpoint:
        root = Path(os.path.abspath(os.fspath(Path(directory).expanduser())))
        root.mkdir(mode=0o711, parents=True, exist_ok=False)
        if root.is_symlink() or not root.is_dir():
            raise HelperSettlementError("helper endpoint root is not a plain directory")
        path = root / "helper.sock"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(os.fspath(path))
            os.chmod(path, 0o666)
            listener.listen(1)
        except BaseException:
            listener.close()
            raise
        token = secrets.token_urlsafe(32)
        with self._condition:
            if self._listener is not None or self._ingress_sealed:
                listener.close()
                raise RuntimeError("helper broker endpoint already exists")
            self._listener = listener
            self._token = token
            listener.settimeout(0.1)
            thread = Thread(
                target=self._serve,
                name=f"site-ai-helper-{self.broker_id}",
                daemon=True,
            )
            self._thread = thread
            thread.start()
        return HelperEndpoint(self.broker_id, path, token)

    def seal(self) -> None:
        with self._condition:
            if self._ingress_sealed:
                return
            self._ingress_sealed = True
            if self._state is HelperBrokerState.OPEN:
                self._state = HelperBrokerState.SEALED
            self._had_inflight_at_seal = self._active_requests != 0
            listener, self._listener = self._listener, None
            client = self._client
            active = self._active_requests != 0
            self._condition.notify_all()
        failures: list[BaseException] = []
        _capture(failures, self.backend.close_ingress)
        _close_socket(listener)
        if client is not None:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if active:
            _capture(failures, self.backend.cancel)
        if failures:
            self._poison()
        _raise_failures("helper ingress sealing failed", failures)

    def prove_settled(self, *, timeout: float) -> HelperSettlementProof:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise TypeError("helper drain timeout must be numeric")
        with self._condition:
            if self._proof is not None:
                return self._require_settled(self._proof)
        deadline = time.monotonic() + max(0.0, float(timeout))
        failures: list[BaseException] = []
        _capture(failures, self.seal)
        if failures:
            self._poison()
        thread = self._thread
        if thread is not None:
            thread.join(max(0.0, deadline - time.monotonic()))
        with self._condition:
            unsettled = (
                thread is not None and thread.is_alive()
            ) or self._active_requests != 0
        if unsettled:
            try:
                self.backend.cancel()
            except BaseException as exc:
                self._poison()
                raise HelperBackendTerminationUnknown(
                    "helper backend cancellation could not be proved"
                ) from exc
            if thread is not None:
                thread.join(max(0.0, deadline - time.monotonic()))
        remaining = max(0.0, deadline - time.monotonic())
        try:
            backend_proof = self.backend.prove_settled(timeout=remaining)
        except HelperBackendTerminationUnknown:
            self._poison()
            raise
        except BaseException as exc:
            self._poison()
            raise HelperBackendTerminationUnknown(
                "helper backend settlement could not be proved"
            ) from exc
        if not isinstance(backend_proof, HelperBackendProof):
            self._poison()
            raise HelperBackendTerminationUnknown(
                "helper backend returned no verifiable settlement proof"
            )
        if backend_proof.backend_id != self.backend.backend_id:
            self._poison()
            raise HelperBackendTerminationUnknown(
                "helper backend settlement identity changed"
            )
        with self._condition:
            stopped = thread is None or not thread.is_alive()
            if not stopped or self._active_requests:
                self._state = HelperBrokerState.POISONED
                raise HelperBackendTerminationUnknown(
                    "helper RPC backend remained active after cancellation"
                )
            proof = HelperSettlementProof(
                broker_id=self.broker_id,
                backend_id=backend_proof.backend_id,
                ingress_sealed=self._ingress_sealed,
                rpc_thread_stopped=stopped,
                active_requests=self._active_requests,
                had_inflight_at_seal=self._had_inflight_at_seal,
                call_failed=self._call_failed,
            )
            self._proof = proof
            self._state = HelperBrokerState.PROVED
            return self._require_settled(proof)

    def close(self) -> None:
        failures: list[BaseException] = []
        _capture(failures, self.seal)
        with self._condition:
            listener, self._listener = self._listener, None
            client, self._client = self._client, None
            if self._state is not HelperBrokerState.POISONED:
                self._state = HelperBrokerState.CLOSED
            self._condition.notify_all()
        _close_socket(listener)
        _close_socket(client)
        _capture(failures, self.backend.close)
        _raise_failures("helper broker cleanup failed", failures)

    def _serve(self) -> None:
        listener = self._listener
        if listener is None:
            return
        client: socket.socket | None = None
        try:
            client = self._accept(listener)
            if client is None:
                return
            client.settimeout(_remaining(self.deadline))
            with self._condition:
                if self._state is not HelperBrokerState.OPEN:
                    return
                self._client = client
            hello = _recv_frame(client, self.budget)
            if hello != {
                "op": "hello",
                "version": _PROTOCOL_VERSION,
                "token": self._token,
            }:
                raise HelperRpcError("invalid helper endpoint capability")
            _send_frame(
                client,
                {"ok": True, "version": _PROTOCOL_VERSION},
                self.budget,
            )
            while True:
                request = _recv_frame(client, self.budget, allow_eof=True)
                if request is None:
                    return
                with self._condition:
                    if self._state is not HelperBrokerState.OPEN:
                        raise HelperClosed("helper ingress is sealed")
                    self._active_requests += 1
                try:
                    response = self._dispatch(request)
                    _send_frame(client, response, self.budget)
                finally:
                    with self._condition:
                        self._active_requests -= 1
                        self._condition.notify_all()
        except HelperClosed:
            return
        except BaseException:
            self._poison()
        finally:
            _close_socket(client)
            _close_socket(listener)
            with self._condition:
                self._client = None
                self._listener = None
                self._condition.notify_all()

    def _accept(self, listener: socket.socket) -> socket.socket | None:
        """Accept without relying on cross-thread ``close()`` as a wakeup."""

        while True:
            with self._condition:
                if self._state is not HelperBrokerState.OPEN:
                    return None
            if self.deadline <= time.monotonic():
                raise HelperRpcError("helper endpoint handshake timed out")
            try:
                client, _address = listener.accept()
                return client
            except socket.timeout:
                continue
            except OSError:
                with self._condition:
                    if self._state is not HelperBrokerState.OPEN:
                        return None
                raise

    def _dispatch(self, request: object) -> dict[str, object]:
        if not isinstance(request, dict) or set(request) != {
            "op",
            "id",
            "method",
            "parameters",
        }:
            raise HelperRpcError("invalid helper request envelope")
        if request.get("op") != "call":
            raise HelperRpcError("invalid helper request operation")
        call_id = request.get("id")
        if (
            isinstance(call_id, bool)
            or not isinstance(call_id, int)
            or call_id != self._last_call_id + 1
        ):
            raise HelperRpcError("helper call id is not monotonic")
        method = request.get("method")
        if not isinstance(method, str) or method not in HELPER_METHODS:
            raise HelperRpcError("unknown helper method")
        parameters = _decode_value(request.get("parameters"))
        if not isinstance(parameters, dict) or not all(
            isinstance(key, str) for key in parameters
        ):
            raise HelperRpcError("helper parameters must be an object")
        self._last_call_id = call_id
        network_url = parameters.get("url") if method in _NETWORK_HELPER_METHODS else None
        started = time.monotonic()
        with self._condition:
            diagnostic_phase = self._diagnostic_phase
        backend_timeout: float | None = None
        try:
            backend_timeout = _remaining(self.deadline)
            value = self.backend.invoke(
                method,
                parameters,
                timeout=backend_timeout,
                max_response_bytes=_success_value_budget(
                    call_id,
                    self.budget.remaining,
                ),
            )
            if _successful_network_result(network_url, value):
                # This remains in the host broker only. It is used by the
                # frozen validation gate and is never serialized to the model.
                with self._condition:
                    if len(self._network_urls) < 64:
                        self._network_urls.append(
                            (diagnostic_phase, network_url[:4096])
                        )
            self._record_diagnostic(
                phase=diagnostic_phase,
                call_id=call_id,
                method=method,
                parameters=parameters,
                backend_timeout=backend_timeout,
                started=started,
                result="ok",
                value=value,
            )
            return {
                "ok": True,
                "id": call_id,
                "value": _encode_value(value),
            }
        except HelperCallError as exc:
            self._record_diagnostic(
                phase=diagnostic_phase,
                call_id=call_id,
                method=method,
                parameters=parameters,
                backend_timeout=backend_timeout,
                started=started,
                result=exc.code,
                error=exc,
            )
            return {
                "ok": False,
                "id": call_id,
                "error": exc.code,
                "message": exc.public_message,
            }
        except BaseException as exc:
            self._record_diagnostic(
                phase=diagnostic_phase,
                call_id=call_id,
                method=method,
                parameters=parameters,
                backend_timeout=backend_timeout,
                started=started,
                result="platform_helper_failed",
                error=exc,
            )
            _LOGGER.error(
                "Site-AI helper backend call failed; method=%s error_kind=%s",
                method,
                type(exc).__name__,
            )
            self._poison()
            return {
                "ok": False,
                "id": call_id,
                "error": "platform_helper_failed",
                "message": "platform helper failed",
            }

    def _record_diagnostic(
        self,
        *,
        phase: str,
        call_id: int,
        method: str,
        parameters: Mapping[str, object],
        backend_timeout: float | None,
        started: float,
        result: str,
        value: object = None,
        error: BaseException | None = None,
    ) -> None:
        try:
            finished = time.monotonic()
            target_sha256, target_class = _diagnostic_target(
                parameters.get("url"),
                apex_hostname=self._apex_hostname,
                digest_key=self._diagnostic_digest_key,
            )
            requested_timeout = _diagnostic_timeout(parameters.get("timeout"))
            effective_timeout = _effective_diagnostic_timeout(
                requested_timeout,
                backend_timeout,
            )
            status, content_type, body_bytes = _diagnostic_response(value)
            item = HelperCallDiagnostic(
                phase=phase,
                call_index=call_id,
                method=method,
                target_sha256=target_sha256,
                target_class=target_class,
                route_id=_diagnostic_route_id(self.backend, method),
                requested_timeout_seconds=requested_timeout,
                effective_timeout_seconds=effective_timeout,
                started_ms=max(0, round((started - self._diagnostic_origin) * 1000)),
                finished_ms=max(0, round((finished - self._diagnostic_origin) * 1000)),
                elapsed_ms=max(0, round((finished - started) * 1000)),
                result=result[:64],
                error_kind=None if error is None else type(error).__name__[:100],
                http_status=status,
                content_type=content_type,
                body_bytes=body_bytes,
            )
        except BaseException as exc:
            _LOGGER.warning(
                "Site-AI helper diagnostic trace failed; error_kind=%s",
                type(exc).__name__,
            )
            return
        with self._condition:
            # Reserve one row for a fixed-size overflow summary.
            if len(self._diagnostic_trace) < _DIAGNOSTIC_TRACE_LIMIT - 1:
                self._diagnostic_trace.append(item)
            else:
                self._diagnostic_trace_dropped += 1

    def _poison(self) -> None:
        with self._condition:
            self._call_failed = True
            self._state = HelperBrokerState.POISONED
            self._condition.notify_all()

    @staticmethod
    def _require_settled(proof: HelperSettlementProof) -> HelperSettlementProof:
        if not proof.settled:
            raise HelperBackendTerminationUnknown(
                "helper RPC or backend settlement could not be proved"
            )
        return proof


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise HelperCallError("deadline_exceeded", "helper deadline exceeded")
    return remaining


def _successful_network_result(url: object, value: object) -> bool:
    if not isinstance(url, str) or not url or not isinstance(value, dict):
        return False
    status = value.get("status_code", value.get("http_status"))
    return (
        isinstance(status, int)
        and not isinstance(status, bool)
        and 200 <= status < 300
    )


def _diagnostic_apex_hostname(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("helper diagnostic apex hostname must be text or None")
    hostname = value.strip().rstrip(".").casefold()
    if len(hostname) > 253 or any(
        not label or len(label) > 63
        for label in hostname.split(".")
    ):
        raise ValueError("helper diagnostic apex hostname is invalid")
    return hostname


def _diagnostic_target(
    value: object,
    *,
    apex_hostname: str | None,
    digest_key: bytes,
) -> tuple[str | None, str | None]:
    if not isinstance(value, str) or not value:
        return None, None
    try:
        canonical = canonical_wire_url(value)
    except (TypeError, ValueError):
        canonical = value.strip()
    digest = hmac.new(
        digest_key,
        canonical.encode("utf-8", errors="surrogatepass"),
        hashlib.sha256,
    ).hexdigest()
    try:
        parsed = urlsplit(canonical)
        hostname = (parsed.hostname or "").rstrip(".").casefold()
        path = parsed.path.casefold()
    except (TypeError, ValueError):
        return digest, "invalid"
    if not hostname:
        origin_class = "invalid"
    elif apex_hostname is not None and (
        hostname == apex_hostname or hostname.endswith(f".{apex_hostname}")
    ):
        origin_class = "target_origin"
    else:
        origin_class = "cross_origin"
    suffix = path.rsplit("/", 1)[-1].rsplit(".", 1)
    extension = suffix[-1] if len(suffix) == 2 else ""
    if extension in {
        "avif",
        "gif",
        "jpeg",
        "jpg",
        "m4a",
        "mp3",
        "mp4",
        "png",
        "webm",
        "webp",
        "zip",
    }:
        path_class = "media"
    elif "/api/" in path or path.startswith("/api") or "/ajax/" in path:
        path_class = "api"
    elif "/tags/" in path or "/search" in path or "/listing" in path:
        path_class = "listing"
    elif any(segment.isdigit() for segment in path.split("/") if segment):
        path_class = "detail"
    elif path in {"", "/"}:
        path_class = "root"
    else:
        path_class = "other"
    return digest, f"{origin_class}:{path_class}"


def _diagnostic_timeout(value: object) -> float | None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        return None
    return round(float(value), 6)


def _effective_diagnostic_timeout(
    requested: float | None,
    backend: float | None,
) -> float | None:
    if backend is None or not math.isfinite(backend) or backend <= 0:
        return None
    return round(min(float(backend), requested) if requested is not None else float(backend), 6)


def _diagnostic_route_id(backend: object, method: str) -> str | None:
    value: object = None
    resolver = getattr(backend, "diagnostic_route_id", None)
    try:
        if callable(resolver):
            value = resolver(method)
        else:
            value = getattr(backend, "route_id", None)
    except BaseException:
        return None
    if not isinstance(value, str) or not value or len(value) > 64:
        return None
    if _DIAGNOSTIC_ROUTE_RE.fullmatch(value) is None:
        return None
    return value


def _diagnostic_response(
    value: object,
) -> tuple[int | None, str | None, int | None]:
    if not isinstance(value, Mapping):
        return None, None, None
    status = value.get("status_code", value.get("http_status"))
    if isinstance(status, bool) or not isinstance(status, int):
        status = None
    content_type = _diagnostic_content_type(value.get("content_type"))
    body = value.get("body")
    body_bytes = len(body) if isinstance(body, bytes) else None
    return status, content_type, body_bytes


def _diagnostic_content_type(value: object) -> str | None:
    """Keep only a bounded MIME token from an untrusted response header."""

    if not isinstance(value, str):
        return None
    token = value.split(";", 1)[0].strip().casefold()
    if len(token) > 127 or _DIAGNOSTIC_MIME_RE.fullmatch(token) is None:
        return None
    return token


def _success_value_budget(call_id: int, remaining: int) -> int:
    envelope = _json_bytes({"ok": True, "id": call_id, "value": None})
    available = remaining - (len(envelope) - len(b"null"))
    if available <= 0:
        raise HelperCallError(
            "rpc_limit",
            "helper response budget is exhausted",
        )
    return available


def _json_bytes(message: object) -> bytes:
    return json.dumps(
        message,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _send_frame(
    channel: socket.socket,
    message: object,
    budget: InvocationRpcBudget,
) -> None:
    payload = _json_bytes(message)
    budget.consume(len(payload))
    channel.sendall(_HEADER.pack(len(payload)) + payload)


def _recv_frame(
    channel: socket.socket,
    budget: InvocationRpcBudget,
    *,
    allow_eof: bool = False,
) -> object | None:
    try:
        header = _recv_exact(channel, _HEADER.size)
    except EOFError:
        if allow_eof:
            return None
        raise
    (size,) = _HEADER.unpack(header)
    budget.consume(size)
    payload = _recv_exact(channel, size)
    try:
        return json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HelperRpcError("helper RPC contains invalid JSON") from exc


def _recv_exact(channel: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = channel.recv(remaining)
        if not chunk:
            if not chunks:
                raise EOFError
            raise HelperRpcError("helper channel closed mid-frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _close_socket(channel: socket.socket | None) -> None:
    if channel is None:
        return
    try:
        channel.close()
    except OSError:
        pass


def _capture(failures: list[BaseException], operation: Callable[[], object]) -> None:
    try:
        operation()
    except BaseException as exc:
        failures.append(exc)


def _raise_failures(message: str, failures: list[BaseException]) -> None:
    if not failures:
        return
    if len(failures) == 1:
        failure = failures[0]
        raise failure.with_traceback(failure.__traceback__)
    if all(isinstance(failure, Exception) for failure in failures):
        raise ExceptionGroup(
            message,
            [failure for failure in failures if isinstance(failure, Exception)],
        )
    raise BaseExceptionGroup(message, failures)


__all__ = [
    "HELPER_METHODS",
    "HelperBackendProof",
    "HelperBackendTerminationUnknown",
    "HelperCallDiagnostic",
    "HelperBrokerState",
    "HelperCallError",
    "HelperClosed",
    "HelperEndpoint",
    "HelperLimitExceeded",
    "HelperRpcError",
    "HelperSettlementError",
    "HelperSettlementProof",
    "InvocationHelperBroker",
    "InvocationRpcBudget",
    "TransactionHelperBackend",
    "TransactionHelperFactory",
]
