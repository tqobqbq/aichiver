from __future__ import annotations

from webarchiver.capture.base import CaptureResult, is_html_content_type
from webarchiver.capture.network_policy import NetworkRouteAction, decide_network_route
from webarchiver.capture.proxy_context import (
    current_capture_proxy,
    current_capture_storage_state,
    current_capture_user_agent,
)
from webarchiver.capture.requests_capture import fetch_url
from webarchiver.settings import get_settings


def capture_with_playwright(
    url: str,
    *,
    storage_state: dict | None = None,
    proxy: str | None = None,
    user_agent: str | None = None,
    fallback_to_requests: bool = True,
    ignore_capture_proxy: bool = False,
) -> CaptureResult:
    """Render ``url`` in headless Chromium.

    ``storage_state`` (Playwright's ``{"cookies": [...], "origins": [...]}``
    shape) seeds the browser context so a per-apex session — cookies *and*
    localStorage — carries over; the post-navigation state is returned in
    ``metadata["storage_state"]``. ``user_agent`` pins the UA so cookies stay
    valid across the requests/browser tiers.
    """

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        if not fallback_to_requests:
            raise RuntimeError("Playwright is unavailable") from exc
        fetch_kwargs: dict[str, object] = {
            "proxy": proxy,
            "user_agent": user_agent,
        }
        if ignore_capture_proxy:
            fetch_kwargs.update(trust_env=False, ignore_capture_proxy=True)
        result = fetch_url(url, **fetch_kwargs)
        result.metadata.update(
            {
                "requested_transport": "playwright",
                "transport_fallback_reason": "playwright_unavailable",
                "transport_fallback_error_kind": type(exc).__name__,
            }
        )
        return result

    settings = get_settings()
    if storage_state is None:
        storage_state = current_capture_storage_state()
    if user_agent is None:
        user_agent = current_capture_user_agent()
    resource_urls: list[str] = []
    network_requests: list[dict[str, str]] = []
    route_discovered_urls: list[str] = []
    with sync_playwright() as playwright:
        launch_kwargs: dict[str, object] = {"headless": True}
        proxy_url = None if ignore_capture_proxy else proxy or current_capture_proxy()
        if proxy_url:
            launch_kwargs["proxy"] = {"server": proxy_url}
        browser = playwright.chromium.launch(**launch_kwargs)
        context = browser.new_context(storage_state=storage_state, user_agent=user_agent)
        page = context.new_page()

        def route_network_request(route, request) -> None:
            decision = decide_network_route(
                request.url,
                resource_type=getattr(request, "resource_type", "other") or "other",
                method=getattr(request, "method", "GET") or "GET",
            )
            network_requests.append(
                {
                    "url": request.url,
                    "method": getattr(request, "method", "GET") or "GET",
                    "resource_type": getattr(request, "resource_type", "other") or "other",
                    "action": decision.action.value,
                    "reason": decision.reason,
                }
            )
            if decision.action == NetworkRouteAction.BLOCK:
                route.abort()
                return
            if decision.action == NetworkRouteAction.ROUTE_AS_CRAWL and request.url not in route_discovered_urls:
                route_discovered_urls.append(request.url)
            route.continue_()

        page.route("**/*", route_network_request)
        page.on("response", lambda response: resource_urls.append(response.url))

        response = page.goto(url, wait_until="networkidle", timeout=int(settings.default_playwright_timeout_seconds * 1000))
        rendered = page.content()
        final_url = page.url
        headers: dict[str, str] = {}
        content_type = None
        status_code = None
        response_body: bytes | None = None
        if response is not None:
            try:
                headers = dict(response.headers)
            except Exception:
                headers = {}
            content_type = headers.get("content-type")
            try:
                status_code = response.status
            except Exception:
                status_code = None
        # Header-less responses count as HTML: `rendered` is all we have.
        is_html = content_type is None or is_html_content_type(content_type)
        if response is not None and not is_html:
            # Non-HTML: archive the network response, not Chromium's DOM wrapper.
            try:
                response_body = response.body()
            except Exception:
                response_body = None
        captured_state = _safe_storage_state(context)
        browser.close()
    returned_content_type = (
        _rendered_html_content_type(content_type)
        if is_html and response_body is None
        else content_type
    )
    return CaptureResult(
        request_url=url,
        final_url=final_url,
        status_code=status_code,
        content_type=returned_content_type,
        html=rendered if is_html else None,
        raw_bytes=response_body if response_body is not None else rendered.encode("utf-8"),
        text_content=rendered if is_html else None,
        metadata={
            "headers": headers,
            "transport": "playwright",
            "resource_urls": resource_urls,
            "network_requests": network_requests,
            "route_discovered_urls": route_discovered_urls,
            "storage_state": captured_state,
        },
    )


def _rendered_html_content_type(response_content_type: str | None) -> str:
    """Describe the UTF-8 DOM bytes returned by ``page.content()`` accurately."""

    media_type = str(response_content_type or "text/html").split(";", 1)[0].strip().lower()
    return f"{media_type or 'text/html'}; charset=utf-8"


def _safe_storage_state(context) -> dict:
    try:
        return context.storage_state()
    except Exception:
        return {"cookies": [], "origins": []}
