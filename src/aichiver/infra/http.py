"""Trusted in-process HTTP adapter and exact cookie conversion."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from http.cookiejar import Cookie
import math
from threading import Lock
import time
from typing import TYPE_CHECKING

import httpx

from site_package_sdk import FetchRequest, FetchedResponse

from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.capture.request_cost import request_cost_for_url
from aichiver.url_identity import canonical_wire_url, extract_apex_domain

if TYPE_CHECKING:
    from aichiver.packages.cell import RunCancellation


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
    clients: dict[str | None, httpx.Client] = field(default_factory=dict)


class DirectHttpClient:
    """Host-owned connection pools with separate cookies for every run."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        follow_redirects: bool = True,
        trust_env: bool = False,
        timeout_seconds: float = 20.0,
        proxy_routes: Mapping[str, str] | None = None,
    ) -> None:
        self._owned = client is None
        self._follow_redirects = follow_redirects
        self._trust_env = trust_env
        self._proxy_routes = dict(proxy_routes or {})
        self._proxy_clients: dict[str, httpx.Client] = {}
        self._operation: ContextVar[_Operation | None] = ContextVar(
            "http_operation", default=None
        )
        self._pool_lock = Lock()
        self._closed = False
        self._timeout_seconds = timeout_seconds
        self._client = client or httpx.Client(
            follow_redirects=follow_redirects,
            trust_env=trust_env,
            timeout=timeout_seconds,
        )

    @contextmanager
    def operation(
        self,
        cancellation: RunCancellation | None,
        *,
        reserve_request: Callable[[str], float | None] | None = None,
    ):
        state = _Operation(cancellation, reserve_request)
        token = self._operation.set(state)
        try:
            yield self
        finally:
            self._operation.reset(token)
            for client in state.clients.values():
                client.close()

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
        assert state is not None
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
                        follow_redirects=self._follow_redirects,
                        trust_env=self._trust_env if proxy_url else False,
                        timeout=self._client.timeout,
                    )
                    self._proxy_clients[proxy_url] = owner
            client = httpx.Client(
                transport=_BorrowedTransport(owner),
                follow_redirects=owner.follow_redirects,
                headers=owner.headers,
                timeout=owner.timeout,
                trust_env=False,
            )
        state.clients[proxy_url] = client
        return client

    def _resolve_proxy(self, proxy_url: str | None, proxy_route: str | None) -> str | None:
        if proxy_route is None:
            return proxy_url
        if proxy_url is not None:
            raise ValueError("proxy_route and proxy_url are mutually exclusive")
        if proxy_route == "direct":
            return ""
        if not isinstance(proxy_route, str) or proxy_route not in self._proxy_routes:
            raise ValueError(f"unknown proxy route: {proxy_route!r}")
        return self._proxy_routes[proxy_route]

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        cookies: tuple[Mapping[str, object], ...] = (),
        timeout_seconds: float | None = None,
        proxy_url: str | None = None,
        proxy_route: str | None = None,
    ) -> FetchedResponse:
        return self._request(
            FetchRequest(
                url=url,
                method="GET",
                headers={} if headers is None else headers,
                cookies=cookies,
                timeout_seconds=timeout_seconds,
            ),
            proxy_url=self._resolve_proxy(proxy_url, proxy_route),
        )

    def post(
        self,
        url: str,
        *,
        body: bytes,
        content_type: str | None = None,
        headers: Mapping[str, str] | None = None,
        cookies: tuple[Mapping[str, object], ...] = (),
        timeout_seconds: float | None = None,
        proxy_url: str | None = None,
        proxy_route: str | None = None,
    ) -> FetchedResponse:
        return self._request(
            FetchRequest(
                url=url,
                method="POST",
                body=body,
                content_type=content_type,
                headers={} if headers is None else headers,
                cookies=cookies,
                timeout_seconds=timeout_seconds,
            ),
            proxy_url=self._resolve_proxy(proxy_url, proxy_route),
        )

    def _request(
        self, fetch: FetchRequest, *, proxy_url: str | None
    ) -> FetchedResponse:
        state = self._operation.get()
        if state is None:
            with self.operation(None):
                return self._request(fetch, proxy_url=proxy_url)
        cancellation = state.cancellation
        if cancellation is not None:
            cancellation.raise_if_cancelled()
        requested = canonical_wire_url(fetch.url)
        request_headers = dict(fetch.headers)
        request_kwargs: dict[str, object] = {}
        if fetch.method == "POST":
            request_headers = {
                name: value for name, value in request_headers.items()
                if name.casefold() != "content-type"
            }
            if fetch.content_type is not None:
                request_headers["Content-Type"] = fetch.content_type
            request_kwargs["content"] = fetch.body
        if fetch.timeout_seconds is not None:
            request_kwargs["timeout"] = float(fetch.timeout_seconds)
        client = self._session(proxy_url)
        request = client.build_request(
            fetch.method,
            requested,
            headers=request_headers,
            cookies=_request_cookies(fetch.cookies, requested_url=requested),
            **request_kwargs,
        )
        sent_count = 0

        def before_send(outbound: httpx.Request) -> None:
            nonlocal sent_count
            self._bound_timeout(outbound)
            if state.reserve_request is not None and sent_count == 0:
                url = canonical_wire_url(str(outbound.url))
                while True:
                    self._bound_timeout(outbound)
                    retry_after = state.reserve_request(url)
                    # Reservation may have waited for the apex's database lock.
                    self._bound_timeout(outbound)
                    if retry_after is None:
                        break
                    remaining = None if cancellation is None else cancellation.remaining_seconds()
                    if (
                        retry_after <= 0
                        or remaining is None
                        or not math.isfinite(remaining)
                        or retry_after >= remaining
                    ):
                        raise RateLimitDeferred(
                            extract_apex_domain(url), retry_after, request_cost_for_url(url), sent_count,
                        )
                    # A denied reservation has already released its database
                    # lock. Wait locally, then compete for admission again;
                    # neither waiting nor denial starts a transport attempt.
                    wake_at = time.monotonic() + float(retry_after)
                    while True:
                        cancellation.raise_if_cancelled()
                        delay = wake_at - time.monotonic()
                        if delay <= 0:
                            break
                        time.sleep(min(delay, 0.05))
            sent_count += 1

        hooks = client.event_hooks["request"]
        hooks.append(before_send)
        try:
            response = client.send(request, stream=True)
        finally:
            hooks.remove(before_send)
        try:
            chunks = []
            for chunk in response.iter_bytes():
                if cancellation is not None:
                    cancellation.raise_if_cancelled()
                chunks.append(chunk)
            if cancellation is not None:
                cancellation.raise_if_cancelled()
            return _fetched_response(
                response,
                body=b"".join(chunks),
                requested_url=requested,
                method=fetch.method,
                request_body=fetch.body if fetch.method == "POST" else None,
                request_content_type=fetch.content_type,
            )
        finally:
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

    def __enter__(self) -> DirectHttpClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        del exc_info
        self.close()


def _request_cookies(
    cookies: tuple[Mapping[str, object], ...],
    *,
    requested_url: str,
) -> httpx.Cookies:
    if type(cookies) is not tuple:
        raise TypeError("cookies must be a tuple")
    request_host = httpx.URL(requested_url).host
    if request_host is None:
        raise ValueError("cookie request URL has no host")
    result = httpx.Cookies()
    for index, item in enumerate(cookies):
        if not isinstance(item, Mapping):
            raise TypeError(f"cookie {index} must be a mapping")
        name = _cookie_text(item.get("name"), f"cookie {index} name")
        value = _cookie_text(
            item.get("value"),
            f"cookie {index} value",
            allow_empty=True,
        )
        raw_domain = item.get("domain")
        domain_specified = raw_domain not in {None, ""}
        domain = (
            request_host
            if not domain_specified
            else _cookie_text(raw_domain, f"cookie {index} domain").casefold()
        )
        if not _cookie_domain_matches(domain, request_host):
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
                domain_specified=domain_specified,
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
    method: str,
    request_body: bytes | None,
    request_content_type: str | None,
) -> FetchedResponse:
    cookies = tuple(_response_cookie(cookie) for cookie in response.cookies.jar)
    return FetchedResponse(
        requested_url=requested_url,
        request_method=method,  # type: ignore[arg-type]
        request_body=request_body,
        request_content_type=request_content_type,
        body=body,
        status_code=response.status_code,
        content_type=response.headers.get("content-type"),
        final_url=canonical_wire_url(str(response.url)),
        headers=dict(response.headers),
        cookies=cookies,
    )


def _response_cookie(cookie: Cookie) -> dict[str, object]:
    value: dict[str, object] = {
        "name": cookie.name,
        "value": cookie.value,
        "domain": cookie.domain,
        "path": cookie.path,
        "secure": bool(cookie.secure),
        "httpOnly": cookie.has_nonstandard_attr("HttpOnly"),
    }
    if cookie.expires is not None:
        value["expires"] = cookie.expires
    same_site = cookie.get_nonstandard_attr("SameSite")
    if same_site is not None:
        value["sameSite"] = same_site
    return value


__all__ = ["DirectHttpClient"]
