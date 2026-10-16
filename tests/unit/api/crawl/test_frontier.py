from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException
import pytest

from aichiver.api.crawl.frontier import frontier_summary, retry_frontier, router
from aichiver.application.platform.display_counts import DisplayCounts
from aichiver.crawl.frontier import operator
from aichiver.db.models import GetUrlState

_SWEEP = {
    "persisted_cursor": 4,
    "sweep_started_at": 1_787_443_200,
    "fixed_tail": 9,
    "threshold_round": 750_000,
    "urgency_policy_state": '{"profile":"0123456789abcdef"}',
}


class _CountsCache:
    def __init__(self) -> None:
        self.reads: list[bool] = []

    def read(self, _db: object, *, refresh: bool = False) -> DisplayCounts:
        self.reads.append(refresh)
        return DisplayCounts(
            computed_at=datetime(2026, 9, 19, 12, tzinfo=UTC),
            frontier_total=10,
            frontier_suppressed=2,
            frontier_failed=1,
            package_total=3,
            active_package_count=2,
            updating_package_count=1,
            waiting_apex_count=0,
            unfinished_job_count=5,
        )


def _request(cache: _CountsCache | None = None, **resources) -> SimpleNamespace:
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(resources=SimpleNamespace(display_counts=cache, **resources))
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
            "frontier": {
                "total": 10,
                "eligible": 8,
                "suppressed": 2,
                "failed": 1,
            },
            "site_ai_packages": {
                "total": 3,
                "active": 2,
                "updating": 1,
                "waiting_apex": 0,
            },
            "llm_jobs": {"unfinished": 5},
        },
        "sweep": _SWEEP,
    }


def test_frontier_summary_forwards_an_explicit_refresh() -> None:
    cache = _CountsCache()

    with patch(
        "aichiver.crawl.frontier.operator.frontier_sweep",
        return_value=_SWEEP,
    ):
        frontier_summary(request=_request(cache), refresh=True, db=object())  # type: ignore[arg-type]

    assert cache.reads == [True]


@pytest.mark.parametrize("commit_fails", [False, True])
def test_retry_enqueues_only_after_the_url_reset_commits(monkeypatch, commit_fails) -> None:
    runner = SimpleNamespace(enqueue_fast=Mock(return_value=True))
    state = GetUrlState(
        url_id=7, suppression_reason="retry-me", processing_consecutive_failures=2,
        last_processing_attempted_at=datetime(2026, 9, 19, tzinfo=UTC),
    )
    db = Mock()
    monkeypatch.setattr(operator, "_frontier_url_or_404", lambda *_: (
        SimpleNamespace(id=7), state, object(), object(),
    ))
    monkeypatch.setattr(operator, "latest_get_capture_id", lambda *_: None)
    payload = {"url_id": 7}
    monkeypatch.setattr(operator, "_serialize_url", lambda *_args, **_kwargs: payload)

    def commit():
        runner.enqueue_fast.assert_not_called()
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
        runner.enqueue_fast.assert_not_called()
    else:
        assert retry_frontier(7, request, db) is payload
        db.commit.assert_called_once()
        runner.enqueue_fast.assert_called_once_with(7)


def test_missing_retry_target_never_enqueues(monkeypatch) -> None:
    runner = SimpleNamespace(enqueue_fast=Mock())
    db = Mock()
    monkeypatch.setattr(operator, "_frontier_url_or_404", Mock(
        side_effect=operator.FrontierItemNotFound(7),
    ))

    with pytest.raises(HTTPException) as caught:
        retry_frontier(7, _request(frontier_runner=runner), db)

    assert caught.value.status_code == 404
    db.commit.assert_not_called()
    runner.enqueue_fast.assert_not_called()
