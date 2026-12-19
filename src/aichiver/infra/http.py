"""Trusted in-process HTTP adapter and exact cookie conversion."""

from __future__ import annotations

import math
import random
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy
from threading import Lock
from typing import TYPE_CHECKING, Self, get_args

import aisolver
import httpx

from aichiver import __version__
from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.capture.request_cost import request_cost_for_url
from aichiver.db.enums import UrlKind
from aichiver.http_content_type import (
    HTML_MEDIA_TYPES,
    mime_essence,
    normalize_request_content_type_header,
    normalize_response_content_type_header,
)
from aichiver.infra.proxy_pool import resolve_proxy
from aichiver.url_identity import canonical_wire_url, extract_apex_domain
from aichiver.url_kinds import MAX_SNIFF_BYTES, ResponseType, classify_response
from site_package_sdk import (
    FetchedResponse,
    FetchError,
    FetchRequest,
    HttpResult,
    RedirectLimitError,
)
from site_package_sdk.http import _buffered_response
from site_package_sdk.state import HttpMethod

if TYPE_CHECKING:
    from aichiver.packages.cell import RunCancellation


DEFAULT_REQUEST_HEADERS = {
    "User-Agent": f"Aichiver/{__version__}",
    "Accept": "text/html, application/xhtml+xml, application/json, */*;q=0.8",
    "Accept-Language": "*",
    "Accept-Encoding": "gzip, deflate, br",
}


class _BorrowedTransport(httpx.BaseTransport):
    """Borrow an owner's connection pools without sharing its mutable session."""

    def __init__(self, owner: httpx.Client) -> None:
        self._owner = owner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        # Let HTTPX select its configured/default/environment proxy transport.
        return self._owner._transport_for_url(request.url).handle_request(request)

    def close(self) -> None:
        pass  # Only the pool owner closes the shared transports.


@dataclass(slots=True)
class _Operation:
    cancellation: RunCancellation | None
    reserve_request: Callable[[str], float | None] | None
    wait_for_quota: bool
    on_response: Callable[[FetchedResponse], None] | None = None
    on_response_type: Callable[[FetchedResponse], bool] | None = None
    on_failure: Callable[[FetchRequest, BaseException], None] | None = None
    clients: dict[str | None, httpx.Client] = field(default_factory=dict)


class DirectHttpClient:
    """Fetch raw HTTP entities using shared pools and per-run cookie sessions."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        timeout_seconds: float = 20.0,
        proxy_routes: Mapping[str, str] | None = None,
        request_delay: Callable[[], float] | None = None,
    ) -> None:
        self._owned = client is None
        self._proxy_routes = dict(proxy_routes or {})
        self._proxy_clients: dict[str, httpx.Client] = {}
        self._operation: ContextVar[_Operation | None] = ContextVar(
            "http_operation", default=None
        )
        self._pool_lock = Lock()
        self._request_delay = request_delay
        self._closed = False
        self._timeout_seconds = timeout_seconds
        self._client = client or httpx.Client(
            follow_redirects=True,
            trust_env=False,
            timeout=timeout_seconds,
        )

    @contextmanager
    def operation(
        self,
        cancellation: RunCancellation | None,
        *,
        reserve_request: Callable[[str], float | None] | None = None,
        wait_for_quota: bool = True,
        on_response: Callable[[FetchedResponse], None] | None = None,
        on_response_type: Callable[[FetchedResponse], bool] | None = None,
        on_failure: Callable[[FetchRequest, BaseException], None] | None = None,
    ):
        state = _Operation(cancellation, reserve_request, wait_for_quota, on_response, on_response_type, on_failure)
        token = self._operation.set(state)
        try:
            yield self
        finally:
            self._operation.reset(token)
            for client in state.clients.values():
                client.close()

    def _admit(self, url: str, state: _Operation, delay_seconds: float | None) -> None:
        """Wait once before the first reservation, then respect every quota denial."""
        cancellation = state.cancellation

        def wait(seconds: float, *, quota: bool = False) -> None:
            if cancellation is not None:
                cancellation.raise_if_cancelled()
            remaining = None if cancellation is None else cancellation.remaining_seconds()
            cannot_retry = quota and (
                not state.wait_for_quota or seconds <= 0 or remaining is None or not math.isfinite(remaining)
            )
            if cannot_retry or (remaining is not None and seconds >= remaining):
                raise RateLimitDeferred(extract_apex_domain(url), seconds, request_cost_for_url(url))
            wake_at = time.monotonic() + seconds
            while (delay := wake_at - time.monotonic()) > 0:
                if cancellation is not None:
                    cancellation.raise_if_cancelled()
                time.sleep(min(delay, 0.05))

        if delay_seconds is None and self._request_delay is not None:
            delay_seconds = self._request_delay()
        if delay_seconds is not None:
            if not math.isfinite(delay_seconds) or delay_seconds < 0:
                raise ValueError("delay_seconds must be finite and nonnegative")
            wait(delay_seconds)
        while state.reserve_request is not None:
            if cancellation is not None:
                cancellation.raise_if_cancelled()
            retry_after = state.reserve_request(url)
            if retry_after is None:
                return
            wait(retry_after, quota=True)

    def _bound_timeout(self, request: httpx.Request) -> None:
        state = self._operation.get()
        cancellation = None if state is None else state.cancellation
        remaining = None
        if cancellation is not None:
            cancellation.raise_if_cancelled()
            remaining = cancellation.remaining_seconds()
        for phase, timeout in request.extensions["timeout"].items():
            bounded = self._timeout_seconds if timeout is None else timeout
            request.extensions["timeout"][phase] = (
                bounded if remaining is None else min(bounded, remaining)
            )

    def _session(self, proxy_url: str | None) -> httpx.Client:
        state = self._operation.get()
        if state is None:
            raise RuntimeError("HTTP cookie sessions require an active operation")
        client = state.clients.get(proxy_url)
        if client is not None:
            return client
        with self._pool_lock:
            if self._closed:
                raise RuntimeError("HTTP client is closed")
            owner = self._client
            if proxy_url is not None:
                owner = self._proxy_clients.get(proxy_url)
                if owner is None:
                    owner = httpx.Client(
                        # Empty text is the internal explicit-direct route;
                        # None keeps the ordinary host transport unchanged.
                        proxy=proxy_url or None,
                        follow_redirects=self._client.follow_redirects,
                        trust_env=False,
                        timeout=self._client.timeout,
                    )
                    self._proxy_clients[proxy_url] = owner
            client = httpx.Client(
                transport=_BorrowedTransport(owner),
                follow_redirects=owner.follow_redirects,
                max_redirects=owner.max_redirects,
                headers=owner.headers,
                timeout=owner.timeout,
                trust_env=False,
            )
            client.cookies.jar.set_policy(_cookie_policy())
        state.clients[proxy_url] = client
        return client

    def _resolve_proxy(self, proxy_url: str | None, proxy_route: str | None) -> str | None:
        return resolve_proxy(self._proxy_routes, proxy_url=proxy_url, proxy_route=proxy_route)

    def get_cookies(
        self, *, proxy_url: str | None = None, proxy_route: str | None = None,
    ) -> list[dict[str, object]]:
        """Snapshot this operation's active cookies for the selected proxy.

        Includes cookies from every response and redirect, with explicit domain,
        path and hostOnly scope. This performs no request and requires an active
        operation. The returned dictionaries are detached from the session.
        """
        client = self._session(self._resolve_proxy(proxy_url, proxy_route))
        client.cookies.jar.clear_expired_cookies()
        return [
            {**_response_cookie(cookie), "hostOnly": not cookie.domain_specified}
            for cookie in client.cookies.jar
        ]

    def set_cookies(
        self,
        cookies: Sequence[Mapping[str, object]],
        *,
        proxy_url: str | None = None,
        proxy_route: str | None = None,
    ) -> None:
        """Replace this operation's selected proxy cookie jar without a request.

        Pass a full snapshot, or [] to clear it before switching accounts. Every
        cookie requires name, value and domain; path defaults to /. hostOnly
        defaults to whether domain lacks a leading dot. Requires an active
        operation; changes are local until the script explicitly persists them.
        """
        client = self._session(self._resolve_proxy(proxy_url, proxy_route))
        replacement = _request_cookies(cookies)
        replacement.jar.clear_expired_cookies()
        client.cookies.jar = replacement.jar

    def get(
        self, url: str, *, timeout_seconds: float | None = None,
        solver: aisolver.Solver | None = None, **kwargs,
    ) -> FetchedResponse | HttpResult:
        result = self.request("GET", url, timeout_seconds=timeout_seconds, solver=solver, **kwargs)
        return result.original if solver is None else result

    def post(
        self, url: str, *, timeout_seconds: float | None = None,
        solver: aisolver.Solver | None = None, **kwargs,
    ) -> FetchedResponse | HttpResult:
        result = self.request("POST", url, timeout_seconds=timeout_seconds, solver=solver, **kwargs)
        return result.original if solver is None else result

    def request(
        self, method: HttpMethod | FetchRequest, url: str | httpx.URL | None = None, *,
        delay_seconds: float | Callable[[], float] | None = None,
        solver: aisolver.Solver | None = None, **kwargs,
    ) -> HttpResult:
        """Send GET, POST, HEAD, OPTIONS, PUT, PATCH or DELETE through the host.

        Call http.request("POST", url, json=payload) or http.request(fetch_request).
        HTTPX builds params, headers, content, data, files, json and timeout. Select
        proxy_route or proxy_url for this task. Each explicit request pays its PG
        quota even with a custom delay. Only GET and POST allow archive.store.
        Inspect result.original.challenge_provider and archive result.original.
        result.response is the decoded requests.Response. Supply an explicit
        aisolver.Solver({detector: [action]}) for local rules. Use SDK HTTP for
        any additional requests. Async packages can await aio.http.request.
        """
        if isinstance(method, FetchRequest):
            if url is not None:
                raise TypeError("FetchRequest already includes a URL")
            _apply_fetch_defaults(method, kwargs)
            method, url = method.method, method.url
        if url is None:
            raise TypeError("request requires a URL")
        method = method.upper()
        if method not in get_args(HttpMethod):
            raise ValueError(f"unsupported HTTP method: {method}")
        if callable(delay_seconds):
            delay_seconds = delay_seconds()
        original = self._send(method, url, delay_seconds=delay_seconds, **kwargs)
        result = HttpResult(original)
        if solver is not None:
            return HttpResult(original, solver.solve(result.response))
        return result

    def _send(
        self, method: HttpMethod, url: str | httpx.URL, *, delay_seconds: float | None,
        proxy_url: str | None = None, proxy_route: str | None = None,
        body: bytes | None = None, content_type: str | None = None,
        timeout_seconds: float | None = None, headers=None, cookies=(),
        follow_redirects: bool | None = None, auth=None, **kwargs,
    ) -> FetchedResponse:
        client = self._session(self._resolve_proxy(proxy_url, proxy_route))
        state = self._operation.get()
        cancellation = state.cancellation
        if cancellation is not None:
            cancellation.raise_if_cancelled()
        requested = canonical_wire_url(str(url))
        request_headers = httpx.Headers(DEFAULT_REQUEST_HEADERS)
        if headers is not None:
            request_headers.update(headers)
        if content_type is not None:
            request_headers["Content-Type"] = content_type
        if body is not None:
            if "content" in kwargs:
                raise TypeError("use body or content, not both")
            kwargs["content"] = body
        if timeout_seconds is not None:
            if "timeout" in kwargs:
                raise TypeError("use timeout_seconds or timeout, not both")
            kwargs["timeout"] = float(timeout_seconds)
        if method in {"GET", "HEAD"} and (
            content_type is not None or any(kwargs.get(k) is not None for k in ("content", "json", "data", "files"))
        ):
            raise ValueError(f"{method} must not include a body")
        if isinstance(cookies, Mapping):
            cookies = tuple({"name": name, "value": value} for name, value in cookies.items())
        request_cookies = _request_cookies(cookies or (), requested_url=requested)
        request = client.build_request(method, requested, headers=request_headers, cookies=request_cookies, **kwargs)
        if "cookie" not in client.headers and "cookie" not in request_headers:
            merged_cookies = _cookie_jar()
            merged_cookies.update(client.cookies)
            merged_cookies.update(request_cookies)
            _set_cookie_header(request, merged_cookies)

        # Keep the encoded query, form or multipart bytes exactly as HTTPX sends them.
        requested = canonical_wire_url(str(request.url))
        request_body = request.read() if method not in {"GET", "HEAD"} else None
        request_type = None
        if request_body is not None:
            request_type = normalize_request_content_type_header(request.headers.get("content-type"))
        if follow_redirects is None:
            follow_redirects = client.follow_redirects
        self._admit(requested, state, delay_seconds)
        # Waiting and acquiring the quota lock both consume the task's deadline.
        self._bound_timeout(request)
        started_ns = time.monotonic_ns()
        response = None
        chunks: list[bytes] = []
        resolved_type: ResponseType | None = None

        def received_response() -> FetchedResponse:
            assert response is not None
            return _fetched_response(
                response,
                body=b"".join(chunks),
                requested_url=requested,
                method=method,
                request_body=request_body,
                request_content_type=request_type,
                finished_at=datetime.now(UTC),
                elapsed_ns=time.monotonic_ns() - started_ns,
                response_type=resolved_type,
            )

        try:
            history = []
            while True:
                if len(history) > client.max_redirects:
                    partial = received_response()
                    if state.on_response is not None:
                        state.on_response(partial)
                    raise RedirectLimitError(request, partial)
                # HTTPX's automatic redirect handling calls Response.read(),
                # which decompresses intermediate bodies even with stream=True.
                # A new hop must not inherit the prior redirect's response if
                # its connection fails before receiving headers.
                response = None
                chunks = []
                resolved_type = None
                response = client.send(request, stream=True, follow_redirects=False, auth=auth if not history else None)
                response.history = list(history)
                redirect = follow_redirects and response.next_request is not None
                if redirect:
                    # Navigation does not need an intermediate response body.
                    response.close()
                    history.append(response)
                    request = response.next_request
                    self._bound_timeout(request)
                    _set_cookie_header(request, client.cookies)
                    continue
                def first_header(name, headers=response.headers):
                    return next(iter(headers.get_list(name)), "")

                type_args = (
                    str(response.url), first_header("content-type"),
                    first_header("content-disposition"), first_header("x-content-type-options"),
                )
                resolved_type = classify_response(*type_args)
                raw = response.iter_raw()
                if not resolved_type.complete:
                    # Sniff decoded bytes while retaining the exact raw entity.
                    # Small decoder feeds avoid decoding the full entity; stop
                    # as soon as Chromium has enough evidence. Never read a full body to
                    # determine whether that full body is authorized.
                    decoder = response._get_content_decoder()
                    prefix = b""
                    wire_bytes = 0
                    for chunk in raw:
                        if cancellation is not None:
                            cancellation.raise_if_cancelled()
                        chunks.append(chunk)
                        for offset in range(0, len(chunk), 64):
                            wire_bytes += min(64, len(chunk) - offset)
                            try:
                                decoded = decoder.decode(chunk[offset:offset + 64])
                            except httpx.DecodingError:
                                resolved_type = ResponseType(UrlKind.ATTACHMENT, "application/octet-stream", True)
                                break
                            if decoded:
                                prefix += decoded[:MAX_SNIFF_BYTES - len(prefix)]
                                resolved_type = classify_response(*type_args, prefix=prefix)
                            if resolved_type.complete or wire_bytes >= 65_536:
                                break
                        if resolved_type.complete or wire_bytes >= 65_536:
                            break
                    if not resolved_type.complete:
                        resolved_type = classify_response(*type_args, prefix=prefix, eof=True)
                if state.on_response_type is not None:
                    prefix_response = received_response()
                    if not state.on_response_type(prefix_response):
                        skipped = replace(prefix_response, skip_reason="response_not_admitted")
                        if state.on_response is not None:
                            state.on_response(skipped)
                        return skipped
                # Transport framing (e.g. HTTP/1.1 chunks) is already removed;
                # these are entity bytes, still carrying Content-Encoding.
                for chunk in raw:
                    if cancellation is not None:
                        cancellation.raise_if_cancelled()
                    chunks.append(chunk)
                break
            if cancellation is not None:
                cancellation.raise_if_cancelled()
            fetched = received_response()
            provider = _challenge_provider(fetched)
            if provider is not None:
                fetched = replace(fetched, challenge_provider=provider)
            if state.on_response is not None:
                state.on_response(fetched)
            return fetched
        except httpx.TransportError as failure:
            partial = None if response is None else received_response()
            elapsed_ns = max(0, time.monotonic_ns() - started_ns) if partial is None else partial.elapsed_ns
            if partial is not None and state.on_response is not None:
                state.on_response(partial)
            err = FetchError(
                failure,
                partial_response=partial,
            )
            err.elapsed_ns = elapsed_ns
            if state.on_failure is not None and method in {"GET", "POST"}:
                state.on_failure(FetchRequest(requested, method, request_body or b"", request_type), err)
            raise err from failure
        finally:
            if response is not None:
                response.close()

    def close(self) -> None:
        with self._pool_lock:
            if self._closed:
                return
            self._closed = True
            clients = tuple(self._proxy_clients.values())
            self._proxy_clients.clear()
        for client in clients:
            client.close()
        if self._owned:
            self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        del exc_info
        self.close()


def _apply_fetch_defaults(fetch: FetchRequest, options: dict) -> None:
    """Explicit HTTPX options replace the corresponding FetchRequest defaults."""
    headers = httpx.Headers(fetch.headers)
    if options.get("headers") is not None:
        headers.update(options["headers"])
    options["headers"] = headers
    options.setdefault("cookies", fetch.cookies)
    if "timeout" not in options:
        options.setdefault("timeout_seconds", fetch.timeout_seconds)
    if "proxy_route" not in options and "proxy_url" not in options:
        options.update(proxy_route=fetch.proxy_route, proxy_url=fetch.proxy_url)
    if fetch.method == "POST" and not options.keys() & {"body", "content", "json", "data", "files"}:
        options["body"] = fetch.body
        if "content-type" not in headers:
            options.setdefault("content_type", fetch.content_type)


def request_delay_seconds() -> float:
    """Inverse-CDF sampling for a density proportional to t**-1.2 on [3, 15]."""
    power = 1 - 1.2
    sample = random.uniform(15 ** power, 3 ** power) ** (1 / power)
    return min(15.0, max(3.0, sample))


def _challenge_provider(response: FetchedResponse) -> str | None:
    if "cf-mitigated" in response.headers:
        challenge = aisolver.detect_challenge(_buffered_response(response, body=b""))
        if challenge:
            return challenge.provider
    if mime_essence(response.effective_mime_type or response.content_type) not in HTML_MEDIA_TYPES:
        return None

    # aisolver only inspects the first 128 KiB. Decode in small feeds so a long
    # compressed document need not be expanded in full just to inspect its title.
    limit = 128 * 1024
    if response.content_encoding:
        encoding = response.content_encoding.lower().replace("x-gzip", "gzip")
        wire = response.body
        chunks = (wire[i:i + 4096] for i in range(0, len(wire), 4096))
        local = httpx.Response(response.status_code, headers={"Content-Encoding": encoding}, content=chunks)
        try:
            sample = next(local.iter_bytes(chunk_size=limit), b"")
        except httpx.DecodingError:
            return None  # The original bytes remain available to the package.
    else:
        sample = response.body[:limit]
    challenge = aisolver.detect_challenge(_buffered_response(response, body=sample))
    return challenge.provider if challenge else None


def _cookie_policy() -> DefaultCookiePolicy:
    return DefaultCookiePolicy(strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain)


def _cookie_jar() -> httpx.Cookies:
    return httpx.Cookies(CookieJar(policy=_cookie_policy()))


def _set_cookie_header(request: httpx.Request, cookies: httpx.Cookies) -> None:
    request.headers.pop("cookie", None)
    cookies.set_cookie_header(request)


def _request_cookies(
    cookies: Sequence[Mapping[str, object]],
    *,
    requested_url: str | None = None,
) -> httpx.Cookies:
    request_host = None if requested_url is None else httpx.URL(requested_url).host
    result = _cookie_jar()
    for index, item in enumerate(cookies):
        name = _cookie_text(item.get("name"), f"cookie {index} name")
        value = _cookie_text(
            item.get("value"),
            f"cookie {index} value",
            allow_empty=True,
        )
        raw_domain = item.get("domain")
        supplied_domain = raw_domain not in {None, ""}
        if not supplied_domain and request_host is None:
            raise ValueError(f"cookie {index} domain is required for a stored session")
        domain = (
            request_host
            if not supplied_domain
            else _cookie_text(raw_domain, f"cookie {index} domain").casefold()
        )
        host_only = _cookie_boolean(
            item.get("hostOnly", not domain.startswith(".")), f"cookie {index} hostOnly",
        )
        domain = domain.lstrip(".") if host_only else f".{domain.lstrip('.')}"
        if request_host is not None and not _cookie_domain_matches(domain, request_host):
            continue
        path = _cookie_text(
            item.get("path", "/"),
            f"cookie {index} path",
        )
        if not path.startswith("/"):
            raise ValueError(f"cookie {index} path must start with /")
        secure = _cookie_boolean(item.get("secure", False), f"cookie {index} secure")
        http_only = _cookie_boolean(
            item.get("httpOnly", False),
            f"cookie {index} httpOnly",
        )
        same_site = item.get("sameSite")
        if same_site is not None:
            same_site = _cookie_text(same_site, f"cookie {index} sameSite")
            if same_site not in {"Strict", "Lax", "None"}:
                raise ValueError(f"cookie {index} sameSite is invalid")
        expires = _cookie_expires(item.get("expires"), index=index)
        rest: dict[str, object] = {}
        if http_only:
            rest["HttpOnly"] = None
        if same_site is not None:
            rest["SameSite"] = same_site
        result.jar.set_cookie(
            Cookie(
                version=0,
                name=name,
                value=value,
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=not host_only,
                domain_initial_dot=domain.startswith("."),
                path=path,
                path_specified=True,
                secure=secure,
                expires=expires,
                discard=expires is None,
                comment=None,
                comment_url=None,
                rest=rest,
                rfc2109=False,
            )
        )
    return result


def _cookie_domain_matches(domain: str, request_host: str) -> bool:
    if domain.startswith("."):
        suffix = domain[1:]
        return request_host == suffix or request_host.endswith(f".{suffix}")
    return request_host == domain


def _cookie_text(value: object, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be text")
    if (not allow_empty and not value) or len(value.encode("utf-8")) > 4_096:
        raise ValueError(f"{label} has an invalid length")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise ValueError(f"{label} contains control characters")
    return value


def _cookie_boolean(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{label} must be a boolean")
    return value


def _cookie_expires(value: object, *, index: int) -> int | None:
    if value is None or value == -1:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"cookie {index} expires must be numeric or None")
    expires = int(value)
    if expires <= 0:
        raise ValueError(f"cookie {index} expires must be positive or -1")
    return expires


def _fetched_response(
    response: httpx.Response,
    *,
    body: bytes,
    requested_url: str,
    method: HttpMethod,
    request_body: bytes | None,
    request_content_type: str | None,
    finished_at: datetime,
    elapsed_ns: int,
    response_type: ResponseType | None,
) -> FetchedResponse:
    cookies = tuple(_response_cookie(cookie) for cookie in response.cookies.jar)
    return FetchedResponse(
        requested_url=requested_url,
        request_method=method,
        request_body=request_body,
        request_content_type=request_content_type,
        body=body,
        status_code=response.status_code,
        content_type=normalize_response_content_type_header(
            next(iter(response.headers.get_list("content-type")), None),
        ),
        final_url=canonical_wire_url(str(response.url)),
        headers=dict(response.headers),
        content_encoding=response.headers.get("content-encoding"),
        cookies=cookies,
        finished_at=finished_at,
        elapsed_ns=elapsed_ns,
        url_kind=None if response_type is None else response_type.kind,
        effective_mime_type=None if response_type is None else response_type.mime,
    )


def _response_cookie(cookie: Cookie) -> dict[str, object]:
    attributes = {name.casefold(): value for name, value in cookie._rest.items()}
    value: dict[str, object] = {
        "name": cookie.name,
        "value": cookie.value,
        "domain": cookie.domain,
        "path": cookie.path,
        "secure": bool(cookie.secure),
        "httpOnly": "httponly" in attributes,
    }
    if cookie.expires is not None:
        value["expires"] = cookie.expires
    same_site = attributes.get("samesite")
    if isinstance(same_site, str):
        # These attributes are case-insensitive; unknown SameSite values are
        # ignored by browsers and must not make a saved snapshot unrestorable.
        same_site = {"strict": "Strict", "lax": "Lax", "none": "None"}.get(same_site.casefold())
    if same_site is not None:
        value["sameSite"] = same_site
    return value


__all__ = ["DEFAULT_REQUEST_HEADERS", "DirectHttpClient", "request_delay_seconds"]
