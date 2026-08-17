"""Production business semantics behind the invocation helper RPC.

Network fetches are intentionally memory-only.  Durable operations are
delegated to a transaction store that is constructed from the current
``BrokeredTransaction``; there is no Session factory or commit method here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from http.cookiejar import CookieJar
import json
import math
from threading import Lock
import time
from typing import Protocol
from urllib.parse import urljoin, urlsplit
from urllib.request import Request as UrlRequest
from uuid import uuid4

from webarchiver.artifact_locator import unpack_artifact_id
from webarchiver.capture.global_politeness import canonical_apex_hostname
from webarchiver.capture_identity import (
    CAPTURE_TIMEOUT_MAX_SECONDS,
    capture_finished_at,
    unpack_capture_id,
)
from webarchiver.capture.network_policy import require_http_url_syntax
from webarchiver.capture.politeness import RateLimitDeferred, Throttle, apex_throttle
from webarchiver.capture.request_cost import request_cost_for_url
from webarchiver.route_packages.execution_context import ExecutionFence
from webarchiver.route_packages.gates import DataTransactionFence
from webarchiver.site_ai.db_broker import _encode_value
from webarchiver.site_ai.db_broker_transaction import BrokeredTransaction
from webarchiver.site_ai.helper_rpc import (
    HelperBackendEffect,
    HelperBackendProof,
    HelperCallError,
    TransactionHelperBackend,
    _HELPER_BACKEND_EFFECT_ISSUER,
)
from webarchiver.site_ai.http_cookies import decode_cookie_jar, encode_cookie_jar
from webarchiver.url_identity import canonical_wire_url


@dataclass(frozen=True, slots=True)
class FetchRequest:
    url: str
    method: str
    body: bytes
    content_type: str | None
    headers: Mapping[str, str]
    cookies: tuple[Mapping[str, object], ...] = ()


@dataclass(frozen=True, slots=True)
class FetchResult:
    body: bytes
    status_code: int | None
    content_type: str | None
    final_url: str
    headers: Mapping[str, str]
    cookies: tuple[Mapping[str, object], ...] = ()

    def as_wire(self) -> dict[str, object]:
        return {
            "body": self.body,
            "status_code": self.status_code,
            "content_type": self.content_type,
            "final_url": self.final_url,
            "headers": dict(self.headers),
            "cookies": [dict(cookie) for cookie in self.cookies],
        }


@dataclass(frozen=True, slots=True)
class ArchiveRequest:
    url: str
    method: str
    body: bytes
    content_type: str | None
    elapsed_ns: int | None = None
    finished_at: datetime | None = None
    headers: Mapping[str, str] = field(default_factory=dict)


class TransactionHelperStore(Protocol):
    """Durable effects on the invocation's already-open root transaction."""

    def ensure_crawl_plan(self, entrypoint: str, interval_seconds: int) -> int: ...

    def submit_url(self, url: str) -> int: ...

    def store_artifact(self, data: bytes, content_type: str | None) -> int: ...

    def archive_capture(
        self,
        request: ArchiveRequest,
        response: FetchResult,
    ) -> Mapping[str, object]: ...


TransactionHelperStoreFactory = Callable[
    [BrokeredTransaction, Mapping[str, object], int],
    TransactionHelperStore,
]


class BrowserTransport(Protocol):
    """Bounded, cancellable browser worker for one invocation."""

    @property
    def backend_id(self) -> str: ...

    def fetch(
        self,
        url: str,
        *,
        timeout: float,
        max_response_bytes: int,
        url_validator: Callable[[str], None],
    ) -> FetchResult: ...

    def close_ingress(self) -> None: ...

    def cancel(self) -> None: ...

    def prove_settled(self, *, timeout: float) -> bool: ...

    def close(self) -> None: ...


BrowserTransportFactory = Callable[..., BrowserTransport]


class HttpTransport(Protocol):
    """One-hop HTTP worker transport owned by a single invocation."""

    @property
    def backend_id(self) -> str: ...

    def fetch(
        self,
        request: FetchRequest,
        *,
        timeout: float,
        max_response_bytes: int,
    ) -> FetchResult: ...

    def close_ingress(self) -> None: ...

    def cancel(self) -> None: ...

    def prove_settled(self, *, timeout: float) -> bool: ...

    def close(self) -> None: ...


HttpTransportFactory = Callable[..., HttpTransport]


class ProductionHelperBackend(TransactionHelperBackend):
    """Strict one-call/one-effect implementation used by the RPC broker."""

    def __init__(
        self,
        *,
        store: TransactionHelperStore,
        http: HttpTransport,
        browser: BrowserTransport,
        throttle: Throttle,
        authorization: ExecutionFence,
        parent_data_transaction_fence: DataTransactionFence | None = None,
        apex_domain_id: int | None = None,
    ) -> None:
        for label, value in (
            ("store", store),
            ("http", http),
            ("browser", browser),
            ("throttle", throttle),
            ("authorization", authorization),
        ):
            if value is None:
                raise TypeError(f"production helper {label} is required")
        self.store = store
        self.http = http
        self.browser = browser
        self.throttle = throttle
        self.authorization = authorization
        if parent_data_transaction_fence is not None and not isinstance(
            parent_data_transaction_fence,
            DataTransactionFence,
        ):
            raise TypeError(
                "parent_data_transaction_fence must be a DataTransactionFence"
            )
        self.parent_data_transaction_fence = parent_data_transaction_fence
        if apex_domain_id is not None and (
            isinstance(apex_domain_id, bool)
            or not isinstance(apex_domain_id, int)
            or not -(1 << 31) <= apex_domain_id <= (1 << 31) - 1
        ):
            raise TypeError("production helper apex identifier is invalid")
        self.apex_domain_id = apex_domain_id
        self._backend_id = (
            f"helper-{uuid4().hex}:{http.backend_id}:{browser.backend_id}"
        )
        self._lock = Lock()
        self._sealed = False
        self._pending_host_effect: HelperBackendEffect | None = None

    @property
    def backend_id(self) -> str:
        return self._backend_id

    def diagnostic_route_id(self, method: str) -> str | None:
        """Return an opaque route class for the host-only invocation trace."""

        if method in {"http.get", "http.post", "archive_capture"}:
            value = getattr(self.http, "route_id", None)
            return value if isinstance(value, str) else None
        if method == "browser.fetch":
            value = getattr(self.browser, "route_id", None)
            return value if isinstance(value, str) else "browser:direct"
        return None

    def invoke(
        self,
        method: str,
        parameters: Mapping[str, object],
        *,
        timeout: float,
        max_response_bytes: int,
    ) -> object:
        with self._lock:
            if self._sealed:
                raise HelperCallError("helper_closed", "helper ingress is closed")
            if self._pending_host_effect is not None:
                raise RuntimeError("production helper effect was not consumed")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise HelperCallError("deadline_exceeded", "helper deadline exceeded")
        if (
            isinstance(max_response_bytes, bool)
            or not isinstance(max_response_bytes, int)
            or max_response_bytes <= 0
        ):
            raise HelperCallError("rpc_limit", "helper response budget is exhausted")

        if method == "http.get":
            request = _http_request(parameters, method="GET")
            request_timeout = _requested_timeout(parameters, timeout)
            response = self._fetch_http(
                request,
                timeout=request_timeout,
                max_response_bytes=max_response_bytes,
            )
            value: object = response.as_wire()
            host_effect = _network_host_effect(method, request, response)
        elif method == "http.post":
            request = _http_request(parameters, method="POST")
            request_timeout = _requested_timeout(parameters, timeout)
            response = self._fetch_http(
                request,
                timeout=request_timeout,
                max_response_bytes=max_response_bytes,
            )
            value = response.as_wire()
            host_effect = _network_host_effect(method, request, response)
        elif method == "browser.fetch":
            _exact_keys(parameters, {"url", "timeout"})
            url = _public_url(parameters.get("url"))
            request_timeout = _requested_timeout(parameters, timeout)
            self.authorization.assert_active()
            self._reserve(
                url,
                deadline=time.monotonic() + request_timeout,
            )
            self.authorization.assert_active()
            result = self.browser.fetch(
                url,
                timeout=request_timeout,
                max_response_bytes=max_response_bytes,
                url_validator=require_http_url_syntax,
            )
            self.authorization.assert_active()
            response = _checked_fetch_result(
                result,
                max_response_bytes=max_response_bytes,
            )
            value = response.as_wire()
            host_effect = _network_host_effect(
                method,
                FetchRequest(url, "GET", b"", None, {}),
                response,
            )
        elif method == "submit_url":
            _exact_keys(parameters, {"url"})
            url = _public_url(parameters.get("url"))
            self.authorization.assert_active()
            value = _database_identifier(self.store.submit_url(url))
            self.authorization.assert_active()
            host_effect = HelperBackendEffect(
                method=method,
                requested_url=url,
                submitted_url_id=value,
                apex_domain_id=self.apex_domain_id,
                issuer=_HELPER_BACKEND_EFFECT_ISSUER,
            )
        elif method == "ensure_crawl_plan":
            _exact_keys(parameters, {"entrypoint", "interval_seconds"})
            entrypoint = _plan_entrypoint(parameters.get("entrypoint"))
            interval_seconds = _plan_interval(parameters.get("interval_seconds"))
            self.authorization.assert_active()
            value = _database_identifier(
                self.store.ensure_crawl_plan(entrypoint, interval_seconds)
            )
            self.authorization.assert_active()
            host_effect = HelperBackendEffect(
                method=method,
                plan_id=value,
                entrypoint=entrypoint,
                interval_seconds=interval_seconds,
                apex_domain_id=self.apex_domain_id,
                issuer=_HELPER_BACKEND_EFFECT_ISSUER,
            )
        elif method == "store_artifact":
            _exact_keys(parameters, {"data", "content_type"})
            data = parameters.get("data")
            content_type = parameters.get("content_type")
            if not isinstance(data, bytes):
                raise HelperCallError(
                    "invalid_arguments", "artifact data must be bytes"
                )
            if content_type is not None and not isinstance(content_type, str):
                raise HelperCallError(
                    "invalid_arguments",
                    "artifact content type must be a string or null",
                )
            self.authorization.assert_active()
            value = _artifact_identifier(
                self.store.store_artifact(data, content_type)
            )
            self.authorization.assert_active()
            host_effect = HelperBackendEffect(
                method=method,
                content_type=content_type,
                response_body=data,
                artifact_id=value,
                apex_domain_id=self.apex_domain_id,
                issuer=_HELPER_BACKEND_EFFECT_ISSUER,
            )
        elif method == "archive_capture":
            request = _archive_request(parameters)
            request_timeout = _requested_timeout(parameters, timeout)
            started_ns = time.monotonic_ns()
            response = self._fetch_http(
                FetchRequest(
                    request.url,
                    request.method,
                    request.body,
                    request.content_type,
                    request.headers,
                ),
                timeout=request_timeout,
                max_response_bytes=max_response_bytes,
            )
            elapsed_ns = time.monotonic_ns() - started_ns
            finished_at = datetime.now(UTC)
            self.authorization.assert_active()
            value = dict(
                self.store.archive_capture(
                    replace(
                        request,
                        elapsed_ns=elapsed_ns,
                        finished_at=finished_at,
                    ),
                    response,
                )
            )
            self.authorization.assert_active()
            host_effect = _archive_host_effect(
                method,
                request,
                response,
                value,
                apex_domain_id=self.apex_domain_id,
            )
        else:  # the RPC broker also enforces this allowlist
            raise HelperCallError("unknown_method", "unknown helper method")

        _require_wire_bound(
            value,
            max_response_bytes=max_response_bytes,
            durable=method
            in {
                "ensure_crawl_plan",
                "submit_url",
                "store_artifact",
                "archive_capture",
            },
        )
        with self._lock:
            if self._pending_host_effect is not None:
                raise RuntimeError("production helper effect was not consumed")
            self._pending_host_effect = host_effect
        return value

    def take_host_effect(self) -> HelperBackendEffect | None:
        """Transfer one exact successful effect into the host RPC ledger."""

        with self._lock:
            effect, self._pending_host_effect = self._pending_host_effect, None
        return effect

    def close_ingress(self) -> None:
        with self._lock:
            if self._sealed:
                return
            self._sealed = True
        failures: list[BaseException] = []
        for transport in (self.http, self.browser):
            try:
                transport.close_ingress()
            except BaseException as exc:
                failures.append(exc)
        _raise_failures("helper ingress sealing failed", failures)

    def cancel(self) -> None:
        failures: list[BaseException] = []
        for transport in (self.http, self.browser):
            try:
                transport.cancel()
            except BaseException as exc:
                failures.append(exc)
        _raise_failures("helper cancellation failed", failures)

    def prove_settled(self, *, timeout: float) -> HelperBackendProof:
        deadline = time.monotonic() + max(0.0, float(timeout))
        failures: list[BaseException] = []
        for label, transport in (("HTTP", self.http), ("browser", self.browser)):
            try:
                if (
                    transport.prove_settled(
                        timeout=max(0.0, deadline - time.monotonic())
                    )
                    is not True
                ):
                    raise RuntimeError(f"{label} backend did not settle")
            except BaseException as exc:
                failures.append(exc)
        _raise_failures("helper transports did not settle", failures)
        return HelperBackendProof(self.backend_id, True)

    def close(self) -> None:
        failures: list[BaseException] = []
        for operation in (self.cancel, self.http.close, self.browser.close):
            try:
                operation()
            except BaseException as exc:
                failures.append(exc)
        _raise_failures("production helper cleanup failed", failures)

    def _fetch_http(
        self,
        request: FetchRequest,
        *,
        timeout: float,
        max_response_bytes: int,
    ) -> FetchResult:
        deadline = time.monotonic() + timeout
        current = request
        visited: set[str] = set()
        redirect_bytes = 0
        cookies = decode_cookie_jar(())
        while True:
            current_url = _http_target_url(_public_url(current.url))
            if current_url in visited:
                raise HelperCallError("redirect_loop", "HTTP redirect loop detected")
            visited.add(current_url)
            redirect_bytes += len(current_url.encode("utf-8"))
            if redirect_bytes > max_response_bytes:
                raise HelperCallError(
                    "response_too_large",
                    "HTTP redirect chain exceeds rpc_bytes",
                )

            self.authorization.assert_active()
            self._reserve(current_url, deadline=deadline)
            self.authorization.assert_active()
            outgoing = replace(
                current,
                url=current_url,
                headers=_cookie_headers(current, cookies),
                cookies=encode_cookie_jar(cookies),
            )
            result = self.http.fetch(
                outgoing,
                timeout=_remaining_time(deadline),
                max_response_bytes=max_response_bytes,
            )
            self.authorization.assert_active()
            result = _checked_fetch_result(
                result,
                max_response_bytes=max_response_bytes,
            )
            cookies = decode_cookie_jar(result.cookies)
            result = replace(
                result,
                cookies=encode_cookie_jar(cookies),
            )
            _require_wire_bound(
                result.as_wire(),
                max_response_bytes=max_response_bytes,
            )

            location = _redirect_location(result)
            if current.method != "GET" or location is None:
                return replace(
                    result,
                    cookies=_public_cookie_wire(cookies),
                )
            target = _http_target_url(_public_url(urljoin(result.final_url, location)))
            current = FetchRequest(
                target,
                "GET",
                b"",
                None,
                _redirect_headers(current.headers, current.url, target),
            )

    def _reserve(self, url: str, *, deadline: float) -> None:
        try:
            decision = self.throttle.reserve(
                canonical_apex_hostname(url),
                cost=request_cost_for_url(url),
                execution_scope=self.authorization,
                parent_data_transaction_fence=(self.parent_data_transaction_fence),
                deadline_monotonic=deadline,
            )
        except Exception as exc:
            self.authorization.assert_active()
            raise HelperCallError(
                "rate_limit_unavailable",
                "helper rate-limit decision is unavailable",
            ) from exc
        self.authorization.assert_active()
        if not decision.allowed:
            raise HelperCallError(
                "rate_limited",
                f"helper request is rate limited for {decision.retry_after_seconds:.6f} seconds",
            ) from RateLimitDeferred(decision)


class ProductionHelperFactory:
    """Required production composition for a transaction-bound helper backend."""

    def __init__(
        self,
        *,
        store_factory: TransactionHelperStoreFactory,
        http_factory: HttpTransportFactory,
        browser_factory: BrowserTransportFactory,
        throttle_factory: Callable[[], Throttle] = apex_throttle,
    ) -> None:
        for label, factory in (
            ("store_factory", store_factory),
            ("http_factory", http_factory),
            ("browser_factory", browser_factory),
            ("throttle_factory", throttle_factory),
        ):
            if not callable(factory):
                raise TypeError(f"{label} must be callable")
        self.store_factory = store_factory
        self.http_factory = http_factory
        self.browser_factory = browser_factory
        self.throttle_factory = throttle_factory

    def __call__(
        self,
        transaction: BrokeredTransaction,
        limits: Mapping[str, object],
        authorization: ExecutionFence,
        apex_domain_id: int,
    ) -> TransactionHelperBackend:
        if not isinstance(transaction, BrokeredTransaction):
            raise TypeError("production helper requires BrokeredTransaction")
        if not callable(getattr(authorization, "assert_active", None)) or not callable(
            getattr(authorization, "quarantine", None)
        ):
            raise TypeError("production helper requires an ExecutionFence")
        authorization.assert_active()
        if (
            isinstance(apex_domain_id, bool)
            or not isinstance(apex_domain_id, int)
            or not -(1 << 31) <= apex_domain_id <= (1 << 31) - 1
        ):
            raise TypeError("production helper requires an INTEGER apex identifier")
        http: HttpTransport | None = None
        browser: BrowserTransport | None = None
        try:
            store = self.store_factory(transaction, limits, apex_domain_id)
            resources = transaction.resource_group
            http = self.http_factory(
                limits,
                resource_controller=resources.controller("http-"),
            )
            browser = self.browser_factory(
                limits,
                resource_controller=resources.controller("browser-"),
            )
            authorization.assert_active()
            return ProductionHelperBackend(
                store=store,
                http=http,
                browser=browser,
                throttle=self.throttle_factory(),
                authorization=authorization,
                parent_data_transaction_fence=(transaction.data_transaction_fence),
                apex_domain_id=apex_domain_id,
            )
        except BaseException as exc:
            failures: list[BaseException] = [exc]
            cleanup_failures: list[BaseException] = []
            for transport in (http, browser):
                if transport is not None:
                    try:
                        transport.close()
                    except BaseException as cleanup_error:
                        cleanup_failures.append(cleanup_error)
            if cleanup_failures:
                try:
                    authorization.quarantine(
                        _failure_cause(
                            "production helper construction cleanup failed",
                            cleanup_failures,
                        )
                    )
                except BaseException as quarantine_error:
                    cleanup_failures.append(quarantine_error)
            failures.extend(cleanup_failures)
            _raise_failures("production helper construction failed", failures)
            raise AssertionError("unreachable")


def _network_host_effect(
    method: str,
    request: FetchRequest,
    response: FetchResult,
) -> HelperBackendEffect:
    """Freeze one successful in-memory fetch before its wire value is returned."""

    if method not in {"http.get", "http.post", "browser.fetch"}:
        raise TypeError("network helper effect method is invalid")
    if not isinstance(request, FetchRequest) or not isinstance(response, FetchResult):
        raise TypeError("network helper effect is invalid")
    requested_url = canonical_wire_url(request.url)
    final_url = canonical_wire_url(response.final_url)
    headers = tuple((name, value) for name, value in request.headers.items())
    return HelperBackendEffect(
        method=method,
        requested_url=requested_url,
        final_url=final_url,
        request_headers=headers,
        status_code=response.status_code,
        content_type=response.content_type,
        response_body=response.body,
        issuer=_HELPER_BACKEND_EFFECT_ISSUER,
    )


def _archive_host_effect(
    method: str,
    request: ArchiveRequest,
    response: FetchResult,
    persisted: Mapping[str, object],
    *,
    apex_domain_id: int | None,
) -> HelperBackendEffect:
    """Bind exact fetch bytes and request headers to exact durable capture IDs."""

    if method != "archive_capture":
        raise TypeError("archive helper effect method is invalid")
    if not isinstance(request, ArchiveRequest) or not isinstance(response, FetchResult):
        raise TypeError("archive helper effect is invalid")
    if not isinstance(persisted, Mapping):
        raise TypeError("archive helper persistence evidence is invalid")
    kind = request.method.casefold()
    expected = {
        "capture_kind",
        "capture_id",
        "url_id",
        "artifact_id",
        "http_status",
        "content_type",
        "final_url",
        "finished_at",
    }
    if kind == "post":
        expected.update({"request_artifact_id", "response_artifact_id"})
    if kind not in {"get", "post"} or set(persisted) != expected:
        raise TypeError("archive helper persistence evidence is invalid")

    capture_kind = persisted.get("capture_kind")
    capture_id = _capture_identifier(persisted.get("capture_id"))
    url_id = _database_identifier(persisted.get("url_id"))
    artifact_id = _artifact_identifier(persisted.get("artifact_id"))
    request_artifact_id = (
        _artifact_identifier(persisted.get("request_artifact_id"))
        if kind == "post"
        else None
    )
    response_artifact_id = (
        _artifact_identifier(persisted.get("response_artifact_id"))
        if kind == "post"
        else None
    )
    finished_at = persisted.get("finished_at")
    try:
        decoded_finished_at = (
            capture_finished_at(capture_id) if capture_id is not None else None
        )
        decoded_slot = (
            unpack_capture_id(capture_id).generator_slot
            if capture_id is not None
            else None
        )
    except (TypeError, ValueError, OverflowError):
        decoded_finished_at = None
        decoded_slot = None
    if (
        capture_kind != kind
        or persisted.get("http_status") != response.status_code
        or not isinstance(finished_at, datetime)
        or finished_at.tzinfo is None
        or decoded_finished_at != finished_at.astimezone(UTC)
        or decoded_slot != 0
        or canonical_wire_url(persisted.get("final_url"))
        != canonical_wire_url(response.final_url)
        or (kind == "post" and response_artifact_id != artifact_id)
    ):
        raise TypeError("archive helper persistence evidence is invalid")
    persisted_content_type = persisted.get("content_type")
    if persisted_content_type is not None and not isinstance(
        persisted_content_type, str
    ):
        raise TypeError("archive helper persistence evidence is invalid")

    return HelperBackendEffect(
        method=method,
        requested_url=canonical_wire_url(request.url),
        final_url=canonical_wire_url(response.final_url),
        request_headers=tuple((name, value) for name, value in request.headers.items()),
        status_code=response.status_code,
        content_type=response.content_type,
        response_body=response.body,
        artifact_id=artifact_id,
        capture_kind=kind,
        capture_id=capture_id,
        url_id=url_id,
        request_artifact_id=request_artifact_id,
        response_artifact_id=response_artifact_id,
        apex_domain_id=apex_domain_id,
        persisted_finished_at=finished_at,
        issuer=_HELPER_BACKEND_EFFECT_ISSUER,
    )


def _http_request(parameters: Mapping[str, object], *, method: str) -> FetchRequest:
    _exact_keys(
        parameters,
        {"url", "method", "body", "content_type", "headers", "timeout"},
    )
    if parameters.get("method") != method:
        raise HelperCallError("invalid_arguments", "HTTP helper method differs")
    url = _public_url(parameters.get("url"))
    body = parameters.get("body")
    content_type = parameters.get("content_type")
    headers = parameters.get("headers")
    if not isinstance(body, bytes):
        raise HelperCallError("invalid_arguments", "HTTP body must be bytes")
    if method == "GET" and body:
        raise HelperCallError("invalid_arguments", "HTTP GET cannot have a body")
    if content_type is not None and not isinstance(content_type, str):
        raise HelperCallError(
            "invalid_arguments", "content type must be a string or null"
        )
    if content_type is not None and not _valid_header_value(content_type):
        raise HelperCallError("invalid_arguments", "content type is invalid")
    if method == "GET" and content_type is not None:
        raise HelperCallError(
            "invalid_arguments", "HTTP GET cannot have a content type"
        )
    if not isinstance(headers, dict) or not all(
        isinstance(name, str) and isinstance(value, str)
        for name, value in headers.items()
    ):
        raise HelperCallError("invalid_arguments", "headers must be a string mapping")
    normalized_headers = _validated_headers(headers)
    if method == "POST" and content_type is not None:
        if any(name.casefold() == "content-type" for name in normalized_headers):
            raise HelperCallError(
                "invalid_arguments",
                "content type must be supplied only once",
            )
        normalized_headers["Content-Type"] = content_type
    return FetchRequest(url, method, body, content_type, normalized_headers)


def _archive_request(parameters: Mapping[str, object]) -> ArchiveRequest:
    _exact_keys(
        parameters,
        {"url", "method", "body", "content_type", "headers", "timeout"},
    )
    url = _public_url(parameters.get("url"))
    method = parameters.get("method")
    body = parameters.get("body")
    content_type = parameters.get("content_type")
    headers = parameters.get("headers")
    if method not in {"GET", "POST"}:
        raise HelperCallError("invalid_arguments", "archive method must be GET or POST")
    if not isinstance(body, bytes):
        raise HelperCallError("invalid_arguments", "archive body must be bytes")
    if content_type is not None and not isinstance(content_type, str):
        raise HelperCallError(
            "invalid_arguments",
            "archive content type must be a string or null",
        )
    if content_type is not None and not _valid_header_value(content_type):
        raise HelperCallError("invalid_arguments", "archive content type is invalid")
    if not isinstance(headers, dict) or not all(
        isinstance(name, str) and isinstance(value, str)
        for name, value in headers.items()
    ):
        raise HelperCallError(
            "invalid_arguments",
            "archive headers must be a string mapping",
        )
    if method == "GET" and (body or content_type is not None):
        raise HelperCallError(
            "invalid_arguments",
            "archive GET cannot have a request body or content type",
        )
    if method == "POST" and not content_type:
        content_type = "application/octet-stream"
    normalized_headers = _validated_headers(headers)
    if any(name.casefold() == "content-type" for name in normalized_headers):
        raise HelperCallError(
            "invalid_arguments",
            "archive content type must be supplied only once",
        )
    if content_type is not None:
        normalized_headers["Content-Type"] = content_type
    return ArchiveRequest(
        url,
        method,
        body,
        content_type,
        headers=normalized_headers,
    )


def _requested_timeout(parameters: Mapping[str, object], remaining: float) -> float:
    value = parameters.get("timeout")
    if value is None:
        return min(float(remaining), float(CAPTURE_TIMEOUT_MAX_SECONDS))
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise HelperCallError(
            "invalid_arguments", "timeout must be finite and positive"
        )
    if float(value) > CAPTURE_TIMEOUT_MAX_SECONDS:
        raise HelperCallError(
            "invalid_arguments",
            f"timeout must not exceed {CAPTURE_TIMEOUT_MAX_SECONDS} seconds",
        )
    return min(
        float(value),
        float(remaining),
        float(CAPTURE_TIMEOUT_MAX_SECONDS),
    )


def _plan_entrypoint(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > 200
        or not value.isprintable()
    ):
        raise HelperCallError(
            "invalid_arguments", "plan entrypoint must be bounded canonical text"
        )
    return value


def _plan_interval(value: object) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= 2_147_483_647
    ):
        raise HelperCallError(
            "invalid_arguments", "plan interval must be a positive INTEGER"
        )
    return value


def _public_url(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise HelperCallError("invalid_arguments", "URL must be a non-empty string")
    if any(
        character == "\\"
        or character.isspace()
        or ord(character) < 0x20
        or 0x7F <= ord(character) <= 0x9F
        for character in value
    ):
        raise HelperCallError("blocked_url", "URL is not an allowed public target")
    try:
        require_http_url_syntax(value)
    except Exception as exc:
        raise HelperCallError(
            "blocked_url", "URL is not an allowed public target"
        ) from exc
    return value


def _checked_fetch_result(
    value: object,
    *,
    max_response_bytes: int,
) -> FetchResult:
    if not isinstance(value, FetchResult):
        raise TypeError("helper transport must return FetchResult")
    if not isinstance(value.body, bytes):
        raise TypeError("helper transport returned a non-bytes body")
    if value.status_code is not None and (
        isinstance(value.status_code, bool)
        or not isinstance(value.status_code, int)
        or not 100 <= value.status_code <= 599
    ):
        raise TypeError("helper transport returned an invalid HTTP status")
    if value.content_type is not None and not isinstance(value.content_type, str):
        raise TypeError("helper transport returned an invalid content type")
    if value.content_type is not None and not _valid_header_value(value.content_type):
        raise TypeError("helper transport returned an invalid content type")
    if not isinstance(value.final_url, str) or not value.final_url:
        raise TypeError("helper transport returned an invalid final URL")
    if not isinstance(value.headers, Mapping) or not all(
        isinstance(name, str)
        and isinstance(item, str)
        and _valid_header_name(name)
        and _valid_header_value(item)
        for name, item in value.headers.items()
    ):
        raise TypeError("helper transport returned invalid headers")
    if not isinstance(value.cookies, tuple) or not all(
        isinstance(cookie, Mapping) and all(isinstance(name, str) for name in cookie)
        for cookie in value.cookies
    ):
        raise TypeError("helper transport returned invalid cookies")
    require_http_url_syntax(value.final_url)
    _require_wire_bound(value.as_wire(), max_response_bytes=max_response_bytes)
    return value


def _require_wire_bound(
    value: object,
    *,
    max_response_bytes: int,
    durable: bool = False,
) -> None:
    try:
        encoded = json.dumps(
            _encode_value(value),
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise TypeError("helper result is not serializable") from exc
    if len(encoded) > max_response_bytes:
        if durable:
            raise RuntimeError(
                "durable helper result exceeds the invocation RPC budget"
            )
        raise HelperCallError(
            "response_too_large",
            "helper response exceeds rpc_bytes",
        )


def _validated_headers(headers: Mapping[str, str]) -> dict[str, str]:
    forbidden = frozenset(
        {
            "connection",
            "content-length",
            "host",
            "keep-alive",
            "proxy-connection",
            "te",
            "trailer",
            "transfer-encoding",
            "upgrade",
        }
    )
    normalized: dict[str, str] = {}
    seen: set[str] = set()
    for name, value in headers.items():
        folded = name.casefold()
        if (
            not _valid_header_name(name)
            or not _valid_header_value(value)
            or folded in forbidden
            or folded in seen
        ):
            raise HelperCallError(
                "invalid_arguments",
                "HTTP headers contain an invalid name or value",
            )
        seen.add(folded)
        normalized[name] = value
    return normalized


def _valid_header_name(value: str) -> bool:
    token_punctuation = frozenset("!#$%&'*+-.^_`|~")
    return bool(
        value
        and value.isascii()
        and all(
            character.isalnum() or character in token_punctuation for character in value
        )
    )


def _valid_header_value(value: str) -> bool:
    return not any(
        ord(character) < 0x20 or 0x7F <= ord(character) <= 0x9F for character in value
    )


def _remaining_time(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise HelperCallError("timeout", "HTTP helper timed out")
    return remaining


def _http_target_url(url: str) -> str:
    parts = urlsplit(url)
    return parts._replace(fragment="").geturl()


def _redirect_location(result: FetchResult) -> str | None:
    if result.status_code not in {301, 302, 303, 307, 308}:
        return None
    for name, value in result.headers.items():
        if name.casefold() == "location":
            if not value:
                return None
            return value
    return None


def _redirect_headers(
    headers: Mapping[str, str],
    source_url: str,
    target_url: str,
) -> dict[str, str]:
    same_origin = _origin(source_url) == _origin(target_url)
    blocked = {"host", "content-length"}
    if not same_origin:
        blocked.update({"authorization", "cookie", "proxy-authorization"})
    return {
        name: value for name, value in headers.items() if name.casefold() not in blocked
    }


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    scheme = parts.scheme.casefold()
    host = (parts.hostname or "").rstrip(".").casefold()
    port = parts.port or (443 if scheme == "https" else 80)
    return scheme, host, port


def _cookie_headers(request: FetchRequest, cookies: CookieJar) -> dict[str, str]:
    headers = dict(request.headers)
    probe = UrlRequest(request.url)
    cookies.add_cookie_header(probe)
    admitted = probe.get_header("Cookie")
    if not admitted:
        return headers
    existing_name = next(
        (name for name in headers if name.casefold() == "cookie"),
        None,
    )
    if existing_name is None:
        headers["Cookie"] = admitted
        return headers
    authored = _cookie_pairs(headers.pop(existing_name))
    authored.update(_cookie_pairs(admitted))
    headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in authored.items())
    return headers


def _public_cookie_wire(cookies: CookieJar) -> tuple[dict[str, object], ...]:
    """Drop worker-only CookieJar metadata from package-visible results."""

    result: list[dict[str, object]] = []
    for cookie in cookies:
        value: dict[str, object] = {
            "name": cookie.name,
            "value": cookie.value or "",
            "domain": cookie.domain,
            "path": cookie.path,
            "secure": bool(cookie.secure),
            "httpOnly": bool(
                cookie.has_nonstandard_attr("HttpOnly")
                or cookie.has_nonstandard_attr("httponly")
            ),
        }
        if cookie.expires is not None:
            value["expires"] = int(cookie.expires)
        result.append(value)
    return tuple(result)


def _cookie_pairs(value: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in value.split(";"):
        name, separator, content = item.strip().partition("=")
        if separator and name:
            result[name] = content
    return result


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


def _failure_cause(
    message: str,
    failures: list[BaseException],
) -> BaseException:
    if len(failures) == 1:
        return failures[0]
    if all(isinstance(failure, Exception) for failure in failures):
        return ExceptionGroup(
            message,
            [failure for failure in failures if isinstance(failure, Exception)],
        )
    return BaseExceptionGroup(message, list(failures))


def _database_identifier(value: object) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not -(1 << 63) <= value <= (1 << 63) - 1
    ):
        raise TypeError("transaction helper store returned an invalid identifier")
    return value


def _capture_identifier(value: object) -> int:
    try:
        unpack_capture_id(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise TypeError(
            "transaction helper store returned an invalid Capture identifier"
        ) from exc
    return value  # type: ignore[return-value]


def _artifact_identifier(value: object) -> int:
    try:
        unpack_artifact_id(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise TypeError(
            "transaction helper store returned an invalid Artifact identifier"
        ) from exc
    return value  # type: ignore[return-value]


def _exact_keys(value: Mapping[str, object], expected: set[str]) -> None:
    if set(value) != expected:
        raise HelperCallError("invalid_arguments", "helper arguments are invalid")


__all__ = [
    "ArchiveRequest",
    "BrowserTransport",
    "BrowserTransportFactory",
    "FetchRequest",
    "FetchResult",
    "HttpTransport",
    "HttpTransportFactory",
    "ProductionHelperBackend",
    "ProductionHelperFactory",
    "TransactionHelperStore",
    "TransactionHelperStoreFactory",
]
