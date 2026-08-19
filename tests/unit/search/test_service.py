from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from aichiver.capture_identity import pack_capture_id
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetCapture,
    GetUrl,
    GetUrlState,
    PostCapture,
    PostUrl,
)
from aichiver.search import service as search_service_module
from aichiver.search.query import SearchFilters
from aichiver.search.service import search_captures, summarize_search_facets
from aichiver.time import encode_project_second
from aichiver.url_identity import reconstruct_persisted_url


_DOMAIN = SimpleNamespace(subdomain=None)
_APEX = SimpleNamespace(apex_hostname="example.com")


def _capture_id(at: datetime, *, duration_tick: int = 0) -> int:
    return pack_capture_id(encode_project_second(at), 0, duration_tick)


def _url(url_id: int, path: str) -> SimpleNamespace:
    return SimpleNamespace(id=url_id, is_https=True, path=path)


def _row(capture: object, url: object) -> tuple[object, object, object, object]:
    return capture, url, _DOMAIN, _APEX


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

    def populate_existing(self) -> "_FakeQuery":
        return self

    def all(self) -> list[object]:
        return self._rows


class _FakeDb:
    def __init__(self, rows_by_query: dict[tuple[type, ...], list[object]]) -> None:
        self._rows_by_query = rows_by_query
        get_rows = rows_by_query.get(
            (GetCapture, GetUrl, FullDomain, ApexDomain),
            [],
        )
        self._rows_by_query.setdefault(
            (GetUrlState,),
            [
                SimpleNamespace(
                    url_id=url.id,
                    last_http_status=None,
                    last_processing_error_kind=None,
                )
                for _capture, url, _full_domain, _apex in get_rows
            ],
        )

    def query(self, *models: type) -> _FakeQuery:
        return _FakeQuery(self._rows_by_query.get(models, []))


@pytest.fixture(autouse=True)
def _stub_recent_capture_graphs(monkeypatch: pytest.MonkeyPatch) -> None:
    def recent(db: _FakeDb, *, capture_kind: str, limit: int):
        key = (
            (GetCapture, GetUrl, FullDomain, ApexDomain)
            if capture_kind == "get"
            else (PostCapture, PostUrl, FullDomain, ApexDomain)
        )
        return [
            SimpleNamespace(
                kind=capture_kind,
                capture=capture,
                url=url,
                original_url=reconstruct_persisted_url(
                    apex_hostname=apex.apex_hostname,
                    subdomain=full_domain.subdomain,
                    is_https=url.is_https,
                    path=url.path,
                ),
            )
            for capture, url, full_domain, apex in db._rows_by_query.get(key, [])[:limit]
        ]

    monkeypatch.setattr(
        search_service_module.capture_lookup,
        "recent_capture_selections",
        recent,
    )


def test_search_captures_uses_capture_and_url_metadata() -> None:
    captured_at = datetime(2026, 9, 1, tzinfo=UTC)
    capture_id = _capture_id(captured_at, duration_tick=11)
    assert capture_id > 2**53 - 1
    get_capture = SimpleNamespace(
        id=capture_id,
        url_id=7,
        final_url_override="https://example.com/thread/1",
        finished_at=captured_at,
        http_status=200,
    )
    get_url = _url(7, "/source/1")
    db = _FakeDb(
        {
            (GetCapture, GetUrl, FullDomain, ApexDomain): [_row(get_capture, get_url)],
            (PostCapture, PostUrl, FullDomain, ApexDomain): [],
        }
    )

    result = search_captures(db, "thread")

    assert result == [
        {
            "capture_id": str(capture_id),
            "capture_kind": "get",
            "captured_at": int(captured_at.timestamp()),
            "final_url": "https://example.com/thread/1",
            "http_status": 200,
            "original_url": "https://example.com/source/1",
            "last_http_status": None,
            "last_processing_error_kind": None,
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
        id=_capture_id(datetime(2026, 8, 11, 0, 0, 1, tzinfo=UTC)),
        url_id=9,
        artifact_id=31,
        final_url_override="https://example.com/thread/3",
        finished_at=None,
        http_status=200,
    )
    get_url = _url(9, "/source/3")
    db = _FakeDb(
        {
            (GetCapture, GetUrl, FullDomain, ApexDomain): [_row(get_capture, get_url)],
            (PostCapture, PostUrl, FullDomain, ApexDomain): [],
        }
    )

    assert search_captures(db, "needle phrase") == []


def test_search_captures_does_not_match_synthetic_completion_status() -> None:
    capture = SimpleNamespace(
        id=_capture_id(datetime(2026, 8, 11, 0, 0, 2, tzinfo=UTC)),
        url_id=10,
        final_url_override=None,
        finished_at=None,
        http_status=200,
    )
    url = _url(10, "/archive")
    db = _FakeDb(
        {
            (GetCapture, GetUrl, FullDomain, ApexDomain): [_row(capture, url)],
            (PostCapture, PostUrl, FullDomain, ApexDomain): [],
        }
    )

    assert search_captures(db, "completed") == []


def test_search_captures_can_match_url_execution_error_state() -> None:
    get_capture = SimpleNamespace(
        id=_capture_id(datetime(2026, 8, 11, 0, 0, 3, tzinfo=UTC)),
        url_id=8,
        final_url_override=None,
        finished_at=None,
        http_status=None,
    )
    url = _url(8, "/timeout")
    db = _FakeDb(
        {
            (GetCapture, GetUrl, FullDomain, ApexDomain): [_row(get_capture, url)],
            (PostCapture, PostUrl, FullDomain, ApexDomain): [],
            (GetUrlState,): [
                SimpleNamespace(
                    url_id=url.id,
                    last_http_status=503,
                    last_processing_error_kind="TimeoutError",
                )
            ],
        }
    )

    result = search_captures(db, "timeout")

    assert result[0]["matched_fields"] == [
        "final_url",
        "original_url",
        "last_processing_error_kind",
    ]
    assert result[0]["rank"] == 270
    assert result[0]["snippet"] == "https://example.com/timeout"


def test_search_captures_filters_metadata_results() -> None:
    get_capture_id = _capture_id(datetime(2026, 8, 11, 0, 0, 4, tzinfo=UTC))
    post_capture_id = _capture_id(datetime(2026, 8, 11, 0, 0, 5, tzinfo=UTC))
    get_capture = SimpleNamespace(
        id=get_capture_id,
        url_id=8,
        final_url_override="https://example.com/a",
        finished_at=None,
        http_status=200,
    )
    post_capture = SimpleNamespace(
        id=post_capture_id,
        url_id=9,
        final_url_override="https://example.com/a-post",
        finished_at=None,
        http_status=201,
    )
    get_url = _url(8, "/a")
    post_url = _url(9, "/a-post")
    db = _FakeDb(
        {
            (GetCapture, GetUrl, FullDomain, ApexDomain): [_row(get_capture, get_url)],
            (PostCapture, PostUrl, FullDomain, ApexDomain): [_row(post_capture, post_url)],
        }
    )

    result = search_captures(db, "example", filters=SearchFilters(capture_kind="post"))

    assert [item["capture_id"] for item in result] == [str(post_capture_id)]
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
