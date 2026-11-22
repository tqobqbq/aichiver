"""Host-owned Playwright browser with concurrent, isolated fetch contexts."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from threading import Lock, Thread
import time
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from site_package_sdk import FetchRequest, FetchedResponse

from aichiver.url_identity import canonical_wire_url
from aichiver.infra.proxy_pool import resolve_proxy

if TYPE_CHECKING:
    from aichiver.packages.cell import RunCancellation


class DirectBrowserClient:
    """One lazy browser and event-loop thread; each request owns its context."""

    def __init__(
        self, *, timeout_seconds: float = 30.0,
        proxy_routes: Mapping[str, str] | None = None,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._proxy_routes = dict(proxy_routes or {})
        self._manager = None
        self._browser = None
        self._closed = False
        self._cancellation: ContextVar[RunCancellation | None] = ContextVar(
            "browser_cancellation", default=None
        )
        self._lock = Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: Thread | None = None
        self._launch_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()

    @contextmanager
    def operation(self, cancellation: RunCancellation):
        token = self._cancellation.set(cancellation)
        try:
            yield self
        finally:
            self._cancellation.reset(token)

    def fetch(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        cookies: tuple[Mapping[str, object], ...] = (),
        timeout_seconds: float | None = None,
        proxy_url: str | None = None,
        proxy_route: str | None = None,
    ) -> FetchedResponse:
        """Navigate GET in an isolated browser context and return rendered HTML.

        Headers, cookies and proxy apply to that context, including subresources.
        This is a DOM snapshot, not the original response bytes. Use HTTP for
        APIs/binary media and shared per-apex request accounting.

        Returned cookies are the isolated context's full snapshot after loading,
        including input, redirect, subresource and script cookies, possibly across
        domains. Pass them to http.set_cookies or auth.set_cookies. Unlike HTTP's
        final-response Set-Cookie values, this snapshot preserves the whole jar.
        """
        cancellation = self._cancellation.get()
        if cancellation is not None:
            cancellation.raise_if_cancelled()
        fetch = FetchRequest(
            url=url,
            method="GET",
            headers={} if headers is None else headers,
            cookies=cookies,
            proxy_url=resolve_proxy(self._proxy_routes, proxy_url=proxy_url, proxy_route=proxy_route),
            timeout_seconds=(
                self._timeout_seconds if timeout_seconds is None else timeout_seconds
            ),
        )
        with self._lock:
            if self._closed:
                raise RuntimeError("browser client is closed")
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._thread = Thread(
                    target=self._loop.run_forever,
                    name="aichiver-browser",
                    daemon=True,
                )
                self._thread.start()
            future = asyncio.run_coroutine_threadsafe(
                self._fetch(fetch, cancellation), self._loop
            )
        return future.result()

    async def _fetch(
        self, fetch: FetchRequest, cancellation: RunCancellation | None
    ) -> FetchedResponse:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        work = None
        try:
            timeout = fetch.timeout_seconds
            if cancellation is not None:
                cancellation.raise_if_cancelled()
                remaining = cancellation.remaining_seconds()
                if remaining is not None:
                    timeout = min(timeout, remaining)
            async with asyncio.timeout(timeout):
                work = asyncio.create_task(self._fetch_page(fetch, cancellation, timeout))
                while True:
                    if cancellation is not None:
                        cancellation.raise_if_cancelled()
                    done, _ = await asyncio.wait({work}, timeout=0.05)
                    if done:
                        return await work
        except TimeoutError:
            if cancellation is not None:
                cancellation.raise_if_cancelled()
            raise
        finally:
            try:
                if work is not None:
                    if not work.done():
                        work.cancel()
                    try:
                        await work
                    except asyncio.CancelledError:
                        pass
            finally:
                self._tasks.discard(task)

    async def _fetch_page(
        self, fetch: FetchRequest, cancellation: RunCancellation | None, timeout: float,
    ) -> FetchedResponse:
        requested = canonical_wire_url(fetch.url)
        browser = await self._require_browser()
        if cancellation is not None:
            cancellation.raise_if_cancelled()
        context = None
        try:
            options = {"extra_http_headers": dict(fetch.headers)}
            if fetch.proxy_url:
                options["proxy"] = {"server": fetch.proxy_url}
            creation = asyncio.create_task(
                browser.new_context(**options)
            )
            try:
                context = await asyncio.shield(creation)
            except asyncio.CancelledError:
                # Resource creation can finish on the driver after cancellation.
                # Retrieve its handle so the finally block still closes it.
                context = await asyncio.wait_for(creation, timeout=5)
                raise
            if fetch.cookies:
                cookies = []
                origin = urlsplit(requested)
                for item in fetch.cookies:
                    cookie = dict(item)
                    if not cookie.get("domain") and "url" not in cookie:
                        cookie.pop("domain", None)
                        cookie["url"] = f"{origin.scheme}://{origin.netloc}{cookie.pop('path', '/')}"
                    else:
                        cookie.setdefault("path", "/")
                    if cookie.get("expires") is None:
                        cookie.pop("expires", None)
                    cookies.append(cookie)
                await context.add_cookies(cookies)
            page = await context.new_page()
            if cancellation is not None:
                cancellation.raise_if_cancelled()
            started_ns = time.monotonic_ns()
            response = await page.goto(
                requested, wait_until="networkidle", timeout=max(1, int(timeout * 1000))
            )
            if cancellation is not None:
                cancellation.raise_if_cancelled()
            document = await page.content()
            finished_at = datetime.now(UTC)
            elapsed_ns = time.monotonic_ns() - started_ns
            body = document.encode("utf-8")
            response_headers = {} if response is None else {
                name: value for name, value in (await response.all_headers()).items()
                if name not in {"content-encoding", "content-length"}
            }
            return FetchedResponse(
                requested_url=requested,
                request_method="GET",
                request_body=None,
                request_content_type=None,
                body=body,
                status_code=None if response is None else response.status,
                # page.content() is a DOM serialization, not the original
                # response bytes. Its encoding must describe the UTF-8 above.
                content_type="text/html; charset=utf-8",
                final_url=canonical_wire_url(page.url),
                headers=response_headers,
                cookies=tuple(await context.cookies()),
                finished_at=finished_at,
                elapsed_ns=elapsed_ns,
            )
        finally:
            if context is not None:
                await asyncio.wait_for(context.close(), timeout=5)

    async def _require_browser(self):
        async with self._launch_lock:
            if self._browser is not None:
                return self._browser
            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                raise RuntimeError("Playwright browser support is unavailable") from exc
            manager = async_playwright()
            starting = asyncio.create_task(manager.__aenter__())
            playwright = None
            try:
                try:
                    playwright = await asyncio.shield(starting)
                except asyncio.CancelledError:
                    playwright = await asyncio.wait_for(starting, timeout=5)
                    raise
                browser = await playwright.chromium.launch(headless=True)
            except BaseException:
                if playwright is not None:
                    await asyncio.wait_for(manager.__aexit__(None, None, None), timeout=5)
                raise
            self._manager = manager
            self._browser = browser
            return browser

    async def _shutdown(self) -> None:
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            if self._browser is not None:
                await asyncio.wait_for(self._browser.close(), timeout=5)
        finally:
            self._browser = None
            if self._manager is not None:
                await asyncio.wait_for(self._manager.__aexit__(None, None, None), timeout=5)
                self._manager = None

    def close(self) -> None:
        """Wait for outstanding contexts, then close the browser and its driver."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            loop = self._loop
            if loop is None:
                return
            future = asyncio.run_coroutine_threadsafe(self._shutdown(), loop)
        try:
            future.result()
        finally:
            loop.call_soon_threadsafe(loop.stop)
            self._thread.join()
            loop.close()

    def __enter__(self) -> DirectBrowserClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        del exc_info
        self.close()


__all__ = ["DirectBrowserClient"]
