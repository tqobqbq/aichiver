from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from aichiver.db.enums import ProxyHealth
from aichiver.site_ai.authoring.tools import live_fetch as tool_live_fetch
from aichiver.site_ai.authoring.tools import live_response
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
    handle = live_response.cache_response(context, payload, body)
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
    handle = live_response.cache_response(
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
    first_handle = live_response.cache_response(context, first_payload, "first")
    assert first_handle is not None
    assert first_payload["response_handle"] == first_handle
    first_cached = context.live_response_cache[first_handle]
    tokens = iter((first_handle.removeprefix("live:"), "b" * 24))
    monkeypatch.setattr(
        live_response.secrets, "token_hex", lambda _bytes: next(tokens)
    )

    second_handle = live_response.cache_response(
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
