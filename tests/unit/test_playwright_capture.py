import builtins
import sys

import pytest

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.playwright_capture import capture_with_playwright


class _FakeResponse:
    def __init__(self, *, headers: dict[str, str], status: int = 200, body: bytes = b"") -> None:
        self.url = "https://example.com/"
        self.headers = headers
        self.status = status
        self._body = body

    def body(self) -> bytes:
        return self._body


def _install_fake_playwright(
    monkeypatch,
    *,
    goto_response,
    page_html: str,
    goto_error: BaseException | None = None,
    load_error: BaseException | None = None,
    routed_urls: list[str] | None = None,
) -> list[tuple]:
    calls: list[tuple] = []

    class FakePage:
        url = "https://example.com/"
        route_handler = None

        def route(self, pattern, handler) -> None:
            self.route_handler = handler

        def on(self, event_name, handler) -> None:
            pass

        def goto(self, url, wait_until, timeout):
            calls.append(("goto", url, wait_until, timeout))
            if goto_error is not None:
                raise goto_error
            for routed_url in routed_urls or []:
                request = type(
                    "FakeRequest",
                    (),
                    {
                        "url": routed_url,
                        "resource_type": "document",
                        "method": "GET",
                    },
                )()

                class FakeRoute:
                    def abort(self):
                        calls.append(("route_abort", routed_url))

                    def continue_(self):
                        calls.append(("route_continue", routed_url))

                assert self.route_handler is not None
                self.route_handler(FakeRoute(), request)
            return goto_response

        def wait_for_load_state(self, state, timeout):
            calls.append(("wait_for_load_state", state, timeout))
            if load_error is not None:
                raise load_error

        def wait_for_timeout(self, timeout):
            calls.append(("wait_for_timeout", timeout))

        def content(self):
            return page_html

    class FakeContext:
        def new_page(self):
            return FakePage()

        def storage_state(self):
            return {"cookies": [], "origins": []}

    class FakeBrowser:
        def new_context(self, **kwargs):
            return FakeContext()

        def close(self):
            pass

    class FakeChromium:
        def launch(self, **kwargs):
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

    class FakeSyncPlaywright:
        def __enter__(self):
            return FakePlaywright()

        def __exit__(self, exc_type, exc, tb):
            return None

    monkeypatch.setitem(
        sys.modules,
        "playwright.sync_api",
        type("FakeModule", (), {"sync_playwright": staticmethod(lambda: FakeSyncPlaywright())})(),
    )
    return calls


def test_playwright_non_html_response_archives_original_bytes(monkeypatch) -> None:
    pdf_bytes = b"%PDF-1.7 fake-document"
    response = _FakeResponse(headers={"content-type": "application/pdf"}, body=pdf_bytes)
    _install_fake_playwright(
        monkeypatch,
        goto_response=response,
        page_html="<html><body><embed type='application/pdf'></body></html>",
    )

    result = capture_with_playwright("https://example.com/report.pdf")

    assert result.content_type == "application/pdf"
    # the artifact source must be the network response, not Chromium's DOM wrapper
    assert result.raw_bytes == pdf_bytes
    # and no consumer may mistake the wrapper DOM for page content
    assert result.html is None
    assert result.text_content is None


def test_playwright_missing_content_type_describes_rendered_utf8_html(monkeypatch) -> None:
    response = _FakeResponse(headers={}, body=b"opaque")
    _install_fake_playwright(
        monkeypatch,
        goto_response=response,
        page_html="<html><body>ok</body></html>",
    )

    result = capture_with_playwright("https://example.com/")

    assert result.content_type == "text/html; charset=utf-8"
    # Header-less responses count as HTML: the rendered DOM is all we have, and
    # page.content() is encoded to UTF-8 for the returned bytes.
    assert result.html == "<html><body>ok</body></html>"
    assert result.raw_bytes == b"<html><body>ok</body></html>"


def test_playwright_rewrites_html_charset_to_match_rendered_utf8_bytes(monkeypatch) -> None:
    response = _FakeResponse(headers={"content-type": "text/html; charset=Shift_JIS"})
    _install_fake_playwright(
        monkeypatch,
        goto_response=response,
        page_html="<html><body>日本語</body></html>",
    )

    result = capture_with_playwright("https://example.com/")

    assert result.content_type == "text/html; charset=utf-8"
    assert result.raw_bytes == "<html><body>日本語</body></html>".encode("utf-8")


def test_playwright_navigation_timeout_reads_current_dom_without_second_goto(monkeypatch) -> None:
    class TimeoutError(Exception):
        pass

    monkeypatch.setattr(
        "webarchiver.capture.playwright_capture.get_settings",
        lambda: type("Settings", (), {"default_playwright_timeout_seconds": 0.25})(),
    )
    calls = _install_fake_playwright(
        monkeypatch,
        goto_response=None,
        page_html="<html><body>partially loaded</body></html>",
        goto_error=TimeoutError("navigation timed out"),
        load_error=TimeoutError("load settle timed out"),
    )

    result = capture_with_playwright("https://example.com/slow")

    assert result.html == "<html><body>partially loaded</body></html>"
    assert [call for call in calls if call[0] == "goto"] == [
        ("goto", "https://example.com/slow", "domcontentloaded", 250)
    ]
    assert ("wait_for_load_state", "load", 250) in calls
    assert all("networkidle" not in call for call in calls)


def test_playwright_capture_callable() -> None:
    assert callable(capture_with_playwright)


def test_playwright_capture_fallback_records_reason_when_playwright_unavailable(monkeypatch) -> None:
    original_import = builtins.__import__
    fallback = CaptureResult(
        request_url="https://example.com/",
        final_url="https://example.com/",
        status_code=200,
        metadata={"headers": {"content-type": "text/html"}, "transport": "requests"},
    )
    called: dict[str, object] = {}

    def fake_import(name, *args, **kwargs):
        if name == "playwright.sync_api":
            raise ImportError("not installed")
        return original_import(name, *args, **kwargs)

    def fake_fetch_url(url: str, *, proxy=None, user_agent=None):
        called.update({"url": url, "proxy": proxy, "user_agent": user_agent})
        return fallback

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.setattr("webarchiver.capture.playwright_capture.fetch_url", fake_fetch_url)

    result = capture_with_playwright("https://example.com/", proxy="http://proxy", user_agent="ua")

    assert result is fallback
    assert called == {"url": "https://example.com/", "proxy": "http://proxy", "user_agent": "ua"}
    assert result.metadata["transport"] == "requests"
    assert result.metadata["requested_transport"] == "playwright"
    assert result.metadata["transport_fallback_reason"] == "playwright_unavailable"
    assert result.metadata["transport_fallback_error_kind"] == "ImportError"


def test_playwright_capture_can_require_the_browser_transport(monkeypatch) -> None:
    original_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "playwright.sync_api":
            raise ImportError("not installed")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    with pytest.raises(RuntimeError, match="Playwright is unavailable"):
        capture_with_playwright(
            "https://example.com/",
            fallback_to_requests=False,
        )


def test_playwright_url_validator_blocks_redirect_navigation(monkeypatch) -> None:
    from webarchiver.capture.network_policy import NetworkTargetBlocked

    response = _FakeResponse(headers={"content-type": "text/html"})
    calls = _install_fake_playwright(
        monkeypatch,
        goto_response=response,
        page_html="<html><body>must not be returned</body></html>",
        routed_urls=[
            "https://public.example/start",
            "https://private-dns.example/admin",
        ],
    )

    def validate(url: str) -> None:
        if "private-dns.example" in url:
            raise NetworkTargetBlocked("non_public_target")

    with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
        capture_with_playwright(
            "https://public.example/start",
            url_validator=validate,
        )

    assert ("route_continue", "https://public.example/start") in calls
    assert ("route_abort", "https://private-dns.example/admin") in calls


def test_playwright_capture_records_route_discovered_urls_with_temporary_response_bodies(monkeypatch) -> None:
    from webarchiver.capture.network_policy import NetworkRouteAction, NetworkRouteDecision

    class FakeRequest:
        def __init__(self, url: str, resource_type: str = "script", method: str = "GET") -> None:
            self.url = url
            self.resource_type = resource_type
            self.method = method
            self.actions: list[str] = []

        def abort(self) -> None:
            self.actions.append("abort")

        def continue_(self) -> None:
            self.actions.append("continue")

    class FakeRoute:
        def __init__(self, request: FakeRequest) -> None:
            self.request = request

        def abort(self) -> None:
            self.request.abort()

        def continue_(self) -> None:
            self.request.continue_()

    class FakeResponse:
        def __init__(
            self,
            url: str = "https://example.com/",
            body: bytes = b"<html><body>ok</body></html>",
            headers: dict[str, str] | None = None,
            status: int = 200,
        ) -> None:
            self.url = url
            self._body = body
            self.headers = headers or {"content-type": "text/html"}
            self.status = status

        def body(self) -> bytes:
            return self._body

    class FakePage:
        def __init__(self) -> None:
            self.url = "https://example.com/"
            self.route_handler = None
            self.response_handler = None

        def route(self, pattern, handler) -> None:
            assert pattern == "**/*"
            self.route_handler = handler

        def goto(self, url, wait_until, timeout):
            assert self.route_handler is not None
            assert self.response_handler is not None
            assert wait_until == "domcontentloaded"
            for request in [
                FakeRequest("https://cdn.example.com/app.js", "script"),
                FakeRequest("https://tracker.example.com/pixel", "image"),
                FakeRequest("http://127.0.0.1/admin", "document"),
            ]:
                self.route_handler(FakeRoute(request), request)
                if request.url == "https://cdn.example.com/app.js":
                    self.response_handler(
                        FakeResponse(
                            request.url,
                            b"console.log('ok')",
                            {"content-type": "application/javascript"},
                            200,
                        )
                    )
                if request.url == "https://tracker.example.com/pixel":
                    self.response_handler(FakeResponse(request.url, b"pixel", {"content-type": "image/gif"}, 204))
            return FakeResponse()

        def wait_for_load_state(self, state, timeout):
            assert state == "load"
            assert timeout <= 2000

        def wait_for_timeout(self, timeout):
            assert timeout <= 250

        def content(self):
            return "<html><body>ok</body></html>"

        def on(self, event_name, handler) -> None:
            assert event_name == "response"
            self.response_handler = handler

    class FakeBrowser:
        def __init__(self) -> None:
            self.page = FakePage()

        def new_context(self, **kwargs):
            self.context_kwargs = kwargs
            return FakeContext(self.page)

        def close(self):
            pass

    class FakeContext:
        def __init__(self, page) -> None:
            self.page = page

        def new_page(self):
            return self.page

        def storage_state(self):
            return {"cookies": [], "origins": []}

    class FakeChromium:
        def launch(self, **kwargs):
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

    class FakeSyncPlaywright:
        def __enter__(self):
            return FakePlaywright()

        def __exit__(self, exc_type, exc, tb):
            return None

    def fake_decide(url: str, *, resource_type: str, method: str) -> NetworkRouteDecision:
        if "127.0.0.1" in url:
            return NetworkRouteDecision(NetworkRouteAction.BLOCK, "private_network")
        if "tracker" in url:
            return NetworkRouteDecision(NetworkRouteAction.PASS_THROUGH, "analytics")
        return NetworkRouteDecision(NetworkRouteAction.ROUTE_AS_CRAWL, "default_route_as_crawl")

    monkeypatch.setitem(
        __import__("sys").modules,
        "playwright.sync_api",
        type("FakeModule", (), {"sync_playwright": staticmethod(lambda: FakeSyncPlaywright())})(),
    )
    monkeypatch.setattr("webarchiver.capture.playwright_capture.decide_network_route", fake_decide)

    result = capture_with_playwright("https://example.com/")

    assert result.metadata["network_requests"] == [
        {
            "url": "https://cdn.example.com/app.js",
            "method": "GET",
            "resource_type": "script",
            "action": "route_as_crawl",
            "reason": "default_route_as_crawl",
        },
        {
            "url": "https://tracker.example.com/pixel",
            "method": "GET",
            "resource_type": "image",
            "action": "pass_through",
            "reason": "analytics",
        },
        {
            "url": "http://127.0.0.1/admin",
            "method": "GET",
            "resource_type": "document",
            "action": "block",
            "reason": "private_network",
        },
    ]
    assert result.metadata["route_discovered_urls"] == ["https://cdn.example.com/app.js"]
    assert set(result.metadata) == {
        "headers",
        "transport",
        "resource_urls",
        "network_requests",
        "route_discovered_urls",
        "storage_state",
    }
    assert result.metadata["storage_state"] == {"cookies": [], "origins": []}
    assert result.artifacts == []
