from __future__ import annotations

from collections.abc import Callable

import httpx

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.proxy_context import (
    current_capture_cookies,
    current_capture_proxy,
    current_capture_user_agent,
)
from webarchiver.http_content_type import normalize_request_content_type_header
from webarchiver.settings import get_settings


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
    **request_kwargs: object,
) -> CaptureResult:
    """Capture a GET or POST with the shared httpx session behavior."""

    normalized_method = method.strip().upper()
    if normalized_method not in {"GET", "POST"}:
        raise ValueError(f"unsupported request method: {method}")

    settings = get_settings()
    client_kwargs: dict[str, object] = {
        "timeout": settings.default_request_timeout_seconds,
        # POST redirects are returned to the caller for explicit policy.
        # Automatic 301/302/303/307/308 handling can issue a second write or
        # leak an Idempotency-Key to another origin.
        "follow_redirects": normalized_method == "GET",
    }
    # The site-AI route tool passes ``False`` for an explicit direct route.
    # Keep the keyword absent for normal captures so existing client adapters
    # retain their historical constructor contract.
    if not trust_env:
        client_kwargs["trust_env"] = False
    if url_validator is not None:
        # httpx runs request hooks for the initial request and for every
        # automatically followed GET redirect. This keeps the policy check at
        # the last application boundary before each network hop.
        client_kwargs["event_hooks"] = {
            "request": [lambda request: url_validator(str(request.url))]
        }
    proxy_url = None if ignore_capture_proxy else proxy or current_capture_proxy()
    if proxy_url:
        client_kwargs["proxy"] = proxy_url
    if cookies is None:
        cookies = current_capture_cookies()
    if cookies is not None:
        client_kwargs["cookies"] = cookies

    raw_headers = request_kwargs.pop("headers", None)
    if raw_headers is None:
        headers: dict[str, str] = {}
    elif isinstance(raw_headers, dict):
        headers = {str(name): str(value) for name, value in raw_headers.items()}
    else:
        raise TypeError("headers must be a mapping")

    agent = user_agent or current_capture_user_agent()
    if agent and not _has_header(headers, "user-agent"):
        headers["User-Agent"] = agent
    if normalized_method == "POST":
        if "content" in request_kwargs:
            raise TypeError("use request_body instead of content for POST capture")
        request_kwargs["content"] = request_body or b""
        headers = _normalize_post_content_type(headers, request_content_type)
    elif request_body not in (None, b""):
        raise ValueError("GET capture cannot include a request body")
    elif request_content_type not in (None, "") or _has_header(headers, "content-type"):
        raise ValueError("GET capture cannot include a request content type")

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
    cookies: httpx.Cookies | None = None,
    proxy: str | None = None,
    user_agent: str | None = None,
    trust_env: bool = True,
    ignore_capture_proxy: bool = False,
    url_validator: Callable[[str], None] | None = None,
) -> CaptureResult:
    """GET-only compatibility wrapper around :func:`request_url`."""

    kwargs: dict[str, object] = {
        "method": "get",
        "cookies": cookies,
        "proxy": proxy,
        "user_agent": user_agent,
    }
    if not trust_env:
        kwargs["trust_env"] = False
    if ignore_capture_proxy:
        kwargs["ignore_capture_proxy"] = True
    if url_validator is not None:
        kwargs["url_validator"] = url_validator
    return request_url(url, **kwargs)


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
        value
        for name, value in headers.items()
        if name.casefold() == "content-type"
    ]
    normalized_headers = [
        normalize_request_content_type_header(value)
        for value in header_values
    ]
    if any(value is None for value in normalized_headers):
        raise ValueError("invalid Content-Type header for POST request")
    distinct_headers = {value for value in normalized_headers if value is not None}
    if len(distinct_headers) > 1:
        raise ValueError("conflicting Content-Type headers for POST request")
    header_content_type = next(iter(distinct_headers), None)
    if explicit is not None and header_content_type is not None and explicit != header_content_type:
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
        if cookie.has_nonstandard_attr("HttpOnly") or cookie.has_nonstandard_attr("httponly"):
            entry["httpOnly"] = True
        result.append(entry)
    return result
