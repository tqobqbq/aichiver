from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from aichiver.api.app import create_app
from aichiver.api.crawl.frontier import frontier_summary, retry_frontier, router
from aichiver.api.deps import db_session
from aichiver.application.platform.display_counts import DisplayCounts
from aichiver.config import get_settings
from aichiver.db.models import GetUrlState

_SWEEP = {
    "persisted_cursor": 4,
    "sweep_started_at": 1_787_443_200,
    "fixed_tail": 9,
    "threshold_round": 750_000,
    "urgency_policy_state": '{"profile":"0123456789abcdef"}',
}

_RUNNER = {"new_lane": {"queue_size": 1, "in_flight_count": 0, "exhausted": False}}


class _CountsCache:
    def __init__(self) -> None:
        self.reads: list[bool] = []

    def read(self, _db: object, *, refresh: bool = False) -> DisplayCounts:
        self.reads.append(refresh)
        return DisplayCounts(
            computed_at=datetime(2026, 9, 19, 12, tzinfo=UTC),
            frontier_estimated_total=10,
            package_total=3,
            ready_package_count=2,
            waiting_package_count=1,
            modifying_package_count=0,
            unavailable_package_count=0,
            waiting_apex_count=0,
            unfinished_job_count=5,
        )


def _request(cache: _CountsCache | None = None, **resources) -> SimpleNamespace:
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(resources=SimpleNamespace(**{
                "display_counts": cache,
                "frontier_runner": SimpleNamespace(status=lambda: _RUNNER),
                "learning": SimpleNamespace(frontier_decision_counts=lambda: {"percentile": 2, "pruned": 1}),
                **resources,
            }))
        )
    )


def test_frontier_router_keeps_only_the_current_operator_surfaces() -> None:
    assert {route.path for route in router.routes} == {
        "/api/frontier/summary",
        "/api/frontier/page",
        "/api/frontier/{frontier_id}/retry",
        "/api/frontier/{frontier_id}/suppress",
    }


def test_frontier_summary_pairs_shared_counts_with_the_live_sweep() -> None:
    cache = _CountsCache()

    with patch(
        "aichiver.crawl.frontier.operator.frontier_sweep",
        return_value=_SWEEP,
    ) as sweep:
        payload = frontier_summary(request=_request(cache), db=object())  # type: ignore[arg-type]

    sweep.assert_called_once()
    assert cache.reads == [False]
    assert payload == {
        "counts": {
            "computed_at": 1_789_819_200,
            "frontier": {"estimated_total": 10},
            "site_ai_packages": {
                "total": 3, "ready": 2, "waiting": 1,
                "modifying": 0, "unavailable": 0, "waiting_apex": 0,
            },
            "authoring_workflows": {"unfinished": 5},
        },
        "sweep": _SWEEP,
        "runner": _RUNNER,
        "decisions": {"percentile": 2, "pruned": 1},
    }


def test_frontier_summary_forwards_an_explicit_refresh() -> None:
    cache = _CountsCache()

    with patch("aichiver.crawl.frontier.operator.frontier_sweep", return_value=_SWEEP):
        frontier_summary(request=_request(cache), refresh=True, db=object())  # type: ignore[arg-type]

    assert cache.reads == [True]


@pytest.mark.parametrize("commit_fails", [False, True])
@pytest.mark.parametrize("queued", [False, True])
def test_retry_enqueues_only_after_the_url_reset_commits(commit_fails, queued) -> None:
    runner = SimpleNamespace(prioritize=Mock(return_value=queued))
    state = GetUrlState(
        url_id=7, suppression_reason="retry-me", processing_consecutive_failures=2,
        last_processing_attempted_at=datetime(2026, 9, 19, tzinfo=UTC),
    )
    db = Mock()
    db.get.return_value = state

    def commit():
        runner.prioritize.assert_not_called()
        assert state.last_processing_attempted_at is None
        assert state.suppression_reason is None
        assert state.processing_consecutive_failures == 0
        if commit_fails:
            raise RuntimeError("commit failed")

    db.commit.side_effect = commit
    request = _request(frontier_runner=runner)
    if commit_fails:
        with pytest.raises(RuntimeError, match="commit failed"):
            retry_frontier(7, request, db)
        runner.prioritize.assert_not_called()
    else:
        assert retry_frontier(7, request, db) == {"url_id": 7, "queued": queued}
        db.commit.assert_called_once()
        runner.prioritize.assert_called_once_with(7)
    db.get.assert_called_once_with(GetUrlState, 7)
    db.query.assert_not_called()


def test_missing_retry_target_never_enqueues() -> None:
    runner = SimpleNamespace(prioritize=Mock())
    db = Mock()
    db.get.return_value = None

    with pytest.raises(HTTPException) as caught:
        retry_frontier(7, _request(frontier_runner=runner), db)

    assert caught.value.status_code == 404
    db.commit.assert_not_called()
    runner.prioritize.assert_not_called()


def _client(db):
    app = create_app()
    app.dependency_overrides[db_session] = lambda: db
    return TestClient(app, headers={"Origin": get_settings().app_origin})


@pytest.mark.parametrize("payload", [None, {}, {"reason": ""}, {"reason": "   "},
                                     {"reason": 123}, {"reason": "x" * 121},
                                     {"reason": "operator", "extra": True}])
def test_suppression_requires_a_nonempty_bounded_reason(payload) -> None:
    db = Mock()
    response = _client(db).post("/api/frontier/7/suppress", json=payload)
    assert response.status_code == 422
    db.get.assert_not_called()
    db.commit.assert_not_called()


def test_suppression_returns_only_the_committed_receipt() -> None:
    db = Mock()
    state = GetUrlState(url_id=7)
    db.get.return_value = state
    response = _client(db).post("/api/frontier/7/suppress", json={"reason": "  operator  "})
    assert response.status_code == 200
    assert response.json() == {"id": 7, "suppression_reason": "operator"}
    assert state.suppression_reason == "operator"
    db.commit.assert_called_once()
    db.query.assert_not_called()


def test_missing_suppression_target_returns_404() -> None:
    db = Mock()
    db.get.return_value = None
    response = _client(db).post("/api/frontier/7/suppress", json={"reason": "operator"})
    assert response.status_code == 404
    db.commit.assert_not_called()


@pytest.mark.parametrize("limit", [0, 1001])
def test_frontier_page_limit_uses_request_validation(limit) -> None:
    db = Mock()
    response = _client(db).get("/api/frontier/page", params={"limit": limit})
    assert response.status_code == 422
    db.query.assert_not_called()
