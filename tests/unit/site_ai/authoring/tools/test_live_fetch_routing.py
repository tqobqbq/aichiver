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
        "require_http_url_syntax",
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
        "require_http_url_syntax",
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
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(
        live_routes,
        "list_fetch_routes",
        lambda _context: {"status": "ok", "default_route_id": "direct"},
    )

    def resolve(_context, route_id):
        observed.append(route_id)
        return None, {"status": "error", "error": "stopped_after_route_selection"}

    monkeypatch.setattr(live_routes, "resolve_fetch_route", resolve)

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
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(
        live_routes,
        "resolve_fetch_route",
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
        live_routes,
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

    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", block_target)
    monkeypatch.setattr(
        live_routes,
        "resolve_fetch_route",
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
