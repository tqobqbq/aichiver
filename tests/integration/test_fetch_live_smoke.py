from __future__ import annotations

import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.capture.escalation.credentials import store_credential
from webarchiver.capture.escalation.orchestrator import CaptureOrchestrator
from webarchiver.capture.escalation.session import ApexSessionStore
from webarchiver.capture.playwright_capture import capture_with_playwright
from webarchiver.capture.requests_capture import fetch_url
from webarchiver.db.models import PendingHumanChallenge
from webarchiver.db.session import Base
from webarchiver.settings import Settings
from webarchiver.storage.shared import get_or_create_apex_domain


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


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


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


def test_escalation_smoke_parks_simulated_cloudflare(db, local_site: str) -> None:
    orchestrator = CaptureOrchestrator(
        settings=Settings(default_request_timeout_seconds=2, default_playwright_timeout_seconds=2),
        browser_transport=fetch_url,
    )

    result = orchestrator.capture(f"{local_site}/cloudflare", requests_transport=fetch_url, db=db)

    assert result.metadata["escalation"] == {"outcome": "pending_human", "challenge_kind": "cloudflare"}
    parked = db.query(PendingHumanChallenge).one()
    assert parked.challenge_kind == "cloudflare"
    assert parked.status == "pending"


def test_escalation_smoke_parks_simulated_captcha(db, local_site: str) -> None:
    orchestrator = CaptureOrchestrator(
        settings=Settings(default_request_timeout_seconds=2, default_playwright_timeout_seconds=2),
        browser_transport=fetch_url,
    )

    result = orchestrator.capture(f"{local_site}/captcha", requests_transport=fetch_url, db=db)

    assert result.metadata["escalation"] == {"outcome": "pending_human", "challenge_kind": "recaptcha"}
    parked = db.query(PendingHumanChallenge).one()
    assert parked.challenge_kind == "recaptcha"
    assert parked.status == "pending"


def test_escalation_smoke_logs_in_to_local_form(db, local_site: str) -> None:
    private_url = f"{local_site}/private"
    apex = get_or_create_apex_domain(db, private_url)
    db.flush()
    store_credential(
        db,
        apex_domain_id=apex.id,
        login_url=f"{local_site}/login",
        username="alice",
        secret="secret",
        success_markers=["Logout"],
    )
    orchestrator = CaptureOrchestrator(settings=Settings(default_request_timeout_seconds=2))

    result = orchestrator.capture(private_url, requests_transport=fetch_url, db=db)

    assert result.status_code == 200
    assert "private content" in (result.html or "")
    state = ApexSessionStore(db).load(apex.id)
    assert state.auth_state == "logged_in"
    assert "sid" in {cookie["name"] for cookie in state.cookies["cookies"]}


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
        elif self.path == "/cloudflare":
            self._send(
                503,
                "<html><title>Just a moment...</title><div id='challenge-platform'></div></html>",
                {"cf-mitigated": "challenge"},
            )
        elif self.path == "/captcha":
            self._send(200, '<html><body><form><div class="g-recaptcha" data-sitekey="local"></div></form></body></html>')
        elif self.path == "/private":
            cookie = self.headers.get("Cookie", "")
            if "sid=ok" in cookie:
                self._send(200, "<html><body>private content</body></html>")
            else:
                self._send(
                    200,
                    '<html><body><form><input name="username"><input type="password" name="password"></form></body></html>',
                )
        elif self.path == "/login":
            self._send(
                200,
                """<html><body><form method="post">
                <input type="hidden" name="csrf" value="token">
                <input name="username"><input type="password" name="password">
                <button type="submit">Sign in</button></form></body></html>""",
                {"Set-Cookie": "login_form=1; Path=/"},
            )
        else:
            self._send(404, "not found", {"content-type": "text/plain"})

    def do_POST(self) -> None:
        if self.path != "/login":
            self._send(404, "not found", {"content-type": "text/plain"})
            return
        length = int(self.headers.get("Content-Length") or "0")
        fields = parse_qs(self.rfile.read(length).decode("utf-8"))
        if fields.get("username") == ["alice"] and fields.get("password") == ["secret"] and fields.get("csrf") == ["token"]:
            self._send(200, "<html><body>Logout</body></html>", {"Set-Cookie": "sid=ok; Path=/"})
        else:
            self._send(403, "forbidden", {"content-type": "text/plain"})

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
