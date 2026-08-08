from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest


def test_request_url_posts_body_content_type_and_preserves_shared_http_context(monkeypatch) -> None:
    from webarchiver.capture import requests_capture

    captured: dict[str, object] = {}
    ambient_cookies = httpx.Cookies()
    ambient_cookies.set("seed", "1", domain="example.com", path="/")

    class FakeResponse:
        url = "https://example.com/final"
        status_code = 201
        headers = {"content-type": "application/json"}
        content = b'{"ok": true}'
        text = '{"ok": true}'

    class FakeClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs
            self.cookies = httpx.Cookies()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            captured["closed"] = True

        def request(self, method, url, **kwargs):
            captured["request"] = (method, url, kwargs)
            self.cookies.set("sid", "abc", domain="example.com", path="/")
            return FakeResponse()

    monkeypatch.setattr(requests_capture, "get_settings", lambda: SimpleNamespace(default_request_timeout_seconds=17))
    monkeypatch.setattr(requests_capture, "current_capture_proxy", lambda: "http://proxy.test:8080")
    monkeypatch.setattr(requests_capture, "current_capture_cookies", lambda: ambient_cookies)
    monkeypatch.setattr(requests_capture, "current_capture_user_agent", lambda: "Ambient Agent")
    monkeypatch.setattr(requests_capture.httpx, "Client", FakeClient)

    result = requests_capture.request_url(
        "https://example.com/api",
        method="post",
        request_body=b"a=1",
        request_content_type="application/x-www-form-urlencoded",
        params={"page": "2"},
    )

    assert captured["client_kwargs"] == {
        "timeout": 17,
        "trust_env": True,
        "follow_redirects": False,
        "proxy": "http://proxy.test:8080",
        "cookies": ambient_cookies,
    }
    method, url, request_kwargs = captured["request"]
    assert method == "POST"
    assert url == "https://example.com/api"
    assert request_kwargs["content"] == b"a=1"
    assert request_kwargs["params"] == {"page": "2"}
    assert request_kwargs["headers"] == {
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "Ambient Agent",
    }
    assert captured["closed"] is True
    assert result.status_code == 201
    assert result.text_content == '{"ok": true}'
    assert result.metadata["cookies"][0]["name"] == "sid"


def test_request_url_rejects_get_content_type_before_transport(monkeypatch) -> None:
    import pytest

    from webarchiver.capture import requests_capture

    class UnexpectedClient:
        def __init__(self, **kwargs):
            raise AssertionError("invalid GET identity must fail before transport")

    monkeypatch.setattr(requests_capture.httpx, "Client", UnexpectedClient)

    with pytest.raises(ValueError, match="GET capture cannot include a request content type"):
        requests_capture.request_url(
            "https://example.com/a",
            method="get",
            request_content_type="application/json",
        )


@pytest.mark.parametrize(
    ("request_content_type", "headers"),
    [
        ("textplain", None),
        ("text/plain\r\nx-injected: yes", None),
        ("application/" + ("x" * 244), None),
        (None, {"Content-Type": "textplain"}),
        (None, {"content-type": "text/plain\x7f"}),
    ],
)
def test_request_url_rejects_invalid_post_content_type_before_transport(
    monkeypatch,
    request_content_type,
    headers,
) -> None:
    from webarchiver.capture import requests_capture

    class UnexpectedClient:
        def __init__(self, **kwargs):
            raise AssertionError("invalid Content-Type must fail before transport")

    monkeypatch.setattr(requests_capture.httpx, "Client", UnexpectedClient)

    with pytest.raises(ValueError, match="Content-Type"):
        requests_capture.request_url(
            "https://example.com/api",
            method="post",
            request_body=b"payload",
            request_content_type=request_content_type,
            headers=headers,
        )


def test_request_url_normalizes_post_content_type_before_transport(monkeypatch) -> None:
    from webarchiver.capture import requests_capture

    captured: dict[str, object] = {}

    class FakeResponse:
        url = "https://example.com/api"
        status_code = 200
        headers = {"content-type": "application/json"}
        content = b"{}"
        text = "{}"

    class FakeClient:
        def __init__(self, **kwargs):
            self.cookies = httpx.Cookies()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return None

        def request(self, method, url, **kwargs):
            captured["headers"] = kwargs["headers"]
            return FakeResponse()

    monkeypatch.setattr(requests_capture.httpx, "Client", FakeClient)

    requests_capture.request_url(
        "https://example.com/api",
        method="post",
        request_body=b"--AbC--",
        request_content_type='Multipart/Form-Data; Boundary="AbC"',
    )

    assert captured["headers"] == {
        "Content-Type": 'multipart/form-data; boundary="AbC"',
    }


@pytest.mark.parametrize("status_code", [301, 302, 303, 307, 308])
def test_post_redirects_are_never_followed_implicitly(monkeypatch, status_code) -> None:
    from webarchiver.capture import requests_capture

    real_client = httpx.Client
    seen: list[tuple[str, str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), request.content))
        return httpx.Response(
            status_code,
            headers={"Location": "https://other.example/commit"},
            request=request,
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        requests_capture,
        "get_settings",
        lambda: SimpleNamespace(default_request_timeout_seconds=17),
    )
    monkeypatch.setattr(
        requests_capture.httpx,
        "Client",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    result = requests_capture.request_url(
        "https://example.com/commit",
        method="post",
        request_body=b"charge=1",
        request_content_type="application/x-www-form-urlencoded",
        headers={"Idempotency-Key": "operation-1"},
    )

    assert result.status_code == status_code
    assert result.final_url == "https://example.com/commit"
    assert seen == [("POST", "https://example.com/commit", b"charge=1")]


def test_get_url_validator_blocks_redirect_before_second_transport(monkeypatch) -> None:
    from webarchiver.capture import requests_capture
    from webarchiver.capture.network_policy import (
        NetworkTargetBlocked,
        require_public_http_url,
    )

    real_client = httpx.Client
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if len(seen) > 1:
            raise AssertionError("private redirect reached transport")
        return httpx.Response(
            302,
            headers={"Location": "http://127.0.0.1/admin"},
            request=request,
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        requests_capture,
        "get_settings",
        lambda: SimpleNamespace(default_request_timeout_seconds=17),
    )
    monkeypatch.setattr(
        requests_capture.httpx,
        "Client",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    with pytest.raises(NetworkTargetBlocked, match="non_public_target") as caught:
        requests_capture.fetch_url(
            "https://8.8.8.8/start",
            trust_env=False,
            url_validator=require_public_http_url,
        )

    assert seen == ["https://8.8.8.8/start"]
    assert "127.0.0.1" not in str(caught.value)


def test_fetch_url_is_a_thin_get_wrapper(monkeypatch) -> None:
    from webarchiver.capture import requests_capture

    expected = object()
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_request_url(url: str, **kwargs):
        calls.append((url, kwargs))
        return expected

    class UnexpectedClient:
        def __init__(self, **kwargs):
            raise AssertionError("fetch_url must delegate to request_url")

    monkeypatch.setattr(requests_capture, "request_url", fake_request_url, raising=False)
    monkeypatch.setattr(requests_capture.httpx, "Client", UnexpectedClient)

    cookies = httpx.Cookies()
    result = requests_capture.fetch_url(
        "https://example.com/a",
        cookies=cookies,
        proxy="http://proxy",
        user_agent="Agent",
    )

    assert result is expected
    assert calls == [
        (
            "https://example.com/a",
            {
                "method": "get",
                "cookies": cookies,
                    "proxy": "http://proxy",
                    "user_agent": "Agent",
                    "trust_env": True,
                    "ignore_capture_proxy": False,
                    "url_validator": None,
                },
        )
    ]
