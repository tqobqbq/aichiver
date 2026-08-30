from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from aichiver.capture.requests_capture import facade
from aichiver.capture.requests_capture import transport_pool as pool_module
from aichiver.capture.requests_capture.transport_pool import CaptureTransportPool


class _RecordingTransport(httpx.BaseTransport):
    def __init__(self, tag: object) -> None:
        self.tag = tag
        self.close_count = 0
        self.cookie_headers: list[str | None] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.cookie_headers.append(request.headers.get("cookie"))
        headers = (
            {"set-cookie": "session=first; Path=/"}
            if len(self.cookie_headers) == 1
            else {}
        )
        return httpx.Response(
            200,
            headers=headers,
            content=b"ok",
            request=request,
        )

    def close(self) -> None:
        self.close_count += 1


def test_pinned_direct_requests_reuse_transport_without_sharing_cookies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[_RecordingTransport] = []

    def build_direct(*, trust_env: bool) -> _RecordingTransport:
        transport = _RecordingTransport(("direct", trust_env))
        created.append(transport)
        return transport

    monkeypatch.setattr(pool_module, "_PinnedDirectTransport", build_direct)
    monkeypatch.setattr(
        facade,
        "get_settings",
        lambda: SimpleNamespace(default_request_timeout_seconds=17),
    )
    pool = CaptureTransportPool()

    first = facade.request_url(
        "https://example.com/first",
        trust_env=False,
        ignore_capture_proxy=True,
        pin_direct_connections=True,
        transport_pool=pool,
    )
    second = facade.request_url(
        "https://example.com/second",
        trust_env=False,
        ignore_capture_proxy=True,
        pin_direct_connections=True,
        transport_pool=pool,
    )
    pool.close()
    pool.close()

    assert len(created) == 1
    assert created[0].cookie_headers == [None, None]
    assert created[0].close_count == 1
    assert first.metadata["cookies"][0]["name"] == "session"
    assert "cookies" not in second.metadata


def test_transport_pool_isolates_route_pinning_proxy_and_trust_env_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[_RecordingTransport] = []

    def build_direct(*, trust_env: bool) -> _RecordingTransport:
        transport = _RecordingTransport(("direct", None, trust_env))
        created.append(transport)
        return transport

    def build_proxy(
        proxy_url: str,
        *,
        trust_env: bool,
    ) -> _RecordingTransport:
        transport = _RecordingTransport(("proxy", proxy_url, trust_env))
        created.append(transport)
        return transport

    monkeypatch.setattr(pool_module, "_PinnedDirectTransport", build_direct)
    monkeypatch.setattr(pool_module, "_PinnedProxyTransport", build_proxy)
    pool = CaptureTransportPool()

    assert (
        pool.borrow(
            proxy_url=None,
            pin_direct_connections=False,
            pin_proxy_target_connections=False,
            trust_env=False,
        )
        is None
    )
    for _ in range(2):
        pool.borrow(
            proxy_url=None,
            pin_direct_connections=True,
            pin_proxy_target_connections=False,
            trust_env=False,
        )
    pool.borrow(
        proxy_url=None,
        pin_direct_connections=True,
        pin_proxy_target_connections=False,
        trust_env=True,
    )
    for _ in range(2):
        pool.borrow(
            proxy_url="http://127.0.0.1:8001",
            pin_direct_connections=False,
            pin_proxy_target_connections=True,
            trust_env=False,
        )
    pool.borrow(
        proxy_url="http://127.0.0.1:8001",
        pin_direct_connections=False,
        pin_proxy_target_connections=True,
        trust_env=True,
    )
    pool.borrow(
        proxy_url="http://127.0.0.1:8002",
        pin_direct_connections=False,
        pin_proxy_target_connections=True,
        trust_env=False,
    )

    assert [transport.tag for transport in created] == [
        ("direct", None, False),
        ("direct", None, True),
        ("proxy", "http://127.0.0.1:8001", False),
        ("proxy", "http://127.0.0.1:8001", True),
        ("proxy", "http://127.0.0.1:8002", False),
    ]
    pool.close()
    pool.close()
    assert [transport.close_count for transport in created] == [1, 1, 1, 1, 1]
    with pytest.raises(RuntimeError, match="closed"):
        pool.borrow(
            proxy_url=None,
            pin_direct_connections=True,
            pin_proxy_target_connections=False,
            trust_env=False,
        )


def test_invalid_request_fails_before_borrowing_a_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        pool_module,
        "_PinnedDirectTransport",
        lambda **_kwargs: pytest.fail("invalid request created a transport"),
    )
    pool = CaptureTransportPool()

    with pytest.raises(ValueError, match="Content-Type"):
        facade.request_url(
            "https://example.com/",
            method="post",
            request_body=b"payload",
            request_content_type="invalid",
            trust_env=False,
            ignore_capture_proxy=True,
            pin_direct_connections=True,
            transport_pool=pool,
        )

    pool.close()
