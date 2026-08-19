from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from aichiver.db.enums import ProxyHealth
from aichiver.site_ai.authoring.tools import live_fetch as tool_live_fetch
from aichiver.site_ai.authoring.tools import live_response, live_routes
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
@pytest.mark.parametrize("health", [ProxyHealth.DEAD, "dead"])
def test_endpoint_availability_accepts_enum_and_string_dead_health(
    health: ProxyHealth | str,
) -> None:
    row = SimpleNamespace(
        enabled=True,
        health=health,
        cooldown_until=None,
    )

    assert live_routes.endpoint_availability(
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

    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "aichiver.capture.requests_capture.fetch_url",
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
    assert result["body_bytes"] == len(body.encode())
    assert "body_sha256" not in result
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


def test_live_fetch_reports_captured_size_and_keeps_text_for_chunks(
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
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "aichiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: capture,
    )

    context = _context()
    result = tool_live_fetch.fetch_live_url(
        context,
        {"url": "https://example.test/latin-1", "route_id": "direct"},
    )

    assert result["body_bytes"] == len(captured)
    assert "body_sha256" not in result
    assert result["body_observation"] == "text"
    assert result["body_text_available"] is True
    assert result["body_chunk"] == decoded

    continued = tool_live_fetch.fetch_live_url(
        context,
        {"response_handle": result["response_handle"]},
    )
    assert "body_sha256" not in continued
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
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "aichiver.capture.requests_capture.fetch_url",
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
    assert "body_sha256" not in result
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
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "aichiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: capture,
    )

    result = tool_live_fetch.fetch_live_url(
        _context(),
        {"url": "https://example.test/rendered", "route_id": "direct"},
    )
    encoded = decoded.encode()

    assert result["body_bytes"] == len(encoded)
    assert "body_sha256" not in result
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
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: _Throttle())
    monkeypatch.setattr(
        "aichiver.capture.requests_capture.fetch_url",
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

    observed = live_response.capture_body_observation(capture)

    assert observed == (
        captured,
        None,
        "bytes_only",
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

    assert live_response.capture_body_observation(empty_bytes) == (
        b"",
        None,
        "bytes_only",
    )
    assert live_response.capture_body_observation(unavailable) == (
        None,
        None,
        "unavailable",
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
