from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from webarchiver.db.models import GetCapture, PostCapture, Url
from webarchiver.search.service import search_captures


class _FakeQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def filter(self, *args: object) -> "_FakeQuery":
        return self

    def order_by(self, *args: object) -> "_FakeQuery":
        return self

    def limit(self, value: int) -> "_FakeQuery":
        return self

    def all(self) -> list[object]:
        return self._rows


class _FakeDb:
    def __init__(self, rows_by_model: dict[type, list[object]]) -> None:
        self._rows_by_model = rows_by_model

    def query(self, model: type) -> _FakeQuery:
        return _FakeQuery(self._rows_by_model.get(model, []))


def test_search_captures_uses_real_capture_columns_without_error_message() -> None:
    captured_at = datetime(2026, 5, 11, tzinfo=UTC)
    get_capture = SimpleNamespace(
        id=11,
        url_id=7,
        final_url="https://example.com/thread/1",
        finished_at=captured_at,
        http_status=200,
        status=SimpleNamespace(value="completed"),
    )
    db = _FakeDb({GetCapture: [get_capture], PostCapture: [], Url: []})

    result = search_captures(db, "thread")

    assert result == [
        {
            "capture_id": 11,
            "capture_kind": "get",
            "captured_at": "2026-05-11T00:00:00+00:00",
            "final_url": "https://example.com/thread/1",
            "http_status": 200,
            "original_url": None,
            "last_http_status": None,
            "last_error_kind": None,
        }
    ]


def test_search_captures_can_match_url_execution_error_state() -> None:
    get_capture = SimpleNamespace(
        id=12,
        url_id=8,
        final_url=None,
        finished_at=None,
        http_status=None,
        status=SimpleNamespace(value="failed"),
    )
    url = SimpleNamespace(
        id=8,
        original_url="https://example.com/timeout",
        last_http_status=503,
        last_error_kind="TimeoutError",
    )
    db = _FakeDb({GetCapture: [get_capture], PostCapture: [], Url: [url]})

    result = search_captures(db, "timeout")

    assert result == [
        {
            "capture_id": 12,
            "capture_kind": "get",
            "captured_at": None,
            "final_url": None,
            "http_status": None,
            "original_url": "https://example.com/timeout",
            "last_http_status": 503,
            "last_error_kind": "TimeoutError",
        }
    ]
