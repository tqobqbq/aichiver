from __future__ import annotations

import hashlib
from types import SimpleNamespace

from webarchiver.site_ai import tool_live_fetch
from webarchiver.site_ai.tool_catalog import site_ai_tool_definitions


class _Throttle:
    def reserve(self, *_args, **_kwargs):
        return SimpleNamespace(allowed=True, retry_after_seconds=0.0, cost=1)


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

    context = SimpleNamespace(execution_scope=None)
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

    assert len(continued["body_matches"]) == 2
    assert continued["body_matches_truncated"] is True
    assert "body_chunk" not in continued
    assert calls == ["https://example.test/entry"]
    assert not hasattr(context, "db")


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
    assert properties["response_handle"]["maxLength"] == 64
    assert definition["parameters"]["required"] == []


def test_live_fetch_rejects_out_of_range_chunks_before_network() -> None:
    result = tool_live_fetch.fetch_live_url(
        SimpleNamespace(),
        {
            "url": "https://example.test/entry",
            "body_offset": 0,
            "body_chars": 8001,
        },
    )

    assert result == {"status": "error", "error": "invalid_body_range"}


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
    monkeypatch.setattr(tool_live_fetch.secrets, "token_hex", lambda _bytes: next(tokens))

    second_handle = tool_live_fetch._cache_response(
        context,
        {"status": "ok", "body_bytes": 6},
        "second",
    )

    assert second_handle == "live:" + "b" * 24
    assert context.live_response_cache[first_handle] is first_cached
    assert first_cached.payload["response_handle"] == first_handle
    assert context.live_response_cache[first_handle].body == "first"
    assert context.live_response_cache[second_handle].payload["response_handle"] == second_handle
    assert context.live_response_cache[second_handle].body == "second"
