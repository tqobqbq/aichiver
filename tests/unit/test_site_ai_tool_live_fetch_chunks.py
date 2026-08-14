from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from webarchiver.db.enums import ProxyHealth
from webarchiver.site_ai import tool_live_fetch
from webarchiver.site_ai.live_fetch_provenance import LiveFetchProvenance
from webarchiver.site_ai.tool_catalog import site_ai_tool_definitions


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


@pytest.mark.parametrize("health", [ProxyHealth.DEAD, "dead"])
def test_endpoint_availability_accepts_enum_and_string_dead_health(
    health: ProxyHealth | str,
) -> None:
    row = SimpleNamespace(
        is_deleted=False,
        enabled=True,
        health=health,
        cooldown_until=None,
    )

    assert tool_live_fetch._endpoint_availability(
        row,
        pool_enabled=True,
        now=datetime.now(UTC),
    ) == (False, "dead")


def test_live_fetch_returns_a_bounded_character_chunk_without_persistence(
    monkeypatch,
) -> None:
    body = "01234\u65e5\u672c\u8a9e89" * 1000
    capture = SimpleNamespace(
        html=body,
        text_content=None,
        raw_bytes=body.encode("utf-8"),
        content_type="text/html; charset=utf-8",
        status_code=200,
        final_url="https://example.test/entry",
    )
    calls: list[str] = []

    def fetch(url: str, **_kwargs: object) -> object:
        calls.append(url)
        return capture

    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        fetch,
    )

    context = _context()
    result = tool_live_fetch.fetch_live_url(
        context,
        {
            "url": "https://example.test/entry",
            "route_id": "direct",
            "body_offset": 5,
            "body_chars": 9,
        },
    )

    assert result["status"] == "ok"
    assert result["body_chunk"] == body[5:14]
    assert result["body_chars"] == 9
    assert result["body_total_chars"] == len(body)
    assert result["next_body_offset"] == 14
    assert result["body_sha256"] == hashlib.sha256(body.encode()).hexdigest()
    assert "body_head" not in result
    assert isinstance(result["response_handle"], str)
    assert calls == ["https://example.test/entry"]

    continued = tool_live_fetch.fetch_live_url(
        context,
        {
            "response_handle": result["response_handle"],
            "body_query": "\u65e5\u672c\u8a9e",
            "body_match_limit": 2,
            "body_match_context_chars": 20,
        },
    )

    query_results = continued["body_query_results"]
    assert len(query_results) == 1
    assert query_results[0]["query"] == "\u65e5\u672c\u8a9e"
    assert len(query_results[0]["matches"]) == 2
    assert query_results[0]["matches_truncated"] is True
    assert len(continued["body_match_chunks"]) == 1
    assert continued["body_match_output_chars"] <= 8000
    assert "body_chunk" not in continued
    assert calls == ["https://example.test/entry"]
    assert not hasattr(context, "db")


def test_live_fetch_binds_hash_to_captured_bytes_and_keeps_text_for_chunks(
    monkeypatch,
) -> None:
    decoded = "café"
    captured = b"caf\xe9"
    capture = SimpleNamespace(
        html=decoded,
        text_content=None,
        raw_bytes=captured,
        content_type="text/html; charset=iso-8859-1",
        status_code=200,
        final_url="https://example.test/latin-1",
    )
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: capture,
    )

    context = _context()
    result = tool_live_fetch.fetch_live_url(
        context,
        {"url": "https://example.test/latin-1", "route_id": "direct"},
    )

    assert result["body_bytes"] == len(captured)
    assert result["body_sha256"] == hashlib.sha256(captured).hexdigest()
    assert result["body_sha256_basis"] == "capture_raw_bytes"
    assert result["body_observation"] == "text"
    assert result["body_text_available"] is True
    assert result["body_chunk"] == decoded

    continued = tool_live_fetch.fetch_live_url(
        context,
        {"response_handle": result["response_handle"]},
    )
    assert continued["body_sha256"] == result["body_sha256"]
    assert continued["body_bytes"] == result["body_bytes"]
    assert continued["body_chunk"] == decoded


@pytest.mark.parametrize("status_code", [200, 403])
def test_live_fetch_keeps_binary_as_captured_byte_evidence_without_text(
    monkeypatch,
    status_code: int,
) -> None:
    captured = b"\x89PNG\r\n\x1a\n\xffproxy=http://secret.invalid:9"
    capture = SimpleNamespace(
        html=None,
        text_content=None,
        raw_bytes=captured,
        content_type="image/png",
        status_code=status_code,
        final_url="https://example.test/image.png",
    )
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: capture,
    )

    context = _context()
    result = tool_live_fetch.fetch_live_url(
        context,
        {
            "url": "https://example.test/image.png",
            "route_id": "direct",
            "body_query": "proxy",
        },
    )

    assert result["status"] == ("ok" if status_code == 200 else "fetch_failed")
    assert result["body_bytes"] == len(captured)
    assert result["body_sha256"] == hashlib.sha256(captured).hexdigest()
    assert result["body_sha256_basis"] == "capture_raw_bytes"
    assert result["body_observation"] == "bytes_only"
    assert result["body_text_available"] is False
    assert result["body_query_unavailable"] == "body_text_unavailable"
    assert "response_handle" not in result
    assert "body_head" not in result
    assert "body_chunk" not in result
    assert "body_total_chars" not in result
    assert "body_query_results" not in result
    assert not hasattr(context, "live_response_cache")
    assert "secret.invalid" not in repr(result)


def test_live_fetch_uses_utf8_fallback_only_when_captured_bytes_are_absent(
    monkeypatch,
) -> None:
    decoded = "日本語"
    capture = SimpleNamespace(
        html=decoded,
        text_content=None,
        raw_bytes=None,
        content_type="text/html",
        status_code=200,
        final_url="https://example.test/rendered",
    )
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: capture,
    )

    result = tool_live_fetch.fetch_live_url(
        _context(),
        {"url": "https://example.test/rendered", "route_id": "direct"},
    )
    encoded = decoded.encode()

    assert result["body_bytes"] == len(encoded)
    assert result["body_sha256"] == hashlib.sha256(encoded).hexdigest()
    assert result["body_sha256_basis"] == "text_utf8_fallback"
    assert result["body_observation"] == "text"


def test_live_fetch_decodes_raw_only_body_only_for_explicit_textual_mime(
    monkeypatch,
) -> None:
    captured = b'{"kind":"problem"}'
    capture = SimpleNamespace(
        html=None,
        text_content=None,
        raw_bytes=captured,
        content_type="application/problem+json",
        status_code=200,
        final_url="https://example.test/problem",
    )
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: capture,
    )

    result = tool_live_fetch.fetch_live_url(
        _context(),
        {"url": "https://example.test/problem", "route_id": "direct"},
    )

    assert result["body_observation"] == "text"
    assert result["body_chunk"] == captured.decode()
    assert isinstance(result["response_handle"], str)


def test_raw_only_text_with_invalid_declared_encoding_stays_bytes_only() -> None:
    captured = b"text-prefix\xffsecret-like-tail"
    capture = SimpleNamespace(
        html=None,
        text_content=None,
        raw_bytes=captured,
        content_type="text/plain; charset=utf-8",
    )

    observed = tool_live_fetch._capture_body_observation(capture)

    assert observed == (
        captured,
        None,
        "bytes_only",
        "capture_raw_bytes",
    )


def test_capture_body_observation_distinguishes_empty_bytes_from_no_body() -> None:
    empty_bytes = SimpleNamespace(
        html=None,
        text_content=None,
        raw_bytes=b"",
        content_type="application/octet-stream",
    )
    unavailable = SimpleNamespace(
        html=None,
        text_content=None,
        raw_bytes=None,
        content_type=None,
    )

    assert tool_live_fetch._capture_body_observation(empty_bytes) == (
        b"",
        None,
        "bytes_only",
        "capture_raw_bytes",
    )
    assert tool_live_fetch._capture_body_observation(unavailable) == (
        None,
        None,
        "unavailable",
        None,
    )


def test_live_fetch_schema_exposes_bounded_continuation_arguments() -> None:
    definition = next(
        item for item in site_ai_tool_definitions() if item["name"] == "fetch_live_url"
    )
    properties = definition["parameters"]["properties"]

    assert properties["body_offset"]["minimum"] == 0
    assert properties["body_offset"]["maximum"] == 10_000_000
    assert properties["body_chars"]["minimum"] == 1
    assert properties["body_chars"]["maximum"] == 8000
    assert properties["body_query"]["maxLength"] == 200
    assert properties["body_queries"]["minItems"] == 1
    assert properties["body_queries"]["maxItems"] == 8
    assert properties["body_queries"]["uniqueItems"] is True
    assert properties["body_queries"]["items"]["maxLength"] == 200
    assert properties["body_match_limit"]["maximum"] == 10
    assert properties["body_match_context_chars"]["maximum"] == 1000
    assert properties["response_handle"]["maxLength"] == 64
    assert properties["request_headers"]["minProperties"] == 1
    assert properties["request_headers"]["maxProperties"] == 8
    assert properties["request_headers"]["additionalProperties"]["maxLength"] == 1024
    assert definition["parameters"]["required"] == []
    assert definition["parameters"]["allOf"] == [
        {
            "oneOf": [
                {
                    "required": ["url"],
                    "not": {"required": ["response_handle"]},
                },
                {
                    "required": ["response_handle"],
                    "not": {"required": ["url"]},
                },
            ]
        },
        {"not": {"required": ["body_query", "body_queries"]}},
        {"not": {"required": ["response_handle", "request_headers"]}},
    ]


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

    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", fetch)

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
                "url_validator": tool_live_fetch.require_public_http_url,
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

    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "webarchiver.capture.playwright_capture.capture_with_playwright",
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
        "require_public_http_url",
        lambda _url: pytest.fail("provenance rejection reached target policy"),
    )
    monkeypatch.setattr(
        tool_live_fetch,
        "_resolve_fetch_route",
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
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(
        tool_live_fetch,
        "_resolve_fetch_route",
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
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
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
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "webarchiver.capture.playwright_capture.capture_with_playwright",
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
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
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
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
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
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "webarchiver.capture.playwright_capture.capture_with_playwright",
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


@pytest.mark.parametrize(
    "name",
    (
        "Authorization",
        "Proxy-Authorization",
        "Cookie",
        "Set-Cookie",
        "Host",
        "Connection",
        "TE",
        "Upgrade",
        "Transfer-Encoding",
        "Proxy-Connection",
        "X-Api-Key",
        "X-Auth-Token",
        "X-Forwarded-Host",
    ),
)
def test_live_fetch_rejects_sensitive_and_hop_by_hop_headers_before_network(
    monkeypatch,
    name: str,
) -> None:
    sensitive_value = "sensitive-marker-value"
    monkeypatch.setattr(
        tool_live_fetch,
        "require_public_http_url",
        lambda _url: pytest.fail("invalid headers must fail before target resolution"),
    )

    result = tool_live_fetch.fetch_live_url(
        _context(),
        {
            "url": "https://example.test/",
            "request_headers": {name: sensitive_value},
        },
    )

    assert result["error"] == "invalid_request_headers"
    assert result["reason"] == "forbidden_name"
    assert name not in repr(result)
    assert sensitive_value not in repr(result)


@pytest.mark.parametrize(
    ("headers", "reason"),
    (
        ({}, "empty"),
        ({"Bad Name": "private-invalid-name-marker"}, "invalid_name"),
        ({"X-Test": "private-value\r\ninjected: yes"}, "invalid_value"),
        (
            {f"X-{index}": "private-too-many-marker" for index in range(9)},
            "too_many_headers",
        ),
        ({f"X-{index}": "v" * 600 for index in range(7)}, "total_too_large"),
    ),
)
def test_live_fetch_rejects_invalid_header_bounds_without_echoing_values(
    monkeypatch,
    headers: dict[str, str],
    reason: str,
) -> None:
    monkeypatch.setattr(
        tool_live_fetch,
        "require_public_http_url",
        lambda _url: pytest.fail("invalid headers must fail before target resolution"),
    )

    result = tool_live_fetch.fetch_live_url(
        _context(),
        {"url": "https://example.test/", "request_headers": headers},
    )

    assert result["error"] == "invalid_request_headers"
    assert result["reason"] == reason
    assert set(result) == {"status", "error", "reason", "limits"}
    assert not any(
        value in repr(result)
        for value in headers.values()
        if len(value) >= 16
    )


def test_live_fetch_rejects_request_headers_on_cached_handle_without_echoing_value() -> None:
    value = "private-header-value"
    result = tool_live_fetch.fetch_live_url(
        SimpleNamespace(live_response_cache={}),
        {
            "response_handle": "live:not-in-the-current-cache",
            "request_headers": {"Referer": value},
        },
    )

    assert result == {"status": "error", "error": "request_headers_url_only"}
    assert value not in repr(result)


def test_live_fetch_omitted_route_uses_current_catalog_default(monkeypatch) -> None:
    observed: list[str] = []
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(
        tool_live_fetch,
        "list_fetch_routes",
        lambda _context: {"status": "ok", "default_route_id": "direct"},
    )

    def resolve(_context, route_id):
        observed.append(route_id)
        return None, {"status": "error", "error": "stopped_after_route_selection"}

    monkeypatch.setattr(tool_live_fetch, "_resolve_fetch_route", resolve)

    result = tool_live_fetch.fetch_live_url(
        _context(),
        {"url": "https://example.test/entry"},
    )

    assert result == {"status": "error", "error": "stopped_after_route_selection"}
    assert observed == ["direct"]


@pytest.mark.parametrize("error", ["unknown_fetch_route", "fetch_route_unavailable"])
def test_live_fetch_route_error_returns_one_current_safe_retry_without_network(
    monkeypatch,
    error: str,
) -> None:
    route_calls: list[str] = []
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(
        tool_live_fetch,
        "_resolve_fetch_route",
        lambda _context, route_id: (
            route_calls.append(route_id),
            {
                "status": "error",
                "error": error,
                "route_id": route_id,
                "reason": "cooldown",
            },
        ),
    )
    monkeypatch.setattr(
        tool_live_fetch,
        "list_fetch_routes",
        lambda _context: {
            "status": "ok",
            "default_route_id": "pool:auto",
            "recommended_route_id": "pool:not-a-safe-token",
            "routes": [
                {
                    "route_id": "pool:not-a-safe-token",
                    "available": True,
                },
                {"route_id": "pool:auto", "available": False},
                {"route_id": "direct", "available": True},
            ],
        },
    )
    monkeypatch.setattr(
        tool_live_fetch,
        "apex_throttle",
        lambda: pytest.fail("route feedback must not reserve or retry a request"),
    )

    result = tool_live_fetch.fetch_live_url(
        _context(),
        {
            "url": "https://example.test/entry",
            "route_id": "pool:" + "a" * 20,
        },
    )

    assert result["status"] == "error"
    assert result["error"] == error
    assert result["retry_route_id"] == "direct"
    assert "Do not retry the failed route_id" in result["recovery"]
    assert "host has not retried the network request" in result["recovery"]
    assert "not-a-safe-token" not in repr(result)
    assert route_calls == ["pool:" + "a" * 20]


def test_live_fetch_pool_auto_cannot_bypass_target_policy(monkeypatch) -> None:
    def block_target(_url: str) -> None:
        raise tool_live_fetch.NetworkTargetBlocked("non_public_target")

    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", block_target)
    monkeypatch.setattr(
        tool_live_fetch,
        "_resolve_fetch_route",
        lambda *_args: pytest.fail("route resolved before target policy"),
    )

    result = tool_live_fetch.fetch_live_url(
        _context(
            live_fetch_provenance=LiveFetchProvenance.create(
                apex_hostname="blocked.example"
            )
        ),
        {
            "url": "https://blocked.example/entry",
            "route_id": "pool:auto",
        },
    )

    assert result == {
        "status": "error",
        "error": "network_target_blocked",
        "reason": "non_public_target",
    }


def test_unknown_live_response_handle_explains_bounded_safe_recovery() -> None:
    result = tool_live_fetch.fetch_live_url(
        SimpleNamespace(live_response_cache={}),
        {"response_handle": "live:not-in-the-current-cache"},
    )

    assert result["status"] == "error"
    assert result["error"] == "unknown_response_handle"
    assert "8 most recently created textual response handles" in result["recovery"]
    assert "Do not guess or retry this handle" in result["recovery"]
    assert "original URL once" in result["recovery"]
    assert "not-in-the-current-cache" not in repr(result)


def test_live_fetch_rejects_out_of_range_chunks_before_network() -> None:
    result = tool_live_fetch.fetch_live_url(
        _context(),
        {
            "url": "https://example.test/entry",
            "body_offset": 0,
            "body_chars": 8001,
        },
    )

    assert result["status"] == "error"
    assert result["error"] == "invalid_body_range"
    assert result["limits"]["body_chars"]["maximum"] == 8000


@pytest.mark.parametrize(
    "arguments",
    (
        {"body_match_limit": 11},
        {"body_match_context_chars": 1001},
    ),
)
def test_live_fetch_rejects_match_ranges_with_exact_limits_before_network(
    arguments: dict[str, object],
) -> None:
    result = tool_live_fetch.fetch_live_url(
        _context(),
        {"url": "https://example.test/entry", **arguments},
    )

    assert result["status"] == "error"
    assert result["error"] == "invalid_body_match_range"
    assert result["limits"] == {
        "body_match_limit": {"minimum": 1, "maximum": 10},
        "body_match_context_chars": {"minimum": 1, "maximum": 1000},
    }


@pytest.mark.parametrize(
    "queries",
    (
        [],
        ["same", "same"],
        [str(index) for index in range(9)],
        ["x" * 201],
    ),
)
def test_live_fetch_rejects_invalid_body_query_batches(
    queries: list[str],
) -> None:
    result = tool_live_fetch.fetch_live_url(
        SimpleNamespace(),
        {
            "url": "https://example.test/entry",
            "body_queries": queries,
        },
    )

    assert result["status"] == "error"
    assert result["error"] == "invalid_body_queries"
    assert result["limits"] == {
        "maximum_items": 8,
        "item_max_chars": 200,
        "unique_items": True,
    }


def test_live_fetch_rejects_singular_and_batch_query_together() -> None:
    result = tool_live_fetch.fetch_live_url(
        SimpleNamespace(),
        {
            "url": "https://example.test/entry",
            "body_query": "one",
            "body_queries": ["two"],
        },
    )

    assert result == {"status": "error", "error": "ambiguous_body_query"}


def test_live_fetch_batches_queries_with_shared_hard_bounded_context() -> None:
    queries = tuple(f"query-{index}" for index in range(8))
    body = "".join(query + ("." * 1200) for _round in range(10) for query in queries)
    context = SimpleNamespace(live_response_cache={})
    payload = {"status": "ok", "http_status": 200, "body_bytes": len(body)}
    handle = tool_live_fetch._cache_response(context, payload, body)
    assert handle is not None

    result = tool_live_fetch.fetch_live_url(
        context,
        {
            "response_handle": handle,
            "body_queries": list(queries),
            "body_match_limit": 10,
            "body_match_context_chars": 900,
        },
    )

    assert [item["query"] for item in result["body_query_results"]] == list(queries)
    assert all(item["matches"] for item in result["body_query_results"])
    assert all(len(item["matches"]) == 10 for item in result["body_query_results"])
    assert all(
        item["matches_truncated"] is False for item in result["body_query_results"]
    )
    assert all(
        item["match_context_truncated"] is True for item in result["body_query_results"]
    )
    assert any(
        match["chunk_index"] is None
        for item in result["body_query_results"]
        for match in item["matches"]
    )
    chunks = result["body_match_chunks"]
    assert result["body_match_output_chars"] == sum(
        len(chunk["body_chunk"]) for chunk in chunks
    )
    assert result["body_match_output_chars"] <= 8000
    assert result["body_match_output_limit_chars"] == 8000
    assert result["body_match_output_truncated"] is True
    assert "body_chunk" not in result


def test_live_fetch_merges_overlapping_unicode_query_contexts() -> None:
    queries = ("alphaβgamma", "βga", "gamma")
    body = ("頭" * 50) + queries[0] + ("中" * 100) + queries[0] + ("尾" * 50)
    context = SimpleNamespace(live_response_cache={})
    handle = tool_live_fetch._cache_response(
        context,
        {"status": "ok", "http_status": 200, "body_bytes": len(body.encode())},
        body,
    )
    assert handle is not None

    result = tool_live_fetch.fetch_live_url(
        context,
        {
            "response_handle": handle,
            "body_queries": list(queries),
            "body_match_limit": 10,
            "body_match_context_chars": 40,
        },
    )

    chunks = result["body_match_chunks"]
    assert len(chunks) == 2
    assert [chunk["chunk_index"] for chunk in chunks] == list(range(len(chunks)))
    for previous, current in zip(chunks, chunks[1:]):
        previous_end = previous["chunk_offset"] + len(previous["body_chunk"])
        assert previous_end <= current["chunk_offset"]
    assert sum(len(chunk["body_chunk"]) for chunk in chunks) <= 8000

    for query_result in result["body_query_results"]:
        query = query_result["query"]
        assert len(query_result["matches"]) == 2
        for match in query_result["matches"]:
            chunk_index = match["chunk_index"]
            assert isinstance(chunk_index, int)
            chunk = chunks[chunk_index]
            relative = match["match_offset"] - chunk["chunk_offset"]
            assert chunk["body_chunk"][relative : relative + len(query)] == query


def test_live_response_handle_collision_does_not_replace_cached_body(
    monkeypatch,
) -> None:
    context = SimpleNamespace(live_response_cache={})
    first_payload = {"status": "ok", "body_bytes": 5}
    first_handle = tool_live_fetch._cache_response(context, first_payload, "first")
    assert first_handle is not None
    assert first_payload["response_handle"] == first_handle
    first_cached = context.live_response_cache[first_handle]
    tokens = iter((first_handle.removeprefix("live:"), "b" * 24))
    monkeypatch.setattr(
        tool_live_fetch.secrets, "token_hex", lambda _bytes: next(tokens)
    )

    second_handle = tool_live_fetch._cache_response(
        context,
        {"status": "ok", "body_bytes": 6},
        "second",
    )

    assert second_handle == "live:" + "b" * 24
    assert context.live_response_cache[first_handle] is first_cached
    assert first_cached.payload["response_handle"] == first_handle
    assert context.live_response_cache[first_handle].body == "first"
    assert (
        context.live_response_cache[second_handle].payload["response_handle"]
        == second_handle
    )
    assert context.live_response_cache[second_handle].body == "second"
