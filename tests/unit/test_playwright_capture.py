import builtins
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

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

    @property
    def request(self):
        return type(
            "FakeResponseRequest",
            (),
            {"url": self.url, "redirected_from": None},
        )()


def _install_fake_playwright(
    monkeypatch,
    *,
    goto_response,
    page_html: str,
    goto_error: BaseException | None = None,
    load_error: BaseException | None = None,
    routed_urls: list[str] | None = None,
    observed_context_kwargs: dict[str, object] | None = None,
) -> list[tuple]:
    calls: list[tuple] = []

    class FakePage:
        url = "https://example.com/"
        route_handler = None
        cdp_session = None

        def route(self, pattern, handler) -> None:
            self.route_handler = handler

        def route_web_socket(self, pattern, handler) -> None:
            calls.append(("route_web_socket", pattern))

        def on(self, event_name, handler) -> None:
            pass

        def goto(self, url, wait_until, timeout):
            calls.append(("goto", url, wait_until, timeout))
            if goto_error is not None:
                raise goto_error
            for index, routed_url in enumerate(routed_urls or []):
                if self.cdp_session is not None:
                    assert self.cdp_session.request_handler is not None
                    self.cdp_session.request_handler(
                        {
                            "requestId": f"request-{index}",
                            "request": {
                                "url": routed_url,
                                "method": "GET",
                                "headers": {"Accept": "text/html"},
                            },
                            "resourceType": "Document",
                            **(
                                {"redirectedRequestId": f"request-{index - 1}"}
                                if index > 0
                                and routed_url
                                == "https://other.example/redirected"
                                else {}
                            ),
                        }
                    )
                    continue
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

                    def continue_(self, **kwargs):
                        calls.append(("route_continue", routed_url, kwargs))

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

        def new_cdp_session(self, page):
            calls.append(("new_cdp_session", page))

            class FakeCdpSession:
                request_handler = None

                def on(self, event_name, handler):
                    assert event_name == "Fetch.requestPaused"
                    self.request_handler = handler

                def send(self, method, parameters=None):
                    calls.append(("cdp_send", method, parameters or {}))

            session = FakeCdpSession()
            page.cdp_session = session
            return session

        def storage_state(self):
            return {"cookies": [], "origins": []}

    class FakeBrowser:
        def new_context(self, **kwargs):
            if observed_context_kwargs is not None:
                observed_context_kwargs.update(kwargs)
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


def test_playwright_multipart_related_with_html_type_archives_original_bytes(
    monkeypatch,
) -> None:
    multipart_bytes = (
        b"--outer\r\n"
        b"Content-Type: text/html\r\n\r\n"
        b"<html><body>original part</body></html>\r\n"
        b"--outer--\r\n"
    )
    content_type = 'multipart/related; type="text/html"; boundary=outer'
    response = _FakeResponse(
        headers={"content-type": content_type},
        body=multipart_bytes,
    )
    _install_fake_playwright(
        monkeypatch,
        goto_response=response,
        page_html="<html><body>Chromium-selected root part</body></html>",
    )

    result = capture_with_playwright("https://example.com/archive.mhtml")

    assert result.content_type == content_type
    assert result.raw_bytes == multipart_bytes
    assert result.html is None
    assert result.text_content is None


@pytest.mark.parametrize(
    "content_type",
    (
        "text/html; boundary=wire",
        'application/xhtml+xml; boundary="wire"; charset=utf-8',
    ),
)
def test_playwright_html_media_with_wire_boundary_archives_original_bytes(
    monkeypatch,
    content_type: str,
) -> None:
    wire_bytes = b"--wire\r\nContent-Type: text/plain\r\n\r\noriginal\r\n--wire--\r\n"
    response = _FakeResponse(
        headers={"content-type": content_type},
        body=wire_bytes,
    )
    _install_fake_playwright(
        monkeypatch,
        goto_response=response,
        page_html="<html><body>Chromium interpretation</body></html>",
    )

    result = capture_with_playwright("https://example.com/framed")

    assert result.content_type == content_type
    assert result.raw_bytes == wire_bytes
    assert result.html is None
    assert result.text_content is None


@pytest.mark.parametrize(
    "content_type",
    (
        'text/html; boundary=""',
        "text/html; boundary",
        'text/html; boundary="invalid@boundary"',
    ),
)
def test_playwright_invalid_or_empty_wire_boundary_keeps_rendered_html(
    monkeypatch,
    content_type: str,
) -> None:
    rendered = "<html><body>rendered</body></html>"
    response = _FakeResponse(
        headers={"content-type": content_type},
        body=b"network bytes",
    )
    _install_fake_playwright(
        monkeypatch,
        goto_response=response,
        page_html=rendered,
    )

    result = capture_with_playwright("https://example.com/not-framed")

    assert result.raw_bytes == rendered.encode("utf-8")
    assert result.html == rendered
    assert result.text_content == rendered


def test_playwright_wire_boundary_never_falls_back_to_rendered_dom(
    monkeypatch,
) -> None:
    class UnavailableBodyResponse(_FakeResponse):
        def body(self) -> bytes:
            raise RuntimeError("body unavailable")

    response = UnavailableBodyResponse(
        headers={"content-type": "text/html; boundary=wire"},
    )
    _install_fake_playwright(
        monkeypatch,
        goto_response=response,
        page_html="<html><body>must not be archived</body></html>",
    )

    with pytest.raises(
        RuntimeError,
        match="boundary-framed Playwright response body is unavailable",
    ):
        capture_with_playwright("https://example.com/framed")


def test_playwright_xhtml_response_still_archives_rendered_dom(monkeypatch) -> None:
    response = _FakeResponse(
        headers={"content-type": "Application/XHTML+XML; charset=iso-8859-1"},
        body=b"network xhtml",
    )
    rendered = "<html xmlns=\"http://www.w3.org/1999/xhtml\"><body>日本語</body></html>"
    _install_fake_playwright(
        monkeypatch,
        goto_response=response,
        page_html=rendered,
    )

    result = capture_with_playwright("https://example.com/page.xhtml")

    assert result.content_type == "application/xhtml+xml; charset=utf-8"
    assert result.raw_bytes == rendered.encode("utf-8")
    assert result.html == rendered
    assert result.text_content == rendered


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

    def fake_fetch_url(
        url: str,
        *,
        proxy=None,
        user_agent=None,
        headers=None,
        initial_headers_only=False,
        url_validator=None,
    ):
        called.update(
            {
                "url": url,
                "proxy": proxy,
                "user_agent": user_agent,
                "headers": headers,
                "initial_headers_only": initial_headers_only,
                "url_validator": url_validator,
            }
        )
        return fallback

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.setattr("webarchiver.capture.playwright_capture.fetch_url", fake_fetch_url)

    result = capture_with_playwright(
        "https://example.com/",
        proxy="http://proxy",
        user_agent="ua",
        headers={"Referer": "https://example.com/gallery"},
    )

    assert result is fallback
    assert called == {
        "url": "https://example.com/",
        "proxy": "http://proxy",
        "user_agent": "ua",
        "headers": {"Referer": "https://example.com/gallery"},
        "initial_headers_only": True,
        "url_validator": None,
    }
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


def test_playwright_capture_does_not_set_context_wide_headers(monkeypatch) -> None:
    response = _FakeResponse(headers={"content-type": "text/html"})
    observed_context_kwargs: dict[str, object] = {}
    _install_fake_playwright(
        monkeypatch,
        goto_response=response,
        page_html="<html></html>",
        observed_context_kwargs=observed_context_kwargs,
    )

    capture_with_playwright(
        "https://example.com/",
        headers={"Referer": "https://example.com/gallery"},
    )

    assert "extra_http_headers" not in observed_context_kwargs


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

    assert any(
        call[0:2] == ("cdp_send", "Fetch.continueRequest")
        and call[2]["requestId"] == "request-0"
        for call in calls
    )
    assert any(
        call[0:2] == ("cdp_send", "Fetch.failRequest")
        and call[2]["requestId"] == "request-1"
        for call in calls
    )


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

        def continue_(self, **_kwargs) -> None:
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

        @property
        def request(self):
            return type(
                "FakeResponseRequest",
                (),
                {"url": self.url, "redirected_from": None},
            )()

    class FakePage:
        def __init__(self) -> None:
            self.url = "https://example.com/"
            self.route_handler = None
            self.response_handler = None

        def route(self, pattern, handler) -> None:
            assert pattern == "**/*"
            self.route_handler = handler

        def route_web_socket(self, pattern, handler) -> None:
            assert pattern == "**/*"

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
        "redirect_urls",
        "network_requests",
        "route_discovered_urls",
        "storage_state",
    }
    assert result.metadata["storage_state"] == {"cookies": [], "origins": []}
    assert result.artifacts == []


def test_playwright_headers_apply_only_to_exact_initial_document_request(
    monkeypatch,
) -> None:
    response = _FakeResponse(headers={"content-type": "text/html"})
    calls = _install_fake_playwright(
        monkeypatch,
        goto_response=response,
        page_html="<html></html>",
        routed_urls=[
            "https://example.com/preload.js",
            "https://example.com/start",
            "https://other.example/subresource.js",
        ],
    )

    capture_with_playwright(
        "https://example.com/start",
        headers={"Referer": "https://example.com/gallery"},
    )

    continued = [
        call
        for call in calls
        if call[0:2] == ("cdp_send", "Fetch.continueRequest")
    ]
    assert continued[0][2] == {"requestId": "request-0"}
    assert continued[1][2]["requestId"] == "request-1"
    assert {item["name"]: item["value"] for item in continued[1][2]["headers"]} == {
        "Accept": "text/html",
        "Referer": "https://example.com/gallery",
    }
    assert continued[2][2] == {"requestId": "request-2"}


def test_playwright_real_redirect_does_not_inherit_authored_initial_headers(
    monkeypatch,
) -> None:
    from webarchiver.capture.network_policy import (
        NetworkRouteAction,
        NetworkRouteDecision,
    )

    observed: list[tuple[str, dict[str, str]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            observed.append(
                (
                    self.path,
                    {name.casefold(): value for name, value in self.headers.items()},
                )
            )
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", "/final")
                self.end_headers()
                return
            body = b"<html><body>ok</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format, *_args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(
        "webarchiver.capture.playwright_capture.decide_network_route",
        lambda *_args, **_kwargs: NetworkRouteDecision(
            NetworkRouteAction.PASS_THROUGH,
            "local_test",
        ),
    )
    authored_referer = "https://origin.invalid/owner"
    try:
        with pytest.raises(
            RuntimeError,
            match="Playwright initial-header redirect is unsupported",
        ):
            capture_with_playwright(
                f"http://127.0.0.1:{server.server_port}/start",
                headers={
                    "Referer": authored_referer,
                    "X-Observation": "initial-only-canary",
                },
                fallback_to_requests=False,
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert [path for path, _headers in observed] == ["/start"]
    assert observed[0][1]["referer"] == authored_referer
    assert observed[0][1]["x-observation"] == "initial-only-canary"


def test_playwright_resource_urls_include_only_successful_http_responses(
    monkeypatch,
) -> None:
    class Response(_FakeResponse):
        def __init__(self, url: str, status: int) -> None:
            super().__init__(headers={"content-type": "text/html"}, status=status)
            self.url = url

    handlers: dict[str, object] = {}

    class Page:
        url = "https://example.com/"

        def route(self, _pattern, _handler):
            return None

        def route_web_socket(self, _pattern, _handler):
            return None

        def on(self, name, handler):
            handlers[name] = handler

        def goto(self, _url, **_kwargs):
            handlers["response"](Response("https://cdn.example/ok.js", 200))
            handlers["response"](Response("https://cdn.example/fail.js", 404))
            handlers["response"](Response("data:text/plain,local", 200))
            return Response("https://example.com/", 200)

        def wait_for_load_state(self, *_args, **_kwargs):
            return None

        def wait_for_timeout(self, *_args, **_kwargs):
            return None

        def content(self):
            return "<html></html>"

    class Context:
        def new_page(self):
            return Page()

        def storage_state(self):
            return {"cookies": [], "origins": []}

    class Browser:
        def new_context(self, **_kwargs):
            return Context()

        def close(self):
            return None

    class SyncPlaywright:
        def __enter__(self):
            chromium = type(
                "Chromium",
                (),
                {"launch": lambda _self, **_kwargs: Browser()},
            )()
            return type("Playwright", (), {"chromium": chromium})()

        def __exit__(self, *_args):
            return None

    monkeypatch.setitem(
        sys.modules,
        "playwright.sync_api",
        type(
            "FakeModule",
            (),
            {"sync_playwright": staticmethod(lambda: SyncPlaywright())},
        )(),
    )

    result = capture_with_playwright("https://example.com/")

    assert result.metadata["resource_urls"] == ["https://cdn.example/ok.js"]


def test_playwright_websocket_is_closed_and_fails_the_capture(monkeypatch) -> None:
    closed: list[tuple[int | None, str | None]] = []

    class FakePage:
        url = "https://example.com/"
        websocket_handler = None

        def route(self, _pattern, _handler):
            return None

        def route_web_socket(self, pattern, handler):
            assert pattern == "**/*"
            self.websocket_handler = handler

        def on(self, _event, _handler):
            return None

        def goto(self, _url, **_kwargs):
            route = type(
                "FakeWebSocketRoute",
                (),
                {
                    "close": lambda _self, *, code=None, reason=None: closed.append(
                        (code, reason)
                    )
                },
            )()
            self.websocket_handler(route)
            return _FakeResponse(headers={"content-type": "text/html"})

        def wait_for_load_state(self, *_args, **_kwargs):
            return None

        def wait_for_timeout(self, *_args, **_kwargs):
            return None

        def content(self):
            return "<html></html>"

    class FakeContext:
        def new_page(self):
            return FakePage()

    class FakeBrowser:
        def new_context(self, **_kwargs):
            return FakeContext()

        def close(self):
            return None

    class FakeSyncPlaywright:
        def __enter__(self):
            chromium = type(
                "FakeChromium",
                (),
                {"launch": lambda _self, **_kwargs: FakeBrowser()},
            )()
            return type("FakePlaywright", (), {"chromium": chromium})()

        def __exit__(self, *_args):
            return None

    monkeypatch.setitem(
        sys.modules,
        "playwright.sync_api",
        type(
            "FakeModule",
            (),
            {"sync_playwright": staticmethod(lambda: FakeSyncPlaywright())},
        )(),
    )

    from webarchiver.capture.network_policy import NetworkTargetBlocked

    with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
        capture_with_playwright("https://example.com/")

    assert closed == [(1008, "network boundary")]
