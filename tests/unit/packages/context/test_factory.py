from __future__ import annotations

import builtins

import httpx
import pytest
from sqlalchemy.orm import Session

from aichiver.packages.context.base import DatabaseSession
from aichiver.infra.browser import DirectBrowserClient
from aichiver.infra.http import DirectHttpClient


class _Unused:
    pass


class _BytesSubclass(bytes):
    pass


def test_database_facade_uses_root_session_without_transaction_controls() -> None:
    class ScalarSession(Session):
        def scalar(self, statement, params=None, **kwargs):
            del statement, params, kwargs
            return 7

    with ScalarSession() as session:
        database = DatabaseSession(session)
        assert database.scalar("SELECT 7") == 7
        assert not hasattr(database, "commit")
        assert not hasattr(database, "rollback")
        assert not hasattr(database, "close")


def test_direct_http_returns_typed_response_and_keeps_localhost_reachable() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        return httpx.Response(
            200,
            headers={"Content-Type": "text/plain"},
            stream=httpx.ByteStream(b"local"),
            request=request,
        )

    raw = httpx.Client(transport=httpx.MockTransport(respond))
    try:
        with DirectHttpClient(raw).operation(None) as direct:
            response = direct.get("http://127.0.0.1:9123/test")
    finally:
        raw.close()
    assert response.body == b"local"
    assert response.requested_url == "http://127.0.0.1:9123/test"
    assert response.final_url == "http://127.0.0.1:9123/test"


def test_direct_http_none_timeout_preserves_client_default() -> None:
    observed: list[dict[str, float | None]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        observed.append(request.extensions["timeout"])
        return httpx.Response(200, stream=httpx.ByteStream(b""), request=request)

    raw = httpx.Client(
        transport=httpx.MockTransport(respond),
        timeout=httpx.Timeout(17.0),
    )
    try:
        with DirectHttpClient(raw).operation(None) as direct:
            direct.get("https://example.com/get", timeout_seconds=None)
            direct.post(
                "https://example.com/post",
                body=b"payload",
                timeout_seconds=None,
            )
            direct.get("https://example.com/override", timeout_seconds=2.5)
    finally:
        raw.close()

    assert observed[:2] == [
        {"connect": 17.0, "read": 17.0, "write": 17.0, "pool": 17.0},
        {"connect": 17.0, "read": 17.0, "write": 17.0, "pool": 17.0},
    ]
    assert observed[2] == {
        "connect": 2.5,
        "read": 2.5,
        "write": 2.5,
        "pool": 2.5,
    }


def test_direct_http_request_cookies_keep_scope_and_duplicate_names() -> None:
    observed: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        observed.append(request.headers.get("cookie", ""))
        return httpx.Response(200, stream=httpx.ByteStream(b""), request=request)

    cookies = (
        {
            "name": "sid",
            "value": "root",
            "domain": "example.com",
            "path": "/",
        },
        {
            "name": "sid",
            "value": "private",
            "domain": "example.com",
            "path": "/private",
        },
        {
            "name": "sid",
            "value": "foreign",
            "domain": "other.test",
            "path": "/",
        },
        {
            "name": "secure-only",
            "value": "yes",
            "domain": "example.com",
            "path": "/",
            "secure": True,
        },
    )
    raw = httpx.Client(transport=httpx.MockTransport(respond))
    try:
        with DirectHttpClient(raw).operation(None) as direct:
            direct.get("https://example.com/private/page", cookies=cookies)
            direct.get("http://example.com/private/page", cookies=cookies)
            direct.get("https://other.test/private/page", cookies=cookies)
            direct.get(
                "https://sub.example.com/private/page",
                cookies=(
                    {
                        "name": "scope",
                        "value": "host-only",
                        "domain": "example.com",
                        "path": "/",
                    },
                    {
                        "name": "scope",
                        "value": "domain-wide",
                        "domain": ".example.com",
                        "path": "/",
                    },
                ),
            )
    finally:
        raw.close()

    assert observed == [
        "sid=private; sid=root; secure-only=yes",
        "sid=private; sid=root",
        "sid=foreign",
        "scope=domain-wide",
    ]


def test_direct_http_response_cookies_keep_duplicate_name_scopes() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=httpx.ByteStream(b""),
            headers=[
                (
                    "Set-Cookie",
                    "sid=root; Path=/; HttpOnly; SameSite=Lax",
                ),
                ("Set-Cookie", "sid=private; Path=/private; Secure"),
            ],
            request=request,
        )

    raw = httpx.Client(transport=httpx.MockTransport(respond))
    try:
        with DirectHttpClient(raw).operation(None) as direct:
            response = direct.get("https://example.com/private/page")
    finally:
        raw.close()

    cookies = {cookie["path"]: cookie for cookie in response.cookies}
    assert set(cookies) == {"/", "/private"}
    assert cookies["/"] == {
        "name": "sid",
        "value": "root",
        "domain": "example.com",
        "path": "/",
        "secure": False,
        "httpOnly": True,
        "sameSite": "Lax",
    }
    assert cookies["/private"] == {
        "name": "sid",
        "value": "private",
        "domain": "example.com",
        "path": "/private",
        "secure": True,
        "httpOnly": False,
    }


def test_direct_browser_has_no_http_fallback_api() -> None:
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        DirectBrowserClient(fallback_http=_Unused())  # type: ignore[call-arg]


def test_direct_browser_import_failure_is_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_import = builtins.__import__

    def import_without_playwright(
        name: str,
        globals: object = None,
        locals: object = None,
        fromlist: object = (),
        level: int = 0,
    ) -> object:
        if name == "playwright.async_api":
            raise ModuleNotFoundError("playwright is not installed")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", import_without_playwright)

    with DirectBrowserClient() as browser:
        with pytest.raises(RuntimeError, match="browser support is unavailable"):
            browser.fetch("https://example.com/")
