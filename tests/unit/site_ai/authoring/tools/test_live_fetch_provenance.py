from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from aichiver.db.enums import ProxyHealth
from aichiver.site_ai.authoring.tools import live_fetch as tool_live_fetch
from aichiver.site_ai.authoring.tools import live_routes
from aichiver.site_ai.authoring.tools.live_fetch_provenance import LiveFetchProvenance
from aichiver.site_ai.authoring.tools.catalog import site_ai_tool_definitions


class _Throttle:
    def reserve(self, *_args, **_kwargs):
        return SimpleNamespace(allowed=True, retry_after_seconds=0.0, cost=1)


def _context(**values: object) -> SimpleNamespace:
    values.setdefault("execution_scope", None)
    values.setdefault(
        "live_fetch_provenance",
        LiveFetchProvenance.create(apex_hostname="example.test"),
    )
    return SimpleNamespace(**values)
def test_live_fetch_passes_validated_request_headers_to_http_transport(
    monkeypatch,
) -> None:
    capture = SimpleNamespace(
        html=None,
        text_content=None,
        raw_bytes=b"image",
        content_type="image/jpeg",
        status_code=200,
        final_url="https://cdn.example.test/image.jpg",
    )
    calls: list[tuple[str, dict[str, object]]] = []

    def fetch(url: str, **kwargs: object) -> object:
        calls.append((url, kwargs))
        return capture

    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr("aichiver.capture.requests_capture.fetch_url", fetch)

    result = tool_live_fetch.fetch_live_url(
        _context(
            live_fetch_provenance=LiveFetchProvenance.create(
                apex_hostname="example.test",
                entry_urls=("https://cdn.example.test/image.jpg",),
            )
        ),
        {
            "url": "https://cdn.example.test/image.jpg",
            "route_id": "direct",
            "request_headers": {
                "Referer": "https://example.test/gallery",
                "Accept": "image/avif,image/webp,*/*",
            },
        },
    )

    assert result["status"] == "ok"
    assert calls == [
        (
            "https://cdn.example.test/image.jpg",
            {
                "proxy": None,
                "url_validator": tool_live_fetch.require_http_url_syntax,
                "headers": {
                    "Referer": "https://example.test/gallery",
                    "Accept": "image/avif,image/webp,*/*",
                },
                    "initial_headers_only": True,
                    "trust_env": False,
                    "ignore_capture_proxy": True,
                    "pin_direct_connections": True,
                },
        )
    ]
    assert "request_headers" not in result
    assert "Referer" not in repr(result)


def test_live_fetch_browser_transport_fails_closed_before_chromium(
    monkeypatch,
) -> None:
    capture = SimpleNamespace(
        html="<html></html>",
        text_content=None,
        raw_bytes=b"<html></html>",
        content_type="text/html",
        status_code=200,
        final_url="https://example.test/gallery",
    )
    calls: list[tuple[str, dict[str, object]]] = []

    def capture_browser(url: str, **kwargs: object) -> object:
        calls.append((url, kwargs))
        return capture

    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "aichiver.capture.playwright_capture.capture_with_playwright",
        capture_browser,
    )

    result = tool_live_fetch.fetch_live_url(
        _context(),
        {
            "url": "https://example.test/gallery",
            "route_id": "direct",
            "transport": "browser",
            "request_headers": {"Referer": "https://example.test/"},
        },
    )

    assert result == {
        "status": "error",
        "error": "network_target_blocked",
        "reason": "connection_pin_unavailable",
    }
    assert calls == []


def test_cross_apex_requires_exact_provenance_before_route_or_network(
    monkeypatch,
) -> None:
    canary_url = "https://outside.invalid/private-path?canary=1"
    canary_header = "https://outside.invalid/private-path?canary=1"
    monkeypatch.setattr(
        tool_live_fetch,
        "require_http_url_syntax",
        lambda _url: pytest.fail("provenance rejection reached target policy"),
    )
    monkeypatch.setattr(
        live_routes,
        "resolve_fetch_route",
        lambda *_args: pytest.fail("provenance rejection reached route lookup"),
    )
    monkeypatch.setattr(
        tool_live_fetch,
        "apex_throttle",
        lambda: pytest.fail("provenance rejection reached rate limiting"),
    )

    result = tool_live_fetch.fetch_live_url(
        _context(),
        {
            "url": canary_url,
            "route_id": "direct",
            "request_headers": {"Referer": canary_header},
        },
    )

    assert result == {
        "status": "error",
        "error": "cross_apex_provenance_required",
    }
    assert canary_url not in repr(result)
    assert canary_header not in repr(result)


def test_exact_entry_url_uses_canonical_identity_but_not_sibling_path(
    monkeypatch,
) -> None:
    provenance = LiveFetchProvenance.create(
        apex_hostname="example.test",
        entry_urls=("HTTPS://CDN.INVALID:443/a/../exact?x=1#fragment",),
    )
    observed: list[str] = []
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(
        live_routes,
        "resolve_fetch_route",
        lambda _context, _route_id: (
            observed.append("route"),
            {"status": "error", "error": "stopped"},
        ),
    )

    admitted = tool_live_fetch.fetch_live_url(
        _context(live_fetch_provenance=provenance),
        {"url": "https://cdn.invalid/exact?x=1", "route_id": "direct"},
    )
    rejected = tool_live_fetch.fetch_live_url(
        _context(live_fetch_provenance=provenance),
        {"url": "https://cdn.invalid/exact?x=2", "route_id": "direct"},
    )

    assert admitted == {"status": "error", "error": "stopped"}
    assert rejected == {
        "status": "error",
        "error": "cross_apex_provenance_required",
    }
    assert observed == ["route"]


def test_successful_html_publishes_explicit_links_not_bare_json_urls(
    monkeypatch,
) -> None:
    html = (
        '<html><a href="https://api.invalid/exact?x=1">api</a>'
        '<img src="https://media.invalid/image.jpg">'
        '<script type="application/json">'
        '{"url":"https://json.invalid/not-evidence"}'
        "</script></html>"
    )
    capture = SimpleNamespace(
        html=html,
        text_content=html,
        raw_bytes=html.encode(),
        content_type="text/html",
        status_code=200,
        final_url="https://example.test/start",
        metadata={},
    )
    provenance = LiveFetchProvenance.create(apex_hostname="example.test")
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "aichiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: capture,
    )

    result = tool_live_fetch.fetch_live_url(
        _context(live_fetch_provenance=provenance),
        {"url": "https://example.test/start", "route_id": "direct"},
    )

    assert result["status"] == "ok"
    assert provenance.admits("https://api.invalid/exact?x=1")
    assert provenance.admits("https://media.invalid/image.jpg")
    assert not provenance.admits("https://json.invalid/not-evidence")


def test_request_header_response_reflection_never_publishes_body_or_resources(
    monkeypatch,
) -> None:
    canary = "https://reflected.invalid/secret"
    html = f'<html><img src="{canary}"></html>'
    capture = SimpleNamespace(
        html=html,
        text_content=html,
        raw_bytes=html.encode(),
        content_type="text/html",
        status_code=200,
        final_url="https://example.test/start",
        metadata={"resource_urls": [canary]},
    )
    provenance = LiveFetchProvenance.create(apex_hostname="example.test")
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "aichiver.capture.playwright_capture.capture_with_playwright",
        lambda *_args, **_kwargs: capture,
    )

    result = tool_live_fetch.fetch_live_url(
        _context(live_fetch_provenance=provenance),
        {
            "url": "https://example.test/start",
            "route_id": "direct",
            "transport": "browser",
            "request_headers": {"Referer": canary},
        },
    )

    assert result["status"] == "error"
    assert result["reason"] == "connection_pin_unavailable"
    assert not provenance.admits(canary)


def test_request_headers_never_publish_cross_apex_final_or_redirect_urls(
    monkeypatch,
) -> None:
    reflected = "https://reflected.invalid/from-header"
    redirected = "https://redirected.invalid/from-header"
    html = f'<html><a href="{reflected}">reflected</a></html>'
    capture = SimpleNamespace(
        html=html,
        text_content=html,
        raw_bytes=html.encode(),
        content_type="text/html",
        status_code=200,
        final_url=redirected,
        metadata={"redirect_urls": [redirected]},
    )
    provenance = LiveFetchProvenance.create(apex_hostname="example.test")
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "aichiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: capture,
    )

    result = tool_live_fetch.fetch_live_url(
        _context(live_fetch_provenance=provenance),
        {
            "url": "https://example.test/start",
            "route_id": "direct",
            "request_headers": {"Referer": "https://example.test/gallery"},
        },
    )

    assert result["status"] == "ok"
    assert result["final_url"] == redirected
    assert not provenance.admits(redirected)
    assert not provenance.admits(reflected)


def test_non_2xx_never_publishes_provenance(monkeypatch) -> None:
    canary = "https://failed.invalid/not-evidence"
    html = f'<html><a href="{canary}">failed</a></html>'
    capture = SimpleNamespace(
        html=html,
        text_content=html,
        raw_bytes=html.encode(),
        content_type="text/html",
        status_code=403,
        final_url="https://example.test/start",
        metadata={"redirect_urls": [canary]},
    )
    provenance = LiveFetchProvenance.create(apex_hostname="example.test")
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "aichiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: capture,
    )

    result = tool_live_fetch.fetch_live_url(
        _context(live_fetch_provenance=provenance),
        {"url": "https://example.test/start", "route_id": "direct"},
    )

    assert result["status"] == "fetch_failed"
    assert not provenance.admits(canary)


def test_browser_cannot_publish_resources_without_connection_pinning(
    monkeypatch,
) -> None:
    success = "https://cdn.invalid/success.js"
    capture = SimpleNamespace(
        html="<html></html>",
        text_content="<html></html>",
        raw_bytes=b"<html></html>",
        content_type="text/html",
        status_code=200,
        final_url="https://example.test/start",
        # capture_with_playwright owns the 2xx-only filtering contract.
        metadata={"resource_urls": [success]},
    )
    provenance = LiveFetchProvenance.create(apex_hostname="example.test")
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "aichiver.capture.playwright_capture.capture_with_playwright",
        lambda *_args, **_kwargs: capture,
    )

    result = tool_live_fetch.fetch_live_url(
        _context(live_fetch_provenance=provenance),
        {
            "url": "https://example.test/start",
            "route_id": "direct",
            "transport": "browser",
        },
    )

    assert result["status"] == "error"
    assert result["reason"] == "connection_pin_unavailable"
    assert not provenance.admits(success)
