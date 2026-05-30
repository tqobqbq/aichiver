from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.application.frontier import FrontierRunner, RuntimeFrontierItem
from webarchiver.application.script_execution import ScriptExecutionResult, TrialBlockedResult
from webarchiver.db.models import ApexDomain, CrawlJob, FullDomain, TopicFrontierState, Url
from webarchiver.scheduler.path_heuristics import PathHeuristicHints


def test_project_frontier_page_is_runtime_projection_only() -> None:
    runner = FrontierRunner()
    item = _runtime_item()
    runner._candidate_rows_paginated = MagicMock(return_value=[])  # type: ignore[method-assign]
    runner._refresh_runtime_frontier_strategy = MagicMock()  # type: ignore[method-assign]
    runner._active_topic_scorer_version = MagicMock(return_value="topic-link-rule-v1")  # type: ignore[method-assign]
    runner._dedupe_projected_items = MagicMock(return_value=[item])  # type: ignore[method-assign]

    result = runner.project_frontier_page(MagicMock(), limit=10)

    assert result["source"] == "runtime_frontier_projection"
    assert result["items"][0]["url_id"] == 1
    assert result["limitations"] == ["runtime_projection_only"]


def test_run_next_executes_selected_runtime_projection_and_indexes_replay_capture() -> None:
    db = _Db()
    item = _runtime_item()
    runner = FrontierRunner(script_execution=MagicMock())
    runner.project_frontier = MagicMock(return_value=[item])  # type: ignore[method-assign]
    runner._ensure_active_crawl_job = MagicMock(return_value=CrawlJob(id=30, name="job", status="active"))  # type: ignore[method-assign]
    runner._ensure_runtime_frontier_state = MagicMock(return_value=item.frontier_state)  # type: ignore[method-assign]
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/tmp/script.py",
        capture_id=55,
        capture_kind="get",
        script_id=6,
        result={"saved_information_summary": {"saved_information_count": 1}},
    )

    with patch("webarchiver.application.frontier.upsert_replay_urlkey_capture_index") as replay_index:
        result = runner.run_next(db)

    assert result["profile"] == "direct-frontier-run-next-v1"
    assert result["source"] == "runtime_frontier_projection"
    assert result["status"] == "captured"
    assert result["default_run_next_source"] == "runtime_frontier_projection"
    assert db.committed is True
    replay_index.assert_called_once_with(db, capture_kind="get", capture_id=55)


def test_run_next_trial_blocked_stays_in_memory_without_blocked_url_row() -> None:
    db = _Db()
    item = _runtime_item()
    runner = FrontierRunner(script_execution=MagicMock())
    runner.project_frontier = MagicMock(return_value=[item])  # type: ignore[method-assign]
    runner._ensure_active_crawl_job = MagicMock(return_value=CrawlJob(id=30, name="job", status="active"))  # type: ignore[method-assign]
    runner._ensure_runtime_frontier_state = MagicMock(return_value=item.frontier_state)  # type: ignore[method-assign]
    runner.script_execution.execute_url.return_value = TrialBlockedResult(
        package_id=5,
        trial_run_id=9,
        url="https://example.com/page",
    )

    result = runner.run_next(db)

    assert result["status"] == "blocked_trial_quota"
    assert result["source"] == "runtime_frontier_projection"
    assert result["reason"] == "trial_quota_exhausted"
    assert item.frontier_state.crawl_status == "blocked"
    assert db.committed is True


def test_next_decision_reports_selected_runtime_projection() -> None:
    runner = FrontierRunner()
    item = _runtime_item()
    runner.project_frontier = MagicMock(side_effect=[[item], [item]])  # type: ignore[method-assign]

    result = runner.next_decision(MagicMock())

    assert result["status"] == "selected"
    assert result["selected"]["decision_rule_evidence"]["source"] == "runtime_frontier_projection"
    assert result["counts"]["eligible"] == 1


def _runtime_item() -> RuntimeFrontierItem:
    now = datetime(2026, 5, 30, 12, tzinfo=UTC)
    url = Url(
        id=1,
        original_url="https://example.com/page",
        scheme_code=2,
        method_code=1,
        full_domain_id=1,
        path="/page",
        is_deleted=False,
        consecutive_failures=0,
    )
    full_domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    apex = ApexDomain(id=1, apex_hostname="example.com", status="active", crawl_count=0, success_count=0, failure_count=0)
    state = TopicFrontierState(
        id=3,
        url_id=1,
        crawl_status="queued",
        priority_score=80,
        topic_score=70,
        uncertainty_score=20,
        discovered_at=now,
    )
    return RuntimeFrontierItem(
        frontier_id=1,
        url=url,
        full_domain=full_domain,
        apex_domain=apex,
        hints=PathHeuristicHints(
            path_class="content",
            priority_hint=80,
            revisit_hint="normal",
            suppression_hint=None,
            should_render_hint=False,
            reason_tags=("topic",),
        ),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
        topic_hit_score=70,
        topic_uncertainty_score=20,
        topic_breakdown={"topic": 70},
        frontier_state=state,
        robots_policy_evidence={"status": "allowed"},
    )


class _Db:
    def __init__(self) -> None:
        self.added: list[object] = []
        self.committed = False
        self.flushed = False

    def add(self, row) -> None:
        if getattr(row, "id", None) is None:
            row.id = len(self.added) + 1
        self.added.append(row)

    def flush(self) -> None:
        self.flushed = True

    def commit(self) -> None:
        self.committed = True

    def query(self, _model):
        return SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda _limit: SimpleNamespace(all=lambda: [])))
