from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from webarchiver.db.models import GetCapture, GetUrl, PostCapture, PostUrl
from webarchiver.search.query import SearchFilters
from webarchiver.search.service import search_captures, summarize_search_facets


class _FakeQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def filter(self, *args: object) -> "_FakeQuery":
        return self

    def join(self, *args: object) -> "_FakeQuery":
        return self

    def order_by(self, *args: object) -> "_FakeQuery":
        return self

    def limit(self, value: int) -> "_FakeQuery":
        return self

    def all(self) -> list[object]:
        return self._rows


class _FakeDb:
    def __init__(self, rows_by_query: dict[tuple[type, ...], list[object]]) -> None:
        self._rows_by_query = rows_by_query

    def query(self, *models: type) -> _FakeQuery:
        return _FakeQuery(self._rows_by_query.get(models, []))


def test_search_captures_uses_capture_and_url_metadata() -> None:
    captured_at = datetime(2026, 5, 11, tzinfo=UTC)
    get_capture = SimpleNamespace(
        id=11,
        url_id=7,
        final_url_override="https://example.com/thread/1",
        finished_at=captured_at,
        http_status=200,
    )
    get_url = SimpleNamespace(
        id=7,
        original_url="https://example.com/source/1",
        last_http_status=None,
        last_error_kind=None,
    )
    db = _FakeDb(
        {
            (GetCapture, GetUrl): [(get_capture, get_url)],
            (PostCapture, PostUrl): [],
        }
    )

    result = search_captures(db, "thread")

    assert result == [
        {
            "capture_id": 11,
            "capture_kind": "get",
            "captured_at": int(captured_at.timestamp()),
            "final_url": "https://example.com/thread/1",
            "http_status": 200,
            "original_url": "https://example.com/source/1",
            "last_http_status": None,
            "last_error_kind": None,
            "matched_fields": ["final_url"],
            "rank": 100,
            "rank_diagnostics": {
                "matched_fields": [{"field": "final_url", "weight": 100}],
                "field_score": 100,
                "topic_bonus": 0,
                "total_rank": 100,
            },
            "snippet": "https://example.com/thread/1",
            "snippet_diagnostics": {
                "source_field": "final_url",
                "matched_terms": ["thread"],
                "term_field_matches": [{"term": "thread", "fields": ["final_url"]}],
            },
            "search_source": "metadata",
        }
    ]


def test_search_captures_does_not_search_response_body() -> None:
    get_capture = SimpleNamespace(
        id=13,
        url_id=9,
        artifact_id=31,
        final_url_override="https://example.com/thread/3",
        finished_at=None,
        http_status=200,
    )
    get_url = SimpleNamespace(
        id=9,
        original_url="https://example.com/source/3",
        last_http_status=None,
        last_error_kind=None,
    )
    db = _FakeDb(
        {
            (GetCapture, GetUrl): [(get_capture, get_url)],
            (PostCapture, PostUrl): [],
        }
    )

    assert search_captures(db, "needle phrase") == []


def test_search_captures_does_not_match_synthetic_completion_status() -> None:
    capture = SimpleNamespace(
        id=14,
        url_id=10,
        final_url_override=None,
        finished_at=None,
        http_status=200,
    )
    url = SimpleNamespace(
        id=10,
        original_url="https://example.com/archive",
        last_http_status=None,
        last_error_kind=None,
    )
    db = _FakeDb(
        {
            (GetCapture, GetUrl): [(capture, url)],
            (PostCapture, PostUrl): [],
        }
    )

    assert search_captures(db, "completed") == []


def test_search_captures_can_match_url_execution_error_state() -> None:
    get_capture = SimpleNamespace(
        id=12,
        url_id=8,
        final_url_override=None,
        finished_at=None,
        http_status=None,
    )
    url = SimpleNamespace(
        id=8,
        original_url="https://example.com/timeout",
        last_http_status=503,
        last_error_kind="TimeoutError",
    )
    db = _FakeDb(
        {
            (GetCapture, GetUrl): [(get_capture, url)],
            (PostCapture, PostUrl): [],
        }
    )

    result = search_captures(db, "timeout")

    assert result[0]["matched_fields"] == [
        "final_url",
        "original_url",
        "last_error_kind",
    ]
    assert result[0]["rank"] == 270
    assert result[0]["snippet"] == "https://example.com/timeout"


def test_search_captures_filters_metadata_results() -> None:
    get_capture = SimpleNamespace(
        id=12,
        url_id=8,
        final_url_override="https://example.com/a",
        finished_at=None,
        http_status=200,
    )
    post_capture = SimpleNamespace(
        id=13,
        url_id=9,
        final_url_override="https://example.com/a-post",
        finished_at=None,
        http_status=201,
    )
    get_url = SimpleNamespace(
        id=8,
        original_url="https://example.com/a",
        last_http_status=None,
        last_error_kind=None,
    )
    post_url = SimpleNamespace(
        id=9,
        original_url="https://example.com/a-post",
    )
    db = _FakeDb(
        {
            (GetCapture, GetUrl): [(get_capture, get_url)],
            (PostCapture, PostUrl): [(post_capture, post_url)],
        }
    )

    result = search_captures(db, "example", filters=SearchFilters(capture_kind="post"))

    assert [item["capture_id"] for item in result] == [13]
    assert result[0]["capture_kind"] == "post"


def test_summarize_search_facets_counts_metadata_dimensions() -> None:
    items = [
        {
            "capture_kind": "get",
            "http_status": 200,
            "matched_fields": ["final_url"],
            "search_source": "metadata",
        },
        {
            "capture_kind": "post",
            "http_status": 200,
            "matched_fields": ["original_url"],
            "search_source": "metadata",
        },
        {
            "capture_kind": "get",
            "http_status": None,
            "matched_fields": [],
        },
    ]

    assert summarize_search_facets(items) == {
        "capture_kind": [
            {"value": "get", "count": 2},
            {"value": "post", "count": 1},
        ],
        "http_status": [
            {"value": "200", "count": 2},
            {"value": "unknown", "count": 1},
        ],
        "matched_fields": [
            {"value": "final_url", "count": 1},
            {"value": "original_url", "count": 1},
        ],
        "search_source": [
            {"value": "metadata", "count": 3},
        ],
    }
