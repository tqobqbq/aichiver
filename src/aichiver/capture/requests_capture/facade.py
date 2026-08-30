"""Public request and fetch capture operations."""

from __future__ import annotations

from collections.abc import Callable

import httpx

from aichiver.capture.base import CaptureResult
from aichiver.capture.proxy_context import current_capture_proxy
from aichiver.http_content_type import normalize_request_content_type_header
from aichiver.settings import get_settings
from aichiver.url_identity import canonical_wire_url

from .direct_transport import _PinnedDirectTransport
from .proxy_transport import _PinnedProxyTransport
from .transport_pool import CaptureTransportPool

_REDIRECT_URLS_MAX_ITEMS = 20


def request_url(
    url: str,
    *,
    method: str = "get",
    request_body: bytes | None = None,
    request_content_type: str | None = None,
    cookies: httpx.Cookies | None = None,
    proxy: str | None = None,
    user_agent: str | None = None,
    trust_env: bool = True,
    ignore_capture_proxy: bool = False,
    url_validator: Callable[[str], None] | None = None,
    initial_headers_only: bool = False,
    pin_direct_connections: bool = False,
    pin_proxy_target_connections: bool = False,
    transport_pool: CaptureTransportPool | None = None,
    **request_kwargs: object,
) -> CaptureResult:
    """Capture a GET or POST with the shared httpx session behavior."""

    normalized_method = method.strip().upper()
    if normalized_method not in {"GET", "POST"}:
        raise ValueError(f"unsupported request method: {method}")
    if type(initial_headers_only) is not bool:
        raise TypeError("initial_headers_only must be a bool")
    if type(pin_direct_connections) is not bool:
        raise TypeError("pin_direct_connections must be a bool")
    if type(pin_proxy_target_connections) is not bool:
        raise TypeError("pin_proxy_target_connections must be a bool")
    if type(trust_env) is not bool:
        raise TypeError("trust_env must be a bool")
    if transport_pool is not None and not isinstance(
        transport_pool,
        CaptureTransportPool,
    ):
        raise TypeError("transport_pool must be a CaptureTransportPool")
    if pin_direct_connections and pin_proxy_target_connections:
        raise ValueError("direct and proxy connection pinning are mutually exclusive")
    if initial_headers_only and normalized_method != "GET":
        raise ValueError("initial_headers_only is supported only for GET capture")

    settings = get_settings()
    client_kwargs: dict[str, object] = {
        "timeout": settings.default_request_timeout_seconds,
        "trust_env": trust_env,
        # POST redirects are returned to the caller for explicit policy.
        # Automatic 301/302/303/307/308 handling can issue a second write or
        # leak an Idempotency-Key to another origin.
        "follow_redirects": normalized_method == "GET",
    }
    raw_header_names: tuple[str, ...] = ()
    request_number = 0
    if url_validator is not None or initial_headers_only:
        # httpx runs request hooks for the initial request and for every
        # automatically followed GET redirect. This keeps the policy check at
        # the last application boundary before each network hop.
        def guard_request(request: httpx.Request) -> None:
            nonlocal request_number
            if initial_headers_only and request_number > 0:
                for name in raw_header_names:
                    try:
                        del request.headers[name]
                    except KeyError:
                        pass
            request_number += 1
            if url_validator is not None:
                url_validator(str(request.url))

        client_kwargs["event_hooks"] = {"request": [guard_request]}
    proxy_url = None if ignore_capture_proxy else proxy or current_capture_proxy()
    if pin_direct_connections and proxy_url is not None:
        raise ValueError("direct connection pinning is unavailable through a proxy")
    if pin_proxy_target_connections and proxy_url is None:
        raise ValueError("proxy target pinning requires an explicit proxy")
    if cookies is not None:
        client_kwargs["cookies"] = cookies

    raw_headers = request_kwargs.pop("headers", None)
    if raw_headers is None:
        headers: dict[str, str] = {}
    elif isinstance(raw_headers, dict):
        headers = {str(name): str(value) for name, value in raw_headers.items()}
    else:
        raise TypeError("headers must be a mapping")
    raw_header_names = tuple(headers)

    if user_agent and not _has_header(headers, "user-agent"):
        headers["User-Agent"] = user_agent
    if normalized_method == "POST":
        if "content" in request_kwargs:
            raise TypeError("use request_body instead of content for POST capture")
        request_kwargs["content"] = request_body or b""
        headers = _normalize_post_content_type(headers, request_content_type)
    elif request_body not in (None, b""):
        raise ValueError("GET capture cannot include a request body")
    elif request_content_type not in (None, "") or _has_header(headers, "content-type"):
        raise ValueError("GET capture cannot include a request content type")

    borrowed_transport = (
        None
        if transport_pool is None
        else transport_pool.borrow(
            proxy_url=proxy_url,
            pin_direct_connections=pin_direct_connections,
            pin_proxy_target_connections=pin_proxy_target_connections,
            trust_env=trust_env,
        )
    )
    if proxy_url:
        if pin_proxy_target_connections:
            client_kwargs["transport"] = (
                borrowed_transport
                if borrowed_transport is not None
                else _PinnedProxyTransport(
                    proxy_url,
                    trust_env=trust_env,
                )
            )
        else:
            client_kwargs["proxy"] = proxy_url
    elif pin_direct_connections:
        # The custom backend validates and connects each newly created socket
        # to one exact public DNS answer. Redirects reuse this transport but
        # still create independently validated connections per origin.
        client_kwargs["transport"] = (
            borrowed_transport
            if borrowed_transport is not None
            else _PinnedDirectTransport(trust_env=trust_env)
        )

    with httpx.Client(**client_kwargs) as client:
        if normalized_method == "GET":
            response = client.get(
                url,
                headers=headers or None,
                **request_kwargs,
            )
        else:
            response = client.request(
                normalized_method,
                url,
                headers=headers or None,
                **request_kwargs,
            )
        result_cookies = cookie_jar_to_list(client.cookies)

    content_type = response.headers.get("content-type")
    text = response.text if _is_textual_content_type(content_type) else None
    metadata: dict[str, object] = {"headers": dict(response.headers)}
    redirect_urls = _canonical_redirect_urls(response)
    if redirect_urls:
        metadata["redirect_urls"] = redirect_urls
    if result_cookies:
        metadata["cookies"] = result_cookies
    return CaptureResult(
        request_url=url,
        final_url=str(response.url),
        status_code=response.status_code,
        content_type=content_type,
        html=text,
        raw_bytes=response.content,
        text_content=text,
        metadata=metadata,
    )


def fetch_url(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    cookies: httpx.Cookies | None = None,
    proxy: str | None = None,
    user_agent: str | None = None,
    trust_env: bool = True,
    ignore_capture_proxy: bool = False,
    url_validator: Callable[[str], None] | None = None,
    initial_headers_only: bool = False,
    pin_direct_connections: bool = False,
    pin_proxy_target_connections: bool = False,
    transport_pool: CaptureTransportPool | None = None,
) -> CaptureResult:
    """Capture one GET request with the shared httpx policy."""

    kwargs: dict[str, object] = {
        "method": "get",
        "headers": headers,
        "cookies": cookies,
        "proxy": proxy,
        "user_agent": user_agent,
        "trust_env": trust_env,
        "ignore_capture_proxy": ignore_capture_proxy,
        "url_validator": url_validator,
    }
    if initial_headers_only:
        kwargs["initial_headers_only"] = True
    if pin_direct_connections:
        kwargs["pin_direct_connections"] = True
    if pin_proxy_target_connections:
        kwargs["pin_proxy_target_connections"] = True
    if transport_pool is not None:
        kwargs["transport_pool"] = transport_pool
    return request_url(url, **kwargs)


def _canonical_redirect_urls(response: httpx.Response) -> list[str]:
    """Return only canonical targets that were actually followed."""

    urls: list[str] = []
    history = getattr(response, "history", ())
    if not isinstance(history, (list, tuple)):
        return urls
    if not history:
        return urls
    # The first history request is the caller's input.  Each later history
    # request and the final response request is an actual followed target.
    followed = [*history[1:], response][:_REDIRECT_URLS_MAX_ITEMS]
    for item in followed:
        try:
            candidate = canonical_wire_url(str(item.request.url))
        except (AttributeError, ValueError):
            continue
        if candidate not in urls:
            urls.append(candidate)
    return urls


def _normalize_post_content_type(
    headers: dict[str, str],
    request_content_type: object,
) -> dict[str, str]:
    explicit = None
    if request_content_type not in (None, ""):
        explicit = normalize_request_content_type_header(request_content_type)
        if explicit is None:
            raise ValueError("invalid Content-Type for POST request")

    header_values = [
        value for name, value in headers.items() if name.casefold() == "content-type"
    ]
    normalized_headers = [
        normalize_request_content_type_header(value) for value in header_values
    ]
    if any(value is None for value in normalized_headers):
        raise ValueError("invalid Content-Type header for POST request")
    distinct_headers = {value for value in normalized_headers if value is not None}
    if len(distinct_headers) > 1:
        raise ValueError("conflicting Content-Type headers for POST request")
    header_content_type = next(iter(distinct_headers), None)
    if (
        explicit is not None
        and header_content_type is not None
        and explicit != header_content_type
    ):
        raise ValueError("request_content_type conflicts with Content-Type header")

    normalized = {
        name: value
        for name, value in headers.items()
        if name.casefold() != "content-type"
    }
    effective = header_content_type or explicit
    if effective is not None:
        normalized["Content-Type"] = effective
    return normalized


def _has_header(headers: dict[str, str], name: str) -> bool:
    expected = name.casefold()
    return any(key.casefold() == expected for key in headers)


def _is_textual_content_type(content_type: str | None) -> bool:
    media_type = (content_type or "").split(";", 1)[0].strip().casefold()
    return media_type.startswith("text/") or media_type in {
        "application/json",
        "application/javascript",
        "application/xhtml+xml",
        "application/xml",
    }


def cookie_jar_to_list(cookies: httpx.Cookies) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for cookie in cookies.jar:
        entry: dict[str, object] = {
            "name": cookie.name,
            "value": cookie.value or "",
            "domain": cookie.domain,
            "path": cookie.path,
            "secure": bool(cookie.secure),
        }
        if cookie.expires:
            entry["expires"] = cookie.expires
        if cookie.has_nonstandard_attr("HttpOnly") or cookie.has_nonstandard_attr(
            "httponly"
        ):
            entry["httpOnly"] = True
        result.append(entry)
    return result
