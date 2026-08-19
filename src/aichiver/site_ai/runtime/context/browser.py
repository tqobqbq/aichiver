"""Trusted in-process Playwright browser adapter."""

from __future__ import annotations

from collections.abc import Mapping

from site_package_sdk import FetchRequest, FetchedResponse

from aichiver.url_identity import canonical_wire_url


class DirectBrowserClient:
    """Start a normal Playwright browser in the trusted worker process."""

    def fetch(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        timeout_seconds: float | None = None,
    ) -> FetchedResponse:
        fetch = FetchRequest(
            url=url,
            method="GET",
            headers={} if headers is None else headers,
            timeout_seconds=timeout_seconds,
        )
        requested = canonical_wire_url(fetch.url)
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("Playwright browser support is unavailable") from exc
        with sync_playwright() as playwright:
            chromium = getattr(playwright, "chromium", None)
            launch = getattr(chromium, "launch", None)
            if not callable(launch):
                raise RuntimeError("Playwright Chromium capability is unavailable")
            browser = launch(headless=True)
            try:
                context = browser.new_context(
                    extra_http_headers=dict(fetch.headers),
                )
                page = context.new_page()
                navigation: dict[str, object] = {"wait_until": "networkidle"}
                if fetch.timeout_seconds is not None:
                    navigation["timeout"] = int(fetch.timeout_seconds * 1_000)
                response = page.goto(requested, **navigation)
                body = page.content().encode("utf-8")
                status = None if response is None else response.status
                response_headers = {} if response is None else response.all_headers()
                content_type = next(
                    (
                        value
                        for name, value in response_headers.items()
                        if name.casefold() == "content-type"
                    ),
                    "text/html; charset=utf-8",
                )
                cookies = tuple(context.cookies())
                return FetchedResponse(
                    requested_url=requested,
                    request_method="GET",
                    request_body=None,
                    request_content_type=None,
                    body=body,
                    status_code=status,
                    content_type=content_type,
                    final_url=canonical_wire_url(page.url),
                    headers=response_headers,
                    cookies=cookies,
                )
            finally:
                browser.close()


__all__ = ["DirectBrowserClient"]
