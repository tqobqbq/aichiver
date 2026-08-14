from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.api.routes_executions import execution_trace, frontier_trace
from webarchiver.db.models import GetUrl


def test_execution_trace_route_exists() -> None:
    assert callable(execution_trace)


def test_frontier_trace_serializes_recent_attempts() -> None:
    attempted_at = datetime(2026, 7, 10, 12, 0, tzinfo=UTC)
    row = SimpleNamespace(
        id=21,
        original_url="https://example.com/thread/1",
        last_attempted_at=attempted_at,
        last_error_kind=None,
        last_capture_id=8,
        consecutive_failures=0,
        suppression_reason=None,
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.order_by.return_value.limit.return_value.all.return_value = [row]

    result = frontier_trace(db=db)

    assert result == {
        "items": [
            {
                "id": 21,
                "url_id": 21,
                "url": "https://example.com/thread/1",
                    "last_attempted_at": int(attempted_at.timestamp()),
                "last_error_kind": None,
                "last_capture_id": 8,
                "consecutive_failures": 0,
                "suppression_reason": None,
            }
        ]
    }


def test_execution_trace_returns_no_frontier_children_without_persisted_lineage() -> None:
    capture = SimpleNamespace(
        id=8,
        url_id=21,
        final_url_override=None,
        http_status=200,
    )
    url = SimpleNamespace(id=21, original_url="https://example.com/root")
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = capture
    db.get.return_value = url

    result = execution_trace("get", 8, db=db)

    assert result == {
        "capture": {
            "id": 8,
            "kind": "get",
            "final_url": "https://example.com/root",
            "http_status": 200,
        },
        "frontier_children": [],
    }
    db.get.assert_called_once_with(GetUrl, 21)
