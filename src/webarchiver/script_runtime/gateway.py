from __future__ import annotations

import inspect
import json as jsonlib
import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Sequence

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.budget import BudgetExhausted, charge_active_fetch
from webarchiver.capture.playwright_capture import capture_with_playwright
from webarchiver.capture.request_cost import (
    request_cost_for_url,
    validate_request_cost,
)
from webarchiver.capture.requests_capture import request_url
from webarchiver.script_runtime.plan_progress import report_plan_progress
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.script_runtime.binding import ScriptRuntime, bind_runtime
from webarchiver.script_runtime.contracts import (
    FetchResponse,
    RateLimitDecision,
    SubmitUrlResult,
    UrlDecision,
    UrlState,
)


class _JsonNotProvided:
    def __repr__(self) -> str:
        return "<json-not-provided>"


_JSON_UNSET = _JsonNotProvided()


@dataclass(frozen=True, slots=True)
class _GatewayRequest:
    method: str
    url: str
    request_body: bytes = b""
    request_content_type: str | None = None
    extra: dict[str, object] = field(default_factory=dict)


class NetworkGateway:
    """Optional, platform-managed network gateway for scripts.

    Fetching uses the active crawl-plan budget and does not create URL, capture,
    or artifact rows; scripts choose separately what to persist. Active fetches
    are not rate limited automatically. A script may explicitly reserve from
    the process-local fixed-window LRU before using this gateway or another
    networking library. This is a convenience capability, not a sandbox.
    """

    def __init__(self, runtime: ScriptRuntime) -> None:
        self.runtime = runtime

    def fetch_http(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, object] | None = None,
        body: bytes | bytearray | memoryview | str | None = None,
        json: Any = _JSON_UNSET,
        content_type: str | None = None,
        params: object | None = None,
        timeout: float | None = None,
    ) -> FetchResponse:
        """Fetch one GET or POST with the shared plain-HTTP transport.

        The transport is fixed: this call never escalates to a browser. HTTP
        error responses are returned normally, including their status and
        body. POST is dispatched once; the gateway does not automatically
        replay a failed write.
        """

        request = _build_gateway_request(
            url,
            method=method,
            headers=headers,
            body=body,
            json_value=json,
            content_type=content_type,
            params=params,
            timeout=timeout,
        )
        capture = _run_gateway_transport(
            url,
            lambda: _gateway_request_transport(request),
        )
        return _capture_response(capture)

    # Compatibility for already-approved scripts. New code and generation
    # prompts use ``fetch_http`` so the API does not imply a specific library.
    fetch_requests = fetch_http

    def fetch_playwright(
        self,
        url: str,
        *,
        storage_state: dict | None = None,
        proxy: str | None = None,
        user_agent: str | None = None,
    ) -> FetchResponse:
        """Render one GET in Playwright and return one fetch response.

        This is an explicit browser request. If Playwright is unavailable the
        call fails instead of silently changing to the HTTP transport.
        """

        capture = _run_gateway_transport(
            url,
            lambda: capture_with_playwright(
                url,
                storage_state=storage_state,
                proxy=proxy,
                user_agent=user_agent,
                fallback_to_requests=False,
            ),
        )
        return _capture_response(capture)

    def reserve_rate_limit(
        self,
        url: str,
        *,
        windows: Sequence[tuple[float, int]] | None = None,
        cost: int | None = None,
    ) -> RateLimitDecision:
        """Optionally consume request-cost units from the per-apex policy.

        Active fetch helpers do not call this automatically. Plans that want
        the shared in-process policy reserve explicitly before using either a
        gateway transport or their own network client. When ``cost`` is omitted,
        the URL is classified before sending: document/unknown intent costs 10
        and a known non-document costs 1. An explicit positive integer overrides
        that classification.
        """

        from webarchiver.storage.shared import get_or_create_apex_domain

        normalized_cost = (
            request_cost_for_url(url) if cost is None else validate_request_cost(cost)
        )

        apex = get_or_create_apex_domain(self.runtime.db, url)
        if apex is None:
            raise ValueError("rate limiting requires a valid HTTP(S) URL")
        self.runtime.db.flush()
        apex_id = getattr(apex, "id", None)
        if not isinstance(apex_id, int):
            raise RuntimeError("apex domain did not receive an id")
        reserve = getattr(self.runtime.rate_limiter, "reserve", None)
        if not callable(reserve):
            raise RuntimeError("script runtime rate limiter does not support reserve()")
        return reserve(apex_id, windows, cost=normalized_cost)


class RoutedUrlGateway:
    def __init__(self, runtime: ScriptRuntime) -> None:
        self.runtime = runtime

    def submit(
        self,
        url: str,
        *,
        source_url: str | None = None,
        relation: str | None = None,
        score: int | None = None,
        topic_score: int | None = None,
        uncertainty: int | None = None,
        require_id: bool = False,
    ) -> SubmitUrlResult:
        route_script_id = 0
        try:
            routed = self.runtime.route_resolver.resolve(self.runtime.db, url)
            route_script_id = routed.route_script_id
            child = self.runtime.child(
                script_id=routed.script_id,
                script_path=str(routed.script_path),
                action="receive",
                url=url,
            )
            receive = getattr(routed.module, "receive_url", None)
            if not callable(receive):
                raise RuntimeError("routed script must define receive_url")
            with bind_runtime(child):
                raw_decision = _call_with_supported_kwargs(
                    receive,
                    url,
                    apex=extract_apex_domain(url),
                    source_url=source_url,
                    relation=relation,
                )
            decision = UrlDecision.coerce(raw_decision, url=url)
            if not decision.accepted:
                return SubmitUrlResult(
                    decision=decision,
                    route_script_id=routed.route_script_id,
                    routed_script_path=str(routed.script_path),
                )
            if extract_apex_domain(decision.canonical_url) != extract_apex_domain(url):
                raise ValueError("receive_url cannot canonicalize across apex domains")
            url_id = self.runtime.url_pool.submit(
                self.runtime.db,
                decision.canonical_url,
                score=score,
                topic_score=topic_score,
                uncertainty=uncertainty,
            )
            if require_id and url_id is None:
                key = _identity(decision.canonical_url)
                url_id = self.runtime.url_pool.flush(self.runtime.db).get(key)
            return SubmitUrlResult(
                decision=decision,
                route_script_id=routed.route_script_id,
                routed_script_path=str(routed.script_path),
                url_id=url_id,
            )
        except BudgetExhausted:
            # A plan slice must see this sentinel so PlanRunner can commit its
            # cursor and schedule a continuation. Route errors are otherwise
            # represented as a rejected submission result.
            raise
        except Exception as exc:
            return SubmitUrlResult(
                decision=UrlDecision.reject(url, reason="route_error"),
                route_script_id=route_script_id,
                error=f"{type(exc).__name__}: {exc}",
            )

    def submit_many(self, urls: Iterable[str], **kwargs: object) -> list[SubmitUrlResult]:
        results = [self.submit(url, **kwargs) for url in urls]
        ids = self.runtime.url_pool.flush(self.runtime.db)
        return [
            replace(result, url_id=ids.get(_identity(result.decision.canonical_url)))
            if result.accepted and result.url_id is None
            else result
            for result in results
        ]

    def lookup(self, url: str) -> UrlState | None:
        return self.runtime.url_pool.lookup(self.runtime.db, url)

    def flush(self) -> dict[tuple[str, str, str], int]:
        return self.runtime.url_pool.flush(self.runtime.db)

    def dispatch_capture(self, url: str, **kwargs: object) -> object:
        routed = self.runtime.route_resolver.resolve(self.runtime.db, url)
        child = self.runtime.child(
            script_id=routed.script_id,
            script_path=str(routed.script_path),
            action="capture",
            url=url,
        )
        capture = getattr(routed.module, "capture_url", None)
        if not callable(capture):
            raise RuntimeError("routed script must define capture_url")
        with bind_runtime(child):
            return capture(script_id=routed.script_id, url=url, **kwargs)

    def dispatch_render(self, url: str, **kwargs: object):
        routed = self.runtime.route_resolver.resolve(self.runtime.db, url)
        child = self.runtime.child(
            script_id=routed.script_id,
            script_path=str(routed.script_path),
            action="render",
            url=url,
        )
        render = getattr(routed.module, "render_url", None)
        if not callable(render):
            raise RuntimeError("routed script must define render_url")
        with bind_runtime(child):
            return _call_with_supported_kwargs(render, url, db=self.runtime.db, **kwargs)


def _call_with_supported_kwargs(fn, *args, **kwargs):
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(*args, **kwargs)
    accepted = {key: value for key, value in kwargs.items() if key in parameters}
    return fn(*args, **accepted)


def _identity(url: str) -> tuple[str, str, str]:
    from webarchiver.storage.shared import persisted_url_identity

    return persisted_url_identity(url)


def _build_gateway_request(
    url: str,
    *,
    method: str,
    headers: Mapping[str, object] | None,
    body: bytes | bytearray | memoryview | str | None,
    json_value: Any,
    content_type: str | None,
    params: object | None,
    timeout: float | None,
) -> _GatewayRequest:
    normalized_method = str(method).strip().lower()
    if normalized_method not in {"get", "post"}:
        raise ValueError(f"unsupported request method: {method}")
    if headers is not None and not isinstance(headers, Mapping):
        raise TypeError("headers must be a mapping")
    normalized_headers = (
        {str(name): str(value) for name, value in headers.items()} if headers else {}
    )

    has_json = json_value is not _JSON_UNSET
    if body is not None and has_json:
        raise TypeError("body and json are mutually exclusive")
    if normalized_method == "get":
        if body is not None or has_json:
            raise ValueError("GET request cannot include body or json")
        if content_type not in (None, "") or _has_header(normalized_headers, "content-type"):
            raise ValueError("GET request cannot include a content type")
        request_body = b""
        request_content_type = None
    else:
        if has_json:
            try:
                request_body = jsonlib.dumps(
                    json_value,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise TypeError(f"json must be JSON-serializable: {exc}") from exc
            request_content_type = content_type
            if request_content_type is None and not _has_header(
                normalized_headers, "content-type"
            ):
                request_content_type = "application/json"
        else:
            request_body = _coerce_gateway_body(body)
            request_content_type = content_type

    extra: dict[str, object] = {}
    if normalized_headers:
        extra["headers"] = normalized_headers
    if params is not None:
        extra["params"] = params
    if timeout is not None:
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or float(timeout) <= 0
        ):
            raise ValueError("timeout must be a finite number greater than zero")
        extra["timeout"] = float(timeout)
    return _GatewayRequest(
        method=normalized_method,
        url=url,
        request_body=request_body,
        request_content_type=request_content_type,
        extra=extra,
    )


def _coerce_gateway_body(value: bytes | bytearray | memoryview | str | None) -> bytes:
    if value is None:
        return b""
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    raise TypeError("body must be bytes-like, str, or None")


def _gateway_request_transport(request: _GatewayRequest) -> CaptureResult:
    return request_url(
        request.url,
        method=request.method,
        request_body=request.request_body if request.method == "post" else None,
        request_content_type=request.request_content_type,
        **request.extra,
    )


def _run_gateway_transport(url: str, transport) -> CaptureResult:
    charge_active_fetch()
    # A transport start is a real progress edge for an isolated plan.  If the
    # request itself hangs, the parent watchdog measures from this edge rather
    # than treating mere process liveness as progress.
    report_plan_progress("gateway_start")
    capture = transport()
    if not isinstance(capture, CaptureResult):
        raise TypeError("network gateway transport must return CaptureResult")
    report_plan_progress("gateway_complete")
    return capture


def _capture_body(capture: CaptureResult) -> bytes:
    if capture.raw_bytes is not None:
        return capture.raw_bytes
    if capture.text_content is not None:
        return capture.text_content.encode("utf-8")
    if capture.html is not None:
        return capture.html.encode("utf-8")
    return b""


def _capture_response(capture: CaptureResult) -> FetchResponse:
    return FetchResponse(
        content=_capture_body(capture),
        status_code=capture.status_code,
        content_type=capture.content_type,
        cookies=_capture_cookies(capture),
    )


def _capture_cookies(capture: CaptureResult) -> tuple[Mapping[str, object], ...]:
    metadata = capture.metadata if isinstance(capture.metadata, Mapping) else {}
    raw_cookies = metadata.get("cookies")
    if raw_cookies is None:
        storage_state = metadata.get("storage_state")
        if isinstance(storage_state, Mapping):
            raw_cookies = storage_state.get("cookies")
    if not isinstance(raw_cookies, (list, tuple)):
        return ()
    return tuple(dict(cookie) for cookie in raw_cookies if isinstance(cookie, Mapping))


def _has_header(headers: Mapping[str, object], name: str) -> bool:
    expected = name.casefold()
    return any(str(key).casefold() == expected for key in headers)


__all__ = ["FetchResponse", "NetworkGateway", "RoutedUrlGateway"]
