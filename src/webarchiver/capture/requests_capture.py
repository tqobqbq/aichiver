from __future__ import annotations

import httpx

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.proxy_context import current_capture_cookies, current_capture_proxy
from webarchiver.settings import get_settings


def fetch_url(
    url: str,
    *,
    cookies: httpx.Cookies | None = None,
    proxy: str | None = None,
) -> CaptureResult:
    """Fetch ``url`` with httpx.

    ``cookies`` seeds the request jar (per-apex session reuse); any cookies the
    server sets are returned as a ``[{name, value, domain, path}]`` list in
    ``metadata["cookies"]`` so the caller can persist them. ``proxy`` overrides
    the ambient capture proxy contextvar.
    """

    settings = get_settings()
    client_kwargs: dict[str, object] = {
        "timeout": settings.default_request_timeout_seconds,
        "follow_redirects": True,
    }
    proxy_url = proxy or current_capture_proxy()
    if proxy_url:
        client_kwargs["proxy"] = proxy_url
    if cookies is None:
        cookies = current_capture_cookies()
    if cookies is not None:
        client_kwargs["cookies"] = cookies
    with httpx.Client(**client_kwargs) as client:
        response = client.get(url)
        result_cookies = cookie_jar_to_list(client.cookies)
    content_type = response.headers.get("content-type")
    text = response.text if "text" in (content_type or "") or "html" in (content_type or "") else None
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


def cookie_jar_to_list(cookies: httpx.Cookies) -> list[dict[str, str]]:
    return [
        {"name": cookie.name, "value": cookie.value or "", "domain": cookie.domain, "path": cookie.path}
        for cookie in cookies.jar
    ]
