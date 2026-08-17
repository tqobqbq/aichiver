from __future__ import annotations

import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from webarchiver.capture.playwright_capture import capture_with_playwright
from webarchiver.capture.requests_capture import fetch_url


pytestmark = [pytest.mark.integration, pytest.mark.live_network]


@pytest.fixture(autouse=True)
def require_live_smoke_opt_in() -> None:
    if os.environ.get("WEBARCHIVER_LIVE_SMOKE", "").strip() != "1":
        pytest.skip("set WEBARCHIVER_LIVE_SMOKE=1 to run fetch live smoke tests")


@pytest.fixture
def local_site() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SmokeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_requests_capture_fetches_local_static_site(local_site: str) -> None:
    result = fetch_url(f"{local_site}/static")

    assert result.status_code == 200
    assert result.final_url == f"{local_site}/static"
    assert "requests smoke page" in (result.html or "")
    assert {cookie["name"] for cookie in result.metadata["cookies"]} == {"local_seen"}


def test_playwright_capture_renders_local_static_site(monkeypatch, local_site: str) -> None:
    from webarchiver.capture.network_policy import NetworkRouteAction, NetworkRouteDecision

    _require_playwright_browser()
    monkeypatch.setattr(
        "webarchiver.capture.playwright_capture.decide_network_route",
        lambda url, *, resource_type, method: NetworkRouteDecision(NetworkRouteAction.PASS_THROUGH, "local_smoke"),
    )

    result = capture_with_playwright(f"{local_site}/app")

    assert result.metadata["transport"] == "playwright"
    assert "rendered by playwright" in (result.html or "")
    assert any(request["url"] == f"{local_site}/app" for request in result.metadata["network_requests"])


def test_requests_capture_fetches_configured_external_url() -> None:
    url = os.environ.get("WEBARCHIVER_LIVE_REQUESTS_URL", "").strip()
    if not url:
        pytest.skip("WEBARCHIVER_LIVE_REQUESTS_URL is not configured")

    result = fetch_url(url)

    assert result.status_code is not None
    assert 200 <= result.status_code < 400
    assert result.raw_bytes


def test_playwright_capture_fetches_configured_external_url() -> None:
    url = os.environ.get("WEBARCHIVER_LIVE_PLAYWRIGHT_URL", "").strip()
    if not url:
        pytest.skip("WEBARCHIVER_LIVE_PLAYWRIGHT_URL is not configured")
    _require_playwright_browser()

    result = capture_with_playwright(url)

    assert result.metadata["transport"] == "playwright"
    assert result.status_code is None or 200 <= result.status_code < 400
    assert result.raw_bytes


class _SmokeHandler(BaseHTTPRequestHandler):
    server_version = "WebArchiverSmoke/1.0"

    def do_GET(self) -> None:
        if self.path == "/static":
            self._send(
                200,
                "<html><body><h1>requests smoke page</h1></body></html>",
                {"Set-Cookie": "local_seen=1; Path=/"},
            )
        elif self.path == "/app":
            self._send(
                200,
                """<html><body><div id="status">loading</div>
                <script>
                document.querySelector("#status").textContent = "rendered by playwright";
                </script></body></html>""",
            )
        else:
            self._send(404, "not found", {"content-type": "text/plain"})

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, status: int, body: str, headers: dict[str, str] | None = None) -> None:
        body_bytes = body.encode("utf-8")
        header_map = {"content-type": "text/html; charset=utf-8", **(headers or {})}
        self.send_response(status)
        for key, value in header_map.items():
            self.send_header(key, value)
        self.send_header("content-length", str(len(body_bytes)))
        self.end_headers()
        self.wfile.write(body_bytes)


def _require_playwright_browser() -> None:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            browser.close()
    except Exception as exc:
        pytest.skip(f"Playwright browser unavailable: {type(exc).__name__}: {exc}")
