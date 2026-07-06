from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_executions import frontier_trace, recent_executions


def _projected_item(*, frontier_id: int, status: str, state: str, consecutive_failures: int, reason_tags: tuple[str, ...]):
    return SimpleNamespace(
        frontier_id=frontier_id,
        url=SimpleNamespace(
            id=frontier_id,
            state=state,
            last_capture_id=None,
            consecutive_failures=consecutive_failures,
        ),
        hints=SimpleNamespace(reason_tags=reason_tags),
        status=status,
    )


def test_recent_executions_route_exists() -> None:
    assert callable(recent_executions)


def test_frontier_trace_returns_runtime_projection_items() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=12,
        status="retry",
        state="failed",
        consecutive_failures=2,
        reason_tags=("content", "retry-candidate"),
    )

    with patch(
        "webarchiver.api.routes_executions.service.frontier_runner.project_frontier",
        return_value=[projected],
    ) as mock_project:
        result = frontier_trace(db=db)

    assert result == {
        "items": [
            {
                "id": 12,
                "url_id": 12,
                "status": "retry",
                "state": "failed",
                "last_capture_id": None,
                "consecutive_failures": 2,
                "reason": "content,retry-candidate",
            }
        ]
    }
    mock_project.assert_called_once_with(db, limit=50, include_suppressed=True)
