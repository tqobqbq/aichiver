from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_frontier import (
    diagnose_frontier,
    frontier_page,
    frontier_summary,
    frontier_url_seen_filter_key,
    list_frontier,
    runtime_frontier_queue,
    run_next_frontier,
)


def test_list_frontier_returns_runtime_projection_items() -> None:
    db = object()
    projected = _projected_item(frontier_id=3, status="queued")

    with patch("webarchiver.api.routes_frontier.service.frontier_runner.project_frontier", return_value=[projected]) as method:
        result = list_frontier(db=db)

    assert result["items"][0]["id"] == 3
    assert result["items"][0]["status"] == "queued"
    assert result["items"][0]["next_eligible_at"] is None
    method.assert_called_once_with(db, limit=500, include_suppressed=False)


def test_frontier_summary_counts_runtime_projection_statuses() -> None:
    db = object()
    items = [
        _projected_item(frontier_id=1, status="queued"),
        _projected_item(frontier_id=2, status="blocked"),
        _projected_item(frontier_id=3, status="suppressed", suppression_hint="asset"),
    ]

    with patch("webarchiver.api.routes_frontier.service.frontier_runner.project_frontier", return_value=items):
        result = frontier_summary(db=db)

    assert result["total_count"] == 3
    assert result["eligible_count"] == 1
    assert result["blocked_count"] == 1
    assert result["suppressed_count"] == 1


def test_frontier_page_delegates_to_projection_page() -> None:
    db = object()
    expected = {"profile": "projection-frontier-page-v1", "source": "runtime_frontier_projection", "items": []}

    with patch("webarchiver.api.routes_frontier.service.frontier_runner.project_frontier_page", return_value=expected) as method:
        result = frontier_page(db=db, after_url_id=20, limit=2, include_suppressed=True)

    assert result is expected
    method.assert_called_once_with(db, after_url_id=20, limit=2, include_suppressed=True)


def test_run_next_frontier_delegates_to_direct_runtime_runner() -> None:
    db = object()
    expected = {"profile": "runtime-frontier-queue-run-next-v1", "source": "runtime_frontier_queue"}

    with patch("webarchiver.api.routes_frontier.service.run_next_frontier", return_value=expected) as method:
        result = run_next_frontier({"crawl_job_id": 12}, db=db)

    assert result is expected
    method.assert_called_once_with(db, proxy_id=None, crawl_job_id=12)


def test_runtime_frontier_queue_reports_process_local_status() -> None:
    expected = {"profile": "runtime-frontier-queue-status-v1", "durable": False}

    with patch("webarchiver.api.routes_frontier.service.frontier_runner.runtime_frontier_queue_status", return_value=expected) as method:
        result = runtime_frontier_queue()

    assert result is expected
    method.assert_called_once_with()


def test_diagnose_frontier_returns_runtime_item_details() -> None:
    db = object()
    item = _projected_item(frontier_id=8, status="queued")

    with patch("webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item", return_value=item):
        result = diagnose_frontier(8, db=db)

    assert result["frontier_id"] == 8
    assert result["domain"] == {
        "apex_hostname": "example.com",
        "success_count": 2,
        "failure_count": 1,
        "crawl_count": 3,
    }
    assert result["item"]["next_eligible_at"] is None


def test_seen_filter_key_uses_canonical_hash_without_raw_url_store() -> None:
    result = frontier_url_seen_filter_key("https://Example.com/a?utm_source=x", shard_count=16)

    assert result["source"] == "scheduler.url_identity.frontier_url_seen_filter_key"
    assert result["raw_url_persisted"] is False
    assert result["shard_count"] == 16


def _projected_item(*, frontier_id: int, status: str, suppression_hint: str | None = None):
    return SimpleNamespace(
        frontier_id=frontier_id,
        url=SimpleNamespace(id=frontier_id, original_url="https://example.com/page"),
        full_domain=SimpleNamespace(id=6, subdomain="www"),
        apex_domain=SimpleNamespace(apex_hostname="example.com", success_count=2, failure_count=1, crawl_count=3),
        hints=SimpleNamespace(
            priority_hint=50,
            should_render_hint=False,
            reason_tags=("topic",),
            suppression_hint=suppression_hint,
        ),
        status=status,
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
        topic_hit_score=71,
        topic_uncertainty_score=22,
        topic_breakdown={"anchor_match": 40},
        frontier_state=SimpleNamespace(
            last_selected_at=datetime(2026, 5, 30, 12, tzinfo=UTC),
            selected_count=1,
            success_count=0,
            failure_count=0,
        ),
    )
