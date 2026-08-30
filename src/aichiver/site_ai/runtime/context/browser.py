"""Trusted in-process Playwright browser adapter."""

from __future__ import annotations

from collections.abc import Mapping

from site_package_sdk import FetchRequest, FetchedResponse

from aichiver.url_identity import canonical_wire_url


class DirectBrowserClient:
    """Reuse one lazily started browser for one trusted operation."""

    def __init__(self) -> None:
        self._manager: object | None = None
        self._browser: object | None = None
        self._closed = False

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
        browser = self._require_browser()
        context = None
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
            if context is not None:
                context.close()

    def close(self) -> None:
        """Close the operation browser and its Playwright driver once."""

        if self._closed:
            return
        self._closed = True
        browser, manager = self._browser, self._manager
        self._browser = None
        self._manager = None
        failure: BaseException | None = None
        if browser is not None:
            try:
                browser.close()
            except BaseException as exc:
                failure = exc
        if manager is not None:
            stop = getattr(manager, "stop", None)
            if callable(stop):
                try:
                    stop()
                except BaseException as exc:
                    if failure is None:
                        failure = exc
                    else:
                        failure.add_note(f"Playwright stop also failed: {exc}")
        if failure is not None:
            raise failure

    def _require_browser(self):
        if self._closed:
            raise RuntimeError("browser client is closed")
        if self._browser is not None:
            return self._browser
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("Playwright browser support is unavailable") from exc

        manager = sync_playwright()
        start = getattr(manager, "start", None)
        if not callable(start):
            raise RuntimeError("Playwright lifecycle capability is unavailable")
        try:
            playwright = start()
            chromium = getattr(playwright, "chromium", None)
            launch = getattr(chromium, "launch", None)
            if not callable(launch):
                raise RuntimeError("Playwright Chromium capability is unavailable")
            browser = launch(headless=True)
        except BaseException as failure:
            stop = getattr(manager, "stop", None)
            if callable(stop):
                try:
                    stop()
                except BaseException as stop_failure:
                    failure.add_note(
                        "Playwright cleanup also failed: "
                        f"{type(stop_failure).__name__}"
                    )
            raise
        self._manager = manager
        self._browser = browser
        return browser

    def __enter__(self) -> DirectBrowserClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        del exc_info
        self.close()


__all__ = ["DirectBrowserClient"]
