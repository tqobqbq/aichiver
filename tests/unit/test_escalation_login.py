from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

import httpx

from webarchiver.capture.escalation.credentials import LoginCredential
from webarchiver.capture.escalation.login import attempt_login


def _client_returning(status: int, body: str, set_cookies: dict[str, str]):
    response = MagicMock()
    response.status_code = status
    response.text = body
    jar = httpx.Cookies()
    for name, value in set_cookies.items():
        jar.set(name, value, domain="example.com", path="/")
    client = MagicMock()
    client.__enter__.return_value = client
    client.post.return_value = response
    client.cookies = jar
    return client


def test_form_post_login_success_with_marker() -> None:
    cred = LoginCredential(
        apex_domain_id=1,
        login_url="https://example.com/login",
        username="alice",
        secret="pw",
        username_field="email",
        password_field="password",
        success_markers=["Logout"],
    )
    client = _client_returning(200, "<a>Logout</a>", {"session": "abc"})
    with patch("webarchiver.capture.escalation.login.httpx.Client", return_value=client) as mock_client:
        result = attempt_login(cred)
    sent = mock_client.return_value.post.call_args.kwargs["data"]
    assert sent == {"email": "alice", "password": "pw"}
    assert result.success
    assert {c["name"] for c in result.cookies} == {"session"}


def test_form_post_login_failure_when_marker_missing() -> None:
    cred = LoginCredential(
        apex_domain_id=1, login_url="https://example.com/login", username="a", secret="b", success_markers=["Logout"]
    )
    client = _client_returning(200, "<p>Invalid credentials</p>", {"session": "x"})
    with patch("webarchiver.capture.escalation.login.httpx.Client", return_value=client):
        result = attempt_login(cred)
    assert not result.success


def test_form_post_login_failure_on_http_error() -> None:
    cred = LoginCredential(apex_domain_id=1, login_url="https://example.com/login", username="a", secret="b")
    client = _client_returning(403, "forbidden", {})
    with patch("webarchiver.capture.escalation.login.httpx.Client", return_value=client):
        result = attempt_login(cred)
    assert not result.success


def test_form_post_login_default_verification_needs_cookies() -> None:
    cred = LoginCredential(apex_domain_id=1, login_url="https://example.com/login", username="a", secret="b")
    with patch("webarchiver.capture.escalation.login.httpx.Client", return_value=_client_returning(200, "ok", {"sid": "1"})):
        assert attempt_login(cred).success
    with patch("webarchiver.capture.escalation.login.httpx.Client", return_value=_client_returning(200, "ok", {})):
        assert not attempt_login(cred).success


def test_extra_fields_are_submitted() -> None:
    cred = LoginCredential(
        apex_domain_id=1,
        login_url="https://example.com/login",
        username="a",
        secret="b",
        extra_fields={"csrf_token": "tok"},
    )
    client = _client_returning(200, "x", {"sid": "1"})
    with patch("webarchiver.capture.escalation.login.httpx.Client", return_value=client) as mock_client:
        attempt_login(cred)
    assert mock_client.return_value.post.call_args.kwargs["data"]["csrf_token"] == "tok"


def test_form_post_login_scrapes_and_submits_csrf_token() -> None:
    get_response = MagicMock()
    get_response.text = (
        '<form action="/login" method="post">'
        '<input type="hidden" name="csrf_token" value="ABC123">'
        '<input name="username"><input type="password" name="password">'
        "</form>"
    )
    cred = LoginCredential(apex_domain_id=1, login_url="https://example.com/login", username="alice", secret="pw", success_markers=["Logout"])
    client = _client_returning(200, "<a>Logout</a>", {"session": "x"})
    client.get.return_value = get_response
    with patch("webarchiver.capture.escalation.login.httpx.Client", return_value=client):
        result = attempt_login(cred)
    data = client.post.call_args.kwargs["data"]
    assert data["csrf_token"] == "ABC123"
    assert data["password"] == "pw"
    assert result.success


def test_browser_login_uses_one_page_navigation_and_one_bounded_form_submission(
    monkeypatch,
) -> None:
    class TimeoutError(Exception):
        pass

    calls: list[tuple] = []

    class FakePage:
        def goto(self, url, wait_until, timeout):
            calls.append(("goto", url, wait_until, timeout))
            raise TimeoutError("initial DOM timeout")

        def wait_for_load_state(self, state, timeout):
            calls.append(("wait_for_load_state", state, timeout))
            raise TimeoutError("bounded settle timeout")

        def wait_for_timeout(self, timeout):
            calls.append(("wait_for_timeout", timeout))

        def fill(self, selector, value, timeout):
            calls.append(("fill", selector, value, timeout))

        def click(self, selector, *, timeout, no_wait_after):
            calls.append(("submit", selector, timeout, no_wait_after))

        def content(self):
            return "<html><body>Logout</body></html>"

    class FakeContext:
        def __init__(self):
            self.page = FakePage()

        def new_page(self):
            return self.page

        def storage_state(self):
            return {"cookies": [{"name": "sid", "value": "1"}], "origins": []}

    class FakeBrowser:
        def new_context(self, **kwargs):
            calls.append(("new_context", kwargs))
            return FakeContext()

        def close(self):
            calls.append(("close",))

    class FakePlaywright:
        chromium = type(
            "FakeChromium",
            (),
            {"launch": staticmethod(lambda **kwargs: FakeBrowser())},
        )()

    class FakeSyncPlaywright:
        def __enter__(self):
            return FakePlaywright()

        def __exit__(self, exc_type, exc, tb):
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
    monkeypatch.setattr(
        "webarchiver.capture.escalation.login.get_settings",
        lambda: type("Settings", (), {"default_playwright_timeout_seconds": 0.25})(),
    )
    credential = LoginCredential(
        apex_domain_id=1,
        login_url="https://example.com/login",
        username="alice",
        secret="pw",
        login_kind="browser",
        success_markers=["Logout"],
    )

    result = attempt_login(credential)

    assert result.success is True
    assert [call for call in calls if call[0] == "goto"] == [
        ("goto", credential.login_url, "domcontentloaded", 250)
    ]
    [submission] = [call for call in calls if call[0] == "submit"]
    assert submission[2:] == (250, True)
    assert [call[1] for call in calls if call[0] == "wait_for_load_state"] == [
        "load",
        "load",
    ]
    assert all("networkidle" not in call for call in calls)
