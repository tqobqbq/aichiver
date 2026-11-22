from __future__ import annotations

import asyncio
import sys
from concurrent.futures import CancelledError, ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event
import time
from types import SimpleNamespace

import pytest

from aichiver.infra.browser import DirectBrowserClient
from aichiver.packages.cell import RunCancellation
from aichiver.packages.contracts import PackageCallCancelled


def _cancellation(deadline=None, signal=None):
    cancellation = RunCancellation(signal)
    cancellation.deadline = deadline
    return cancellation


class _Page:
    url = "https://example.com/"

    def __init__(self):
        self.navigations = []

    async def goto(self, url, **kwargs):
        self.navigations.append((url, kwargs))
        async def all_headers():
            return {"content-type": "text/html"}
        return SimpleNamespace(status=200, all_headers=all_headers)

    async def content(self):
        return "<html>page</html>"


class _Context:
    def __init__(self):
        self.page = _Page()
        self.closed = False
        self.input_cookies = []

    async def add_cookies(self, cookies):
        self.input_cookies = cookies

    async def new_page(self):
        return self.page

    async def cookies(self):
        return []

    async def close(self):
        self.closed = True


class _Browser:
    def __init__(self):
        self.contexts = []
        self.options = []

    async def new_context(self, **_kwargs):
        self.options.append(_kwargs)
        context = _Context()
        self.contexts.append(context)
        return context


def test_browser_preserves_invalid_external_content_type_without_losing_snapshot(monkeypatch):
    headers = {"content-type": "image/gif, image/gif", "etag": '"original"'}
    async def goto(self, url, **kwargs):
        async def all_headers():
            return headers
        return SimpleNamespace(status=200, all_headers=all_headers)
    monkeypatch.setattr(_Page, "goto", goto)
    browser = _Browser()
    async def require_browser():
        return browser
    with DirectBrowserClient() as direct:
        monkeypatch.setattr(direct, "_require_browser", require_browser)
        response = direct.fetch("https://example.com/")
    assert response.content_type == 'text/html; charset="utf-8"'
    assert response.headers == headers
    assert response.body == b"<html>page</html>"
    assert response.status_code == 200
    assert browser.contexts[0].closed


def test_browser_applies_named_route_and_cookies_only_to_one_context(monkeypatch):
    browser = _Browser()
    async def require_browser():
        return browser
    with DirectBrowserClient(proxy_routes={"sample": "http://127.0.0.1:4567"}) as direct:
        monkeypatch.setattr(direct, "_require_browser", require_browser)
        direct.fetch("https://example.com/item", proxy_route="sample", headers={"X-Test": "yes"},
                     cookies=({"name": "token", "value": "a", "path": "/", "expires": None},))
        direct.fetch("https://example.com/item", proxy_route="direct")
        assert browser.options == [
            {"extra_http_headers": {"X-Test": "yes"}, "proxy": {"server": "http://127.0.0.1:4567"}},
            {"extra_http_headers": {}},
        ]
        assert browser.contexts[0].input_cookies == [{"name": "token", "value": "a", "url": "https://example.com/"}]
        assert browser.contexts[1].input_cookies == []
        with pytest.raises(ValueError, match="mutually exclusive"):
            direct.fetch("https://example.com/", proxy_route="direct", proxy_url="http://example.test")
        assert len(browser.contexts) == 2


def test_browser_dom_snapshot_declares_its_actual_encoding(monkeypatch):
    from aichiver.parsing.text_encoding import decode_document

    document = '<meta charset="Shift_JIS"><p>日本語 ①</p>'

    async def goto(self, url, **kwargs):
        async def all_headers():
            return {
                "content-type": "text/html; charset=Shift_JIS",
                "content-encoding": "gzip", "content-length": "123",
            }
        return SimpleNamespace(status=200, all_headers=all_headers)

    async def content(self):
        return document

    async def require_browser():
        return _Browser()

    monkeypatch.setattr(_Page, "goto", goto)
    monkeypatch.setattr(_Page, "content", content)
    with DirectBrowserClient() as direct:
        monkeypatch.setattr(direct, "_require_browser", require_browser)
        response = direct.fetch("https://example.com/")
    assert response.body == document.encode("utf-8")
    assert response.content_type == 'text/html; charset="utf-8"'
    assert response.content_encoding is None
    assert response.headers == {"content-type": "text/html; charset=Shift_JIS"}
    assert decode_document(response.decoded_body(), response.content_type).text == document


def test_browser_returns_full_context_cookie_snapshot(monkeypatch):
    initial = {"name": "login", "value": "saved", "domain": "example.com", "path": "/"}
    subresource = {"name": "cdn", "value": "loaded", "domain": "cdn.test", "path": "/"}
    browser = _Browser()

    async def cookies(self):
        return [*self.input_cookies, subresource]

    async def require_browser():
        return browser

    monkeypatch.setattr(_Context, "cookies", cookies)
    with DirectBrowserClient() as direct:
        monkeypatch.setattr(direct, "_require_browser", require_browser)
        response = direct.fetch("https://example.com/", cookies=(initial,))
    assert response.cookies == (initial, subresource)
    assert browser.contexts[0].closed


def test_browser_timing_covers_navigation_and_snapshot_only(monkeypatch) -> None:
    clock = SimpleNamespace(now=0)
    finished_at = datetime(2026, 10, 16, tzinfo=UTC)
    monkeypatch.setattr(
        "aichiver.infra.browser.time", SimpleNamespace(monotonic_ns=lambda: clock.now),
    )
    monkeypatch.setattr(
        "aichiver.infra.browser.datetime", SimpleNamespace(now=lambda _tz: finished_at),
    )

    class Page(_Page):
        async def goto(self, url, **kwargs):
            clock.now += 2_000_000_000
            return await super().goto(url, **kwargs)

        async def content(self):
            clock.now += 1_000_000_000
            return await super().content()

    class Context(_Context):
        async def new_page(self):
            clock.now += 7_000_000_000
            return Page()

        async def cookies(self):
            clock.now += 5_000_000_000
            return []

        async def close(self):
            clock.now += 11_000_000_000
            await super().close()

    class Browser:
        async def new_context(self, **_kwargs):
            clock.now += 13_000_000_000
            return Context()

    async def require_browser():
        clock.now += 17_000_000_000
        return Browser()

    with DirectBrowserClient() as direct:
        monkeypatch.setattr(direct, "_require_browser", require_browser)
        response = direct.fetch("https://example.com/")

    assert clock.now == 56_000_000_000
    assert response.finished_at == finished_at
    assert response.elapsed_ns == 3_000_000_000


@pytest.mark.parametrize("requested, expected_ms", [(None, 17_000), (2.5, 2500)])
def test_long_operation_preserves_the_browser_request_timeout(
    monkeypatch, requested, expected_ms
) -> None:
    browser = _Browser()
    direct = DirectBrowserClient(timeout_seconds=17.0)
    async def require_browser():
        return browser
    monkeypatch.setattr(direct, "_require_browser", require_browser)
    with direct.operation(_cancellation(deadline=time.monotonic() + 7200)):
        response = direct.fetch("https://example.com/", timeout_seconds=requested)

    direct.close()
    assert response.status_code == 200
    assert browser.contexts[0].page.navigations[0][1]["timeout"] == expected_ms
    assert browser.contexts[0].closed


def test_browser_keeps_its_standalone_default_timeout(monkeypatch) -> None:
    browser = _Browser()
    direct = DirectBrowserClient()
    async def require_browser():
        return browser
    monkeypatch.setattr(direct, "_require_browser", require_browser)
    direct.fetch("https://example.com/")

    direct.close()
    assert browser.contexts[0].page.navigations[0][1]["timeout"] == 30_000


def test_browser_deadline_only_shortens_navigation_timeout(monkeypatch) -> None:
    browser = _Browser()
    direct = DirectBrowserClient(timeout_seconds=17.0)
    async def require_browser():
        return browser
    monkeypatch.setattr(direct, "_require_browser", require_browser)
    with direct.operation(_cancellation(deadline=time.monotonic() + 5)):
        direct.fetch("https://example.com/")

    direct.close()
    assert 1 <= browser.contexts[0].page.navigations[0][1]["timeout"] <= 5000
    assert browser.contexts[0].closed


def test_cancellation_during_browser_start_prevents_navigation(monkeypatch) -> None:
    browser = _Browser()
    signal = Event()
    direct = DirectBrowserClient()

    async def start_browser():
        signal.set()
        return browser

    monkeypatch.setattr(direct, "_require_browser", start_browser)
    with direct.operation(_cancellation(signal=signal)):
        with pytest.raises(PackageCallCancelled):
            direct.fetch("https://example.com/")

    direct.close()
    assert browser.contexts == []


def test_concurrent_browser_fetches_cancel_independently_and_close_contexts(monkeypatch) -> None:
    contexts = []
    started = Event()
    cancel = Event()

    class Page(_Page):
        async def goto(self, url, **kwargs):
            if url.endswith("/cancel"):
                started.set()
                await asyncio.Event().wait()
            else:
                assert started.is_set()
            return await super().goto(url, **kwargs)

    class Browser:
        async def new_context(self, **kwargs):
            context = _Context()
            context.page = Page()
            contexts.append(context)
            return context

    direct = DirectBrowserClient()

    async def require_browser():
        return browser

    browser = Browser()
    monkeypatch.setattr(direct, "_require_browser", require_browser)

    def cancelled_fetch():
        with direct.operation(_cancellation(signal=cancel)):
            with pytest.raises(PackageCallCancelled):
                direct.fetch("https://example.com/cancel")

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            cancelled = executor.submit(cancelled_fetch)
            assert started.wait(timeout=2)
            other = executor.submit(direct.fetch, "https://example.com/success")
            assert other.result(timeout=2).status_code == 200
            cancel.set()
            cancelled.result(timeout=2)
        assert len(contexts) == 2
        assert all(context.closed for context in contexts)
    finally:
        direct.close()
    assert not direct._thread.is_alive()


def test_close_cancels_active_browser_fetch_and_cleans_context(monkeypatch) -> None:
    started = Event()
    context = _Context()

    async def goto(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    context.page.goto = goto

    class Browser:
        async def new_context(self, **kwargs):
            return context

    async def require_browser():
        return Browser()

    direct = DirectBrowserClient()
    monkeypatch.setattr(direct, "_require_browser", require_browser)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(direct.fetch, "https://example.com/")
        assert started.wait(timeout=2)
        direct.close()
        with pytest.raises(CancelledError):
            future.result(timeout=2)
    assert context.closed
    assert not direct._thread.is_alive()


def test_concurrent_fetches_start_one_browser_and_owner_closes_it(monkeypatch) -> None:
    started = []
    contexts = []
    stopped = []

    class Browser:
        async def new_context(self, **kwargs):
            context = _Context()
            contexts.append(context)
            return context

        async def close(self):
            stopped.append("browser")

    class Playwright:
        def __init__(self):
            self.chromium = self

        async def __aenter__(self):
            started.append("driver")
            await asyncio.sleep(0.02)
            return self

        async def launch(self, **kwargs):
            started.append("browser")
            await asyncio.sleep(0.02)
            return Browser()

        async def __aexit__(self, *args):
            stopped.append("driver")

    monkeypatch.setitem(
        sys.modules,
        "playwright.async_api",
        SimpleNamespace(async_playwright=Playwright),
    )
    with DirectBrowserClient() as direct:
        with ThreadPoolExecutor(max_workers=2) as executor:
            requests = [executor.submit(direct.fetch, "https://example.com/") for _ in range(2)]
            for request in requests:
                assert request.result(timeout=2).status_code == 200
        assert started == ["driver", "browser"]
        assert len(contexts) == 2
        assert all(context.closed for context in contexts)
        assert stopped == []
    assert stopped == ["browser", "driver"]


def test_cancellation_during_context_creation_reclaims_created_context(monkeypatch) -> None:
    started = Event()
    signal = Event()
    context = _Context()

    class Browser:
        async def new_context(self, **kwargs):
            started.set()
            await asyncio.sleep(0.1)
            return context

    async def require_browser():
        return Browser()

    with DirectBrowserClient() as direct:
        monkeypatch.setattr(direct, "_require_browser", require_browser)

        def fetch():
            with direct.operation(_cancellation(signal=signal)):
                with pytest.raises(PackageCallCancelled):
                    direct.fetch("https://example.com/")
            assert context.closed

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(fetch)
            assert started.wait(timeout=2)
            signal.set()
            future.result(timeout=2)
    assert not context.page.navigations


def test_cancellation_during_driver_start_waits_for_then_closes_driver(monkeypatch) -> None:
    started = Event()
    cancel = Event()
    lifecycle = []

    class Playwright:
        async def __aenter__(self):
            started.set()
            await asyncio.sleep(0.1)
            lifecycle.append("started")
            return self

        async def __aexit__(self, *args):
            assert lifecycle == ["started"]
            lifecycle.append("stopped")

    monkeypatch.setitem(
        sys.modules,
        "playwright.async_api",
        SimpleNamespace(async_playwright=Playwright),
    )
    with DirectBrowserClient() as direct:
        def fetch():
            with direct.operation(_cancellation(signal=cancel)):
                with pytest.raises(PackageCallCancelled):
                    direct.fetch("https://example.com/")

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(fetch)
            assert started.wait(timeout=2)
            cancel.set()
            future.result(timeout=2)
    assert lifecycle == ["started", "stopped"]
