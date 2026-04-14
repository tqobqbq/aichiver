from __future__ import annotations

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.requests_capture import fetch_url
from webarchiver.settings import get_settings



def capture_with_playwright(url: str) -> CaptureResult:
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return fetch_url(url)

    settings = get_settings()
    resource_urls: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.on("response", lambda response: resource_urls.append(response.url))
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
        metadata={"headers": dict(headers), "transport": "playwright", "resource_urls": resource_urls},
    )
