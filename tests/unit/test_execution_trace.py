from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_executions import execution_trace, frontier_trace


def test_execution_trace_route_exists() -> None:
    assert callable(execution_trace)


def test_frontier_trace_leaves_source_capture_unknown_in_runtime_projection() -> None:
    projected_child = SimpleNamespace(
        frontier_id=21,
        url=SimpleNamespace(
            id=21,
            original_url="https://example.com/thread/1",
            last_capture_id=8,
            last_http_status=None,
            last_error_kind=None,
            consecutive_failures=0,
            last_attempted_at=None,
            last_success_at=None,
        ),
        hints=SimpleNamespace(reason_tags=("content", "new-candidate")),
        status="queued",
        next_eligible_at=None,
        attempt_count=0,
    )
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_executions.service.frontier_runner.project_frontier",
        return_value=[projected_child],
    ):
        result = frontier_trace(db=db)

    assert result == {
        "items": [
            {
                "id": 21,
                "url_id": 21,
                "source_capture_kind": None,
                "source_capture_id": None,
                "status": "queued",
                "attempt_count": 0,
                "reason": "content,new-candidate",
                "next_eligible_at": None,
            }
        ]
    }


def test_execution_trace_returns_no_frontier_children_without_persisted_lineage() -> None:
    capture = SimpleNamespace(id=8, script_id=11, final_url="https://example.com/root", http_status=200)
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = capture

    result = execution_trace("get", 8, db=db)

    assert result == {
        "capture": {
            "id": 8,
            "kind": "get",
            "script_id": 11,
            "final_url": "https://example.com/root",
            "http_status": 200,
        },
        "frontier_children": [],
    }
