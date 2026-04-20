from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_readiness import get_readiness
from webarchiver.readiness import build_readiness_snapshot


def test_build_readiness_snapshot_aggregates_scheduler_projection() -> None:
    db = MagicMock()
    cooldown_until = datetime.now(UTC) + timedelta(minutes=5)
    projected_items = [
        SimpleNamespace(
            status="queued",
            hints=SimpleNamespace(suppression_hint=None),
            apex_domain=SimpleNamespace(cooldown_until=None),
        ),
        SimpleNamespace(
            status="blocked",
            hints=SimpleNamespace(suppression_hint="failure-backoff"),
            apex_domain=SimpleNamespace(cooldown_until=cooldown_until),
        ),
        SimpleNamespace(
            status="retry",
            hints=SimpleNamespace(suppression_hint="failure-backoff"),
            apex_domain=SimpleNamespace(cooldown_until=None),
        ),
        SimpleNamespace(
            status="revisit",
            hints=SimpleNamespace(suppression_hint="search-results"),
            apex_domain=SimpleNamespace(cooldown_until=cooldown_until),
        ),
        SimpleNamespace(
            status="blocked",
            hints=SimpleNamespace(suppression_hint=None),
            apex_domain=SimpleNamespace(cooldown_until=None),
        ),
    ]

    with patch(
        "webarchiver.frontier_runner.FrontierRunner.project_frontier",
        return_value=projected_items,
    ) as mock_project_frontier:
        snapshot = build_readiness_snapshot(db)

    assert snapshot["scheduler"] == {
        "frontier_item_count": 5,
        "status_counts": {
            "queued": 1,
            "blocked": 2,
            "retry": 1,
            "revisit": 1,
        },
        "suppression_counts": {
            "failure-backoff": 2,
            "search-results": 1,
        },
        "cooldown_domain_count": 2,
        "projection_available": True,
        "domain_budget_visible": True,
    }
    assert snapshot["governance"] == {}
    assert snapshot["readiness_summary"] == {
        "status": "not_ready",
        "reasons": [],
        "checks": {
            "scheduler_projection_available": True,
            "scheduler_domain_budget_visible": True,
            "governance_trial_surface_available": False,
            "governance_active_selection_visible": False,
            "phase2_attachment_points_documented": True,
        },
    }
    mock_project_frontier.assert_called_once_with(db, limit=500, include_suppressed=True)


def test_readiness_route_returns_aggregated_payload() -> None:
    db = MagicMock()
    payload = {
        "scheduler": {},
        "governance": {},
        "readiness_summary": {
            "status": "not_ready",
            "reasons": [],
            "checks": {},
        },
    }

    with patch("webarchiver.api.routes_readiness.build_readiness_snapshot", return_value=payload) as mock_build:
        result = get_readiness(db=db)

    assert result == payload
    mock_build.assert_called_once_with(db)
