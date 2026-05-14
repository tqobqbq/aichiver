from __future__ import annotations

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.network_policy import NetworkRouteAction, decide_network_route
from webarchiver.capture.proxy_context import current_capture_proxy
from webarchiver.capture.requests_capture import fetch_url
from webarchiver.settings import get_settings



def capture_with_playwright(url: str) -> CaptureResult:
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return fetch_url(url)

    settings = get_settings()
    resource_urls: list[str] = []
    network_requests: list[dict[str, str]] = []
    route_discovered_urls: list[str] = []
    route_response_bodies: list[dict[str, object]] = []
    with sync_playwright() as playwright:
        launch_kwargs: dict[str, object] = {"headless": True}
        proxy_url = current_capture_proxy()
        if proxy_url:
            launch_kwargs["proxy"] = {"server": proxy_url}
        browser = playwright.chromium.launch(**launch_kwargs)
        page = browser.new_page()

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

        def record_network_response(response) -> None:
            resource_urls.append(response.url)
            if response.url not in route_discovered_urls:
                return
            try:
                headers = dict(response.headers)
            except Exception:
                headers = {}
            try:
                body = response.body()
            except Exception:
                return
            route_response_bodies.append(
                {
                    "url": response.url,
                    "status_code": getattr(response, "status", None),
                    "content_type": headers.get("content-type"),
                    "headers": headers,
                    "body": body,
                }
            )

        page.on("response", record_network_response)
        response = page.goto(url, wait_until="networkidle", timeout=int(settings.default_playwright_timeout_seconds * 1000))
        html = page.content()
        final_url = page.url
        raw_bytes = html.encode("utf-8")
        content_type = None
        status_code = None
        headers = {}
        if response is not None:
            try:
                headers = response.headers
            except Exception:
                headers = {}
            content_type = headers.get("content-type")
            try:
                status_code = response.status
            except Exception:
                status_code = None
        browser.close()
    return CaptureResult(
        request_url=url,
        final_url=final_url,
        status_code=status_code,
        content_type=content_type or "text/html",
        html=html,
        raw_bytes=raw_bytes,
        text_content=html,
        metadata={
            "headers": dict(headers),
            "transport": "playwright",
            "resource_urls": resource_urls,
            "network_requests": network_requests,
            "route_discovered_urls": route_discovered_urls,
            "route_response_bodies": route_response_bodies,
        },
    )
