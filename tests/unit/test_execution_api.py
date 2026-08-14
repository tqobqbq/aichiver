from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.api.routes_executions import _capture_item, frontier_trace, recent_executions


def test_recent_executions_route_exists() -> None:
    assert callable(recent_executions)


def test_recent_capture_item_omits_unpersisted_completion_status() -> None:
    finished_at = datetime(2026, 8, 9, 12, tzinfo=UTC)
    capture = SimpleNamespace(
        id=8,
        final_url_override=None,
        finished_at=finished_at,
    )
    url = SimpleNamespace(original_url="https://example.com/root")

    assert _capture_item(capture, url=url, kind="get") == {
        "kind": "get",
        "id": 8,
        "final_url": "https://example.com/root",
        "occurred_at": int(finished_at.timestamp()),
        "captured_at": int(finished_at.timestamp()),
    }


def test_frontier_trace_returns_recent_failed_attempts() -> None:
    attempted_at = datetime(2026, 7, 10, 12, 0, tzinfo=UTC)
    row = SimpleNamespace(
        id=12,
        original_url="https://example.com/failed",
        last_attempted_at=attempted_at,
        last_error_kind="timeout",
        last_capture_id=None,
        consecutive_failures=2,
        suppression_reason=None,
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.order_by.return_value.limit.return_value.all.return_value = [row]

    result = frontier_trace(db=db)

    assert result == {
        "items": [
            {
                "id": 12,
                "url_id": 12,
                "url": "https://example.com/failed",
                "last_attempted_at": int(attempted_at.timestamp()),
                "last_error_kind": "timeout",
                "last_capture_id": None,
                "consecutive_failures": 2,
                "suppression_reason": None,
            }
        ]
    }
