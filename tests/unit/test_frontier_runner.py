from __future__ import annotations

from datetime import UTC, datetime
from collections.abc import Iterable
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.application.frontier import FrontierRunner, RuntimeFrontierItem
from webarchiver.application.script_execution import ScriptExecutionResult, TrialBlockedResult
from webarchiver.candidate_discovery.pending import PENDING_PROBES
from webarchiver.db.models import ApexDomain, FullDomain, TopicFrontierState, Url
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


def test_runtime_frontier_queue_status_is_process_local_and_non_durable() -> None:
    runner = FrontierRunner(runtime_queue_batch_size=10, runtime_queue_refill_threshold=3)

    status = runner.runtime_frontier_queue_status()

    assert status["profile"] == "runtime-frontier-queue-status-v1"
    assert status["source"] == "process_local_memory"
    assert status["queue_size"] == 0
    assert status["batch_size"] == 10
    assert status["refill_threshold"] == 3
    assert status["durable"] is False


def test_next_runtime_frontier_item_refills_memory_queue_and_returns_current_session_item() -> None:
    db = MagicMock()
    item1 = _runtime_item(frontier_id=1, topic_score=70)
    item2 = _runtime_item(frontier_id=2, topic_score=90)
    runner = FrontierRunner(runtime_queue_batch_size=2, runtime_queue_refill_threshold=0)
    runner._candidate_rows_paginated = MagicMock(return_value=[_frontier_row(item1), _frontier_row(item2)])  # type: ignore[method-assign]
    runner._project_frontier_rows = MagicMock(return_value=[item2, item1])  # type: ignore[method-assign]
    runner.get_frontier_item = MagicMock(return_value=item2)  # type: ignore[method-assign]
    runner._runtime_frontier_audit_snapshot = MagicMock(return_value=[item2, item1])  # type: ignore[method-assign]

    selected, projected, report = runner.next_runtime_frontier_item(db)

    assert selected is item2
    assert projected == [item2, item1]
    assert report["status"] == "selected"
    assert report["source"] == "process_local_memory"
    assert report["durable"] is False
    assert runner.runtime_frontier_queue_status()["queue_size"] == 1
    runner._candidate_rows_paginated.assert_called_once()


def test_run_next_executes_selected_runtime_queue_item_and_indexes_replay_capture() -> None:
    db = _Db()
    item = _runtime_item()
    runner = FrontierRunner(script_execution=MagicMock())
    queue_report = {"profile": "runtime-frontier-queue-selection-v1", "durable": False}
    runner.next_runtime_frontier_item = MagicMock(return_value=(item, [item], queue_report))  # type: ignore[method-assign]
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

    assert result["profile"] == "runtime-frontier-queue-run-next-v1"
    assert result["source"] == "runtime_frontier_queue"
    assert result["status"] == "captured"
    assert result["default_run_next_source"] == "runtime_frontier_queue"
    assert result["runtime_frontier_queue"] is queue_report
    assert result["frontier_decision_audit"]["decision_kind"] == "runtime_queue_run_next"
    assert db.committed is True
    replay_index.assert_called_once_with(db, capture_kind="get", capture_id=55)


def test_run_next_trains_pending_probe_and_removes_feature_snapshot() -> None:
    db = _Db()
    item = _runtime_item(frontier_id=777)
    runner = FrontierRunner(script_execution=MagicMock())
    runner.next_runtime_frontier_item = MagicMock(  # type: ignore[method-assign]
        return_value=(item, [item], {"profile": "runtime-frontier-queue-selection-v1", "durable": False})
    )
    runner._ensure_runtime_frontier_state = MagicMock(return_value=item.frontier_state)  # type: ignore[method-assign]
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/tmp/script.py",
        capture_id=56,
        capture_kind="get",
        script_id=6,
        result={
            "saved_information_summary": {"saved_information_count": 1},
            "capture_result_summary": {"discovered_count": 5},
        },
    )
    PENDING_PROBES.put(item.url.id, apex_domain_id=item.apex_domain.id, x={101: 1.0})

    with patch("webarchiver.application.frontier.upsert_replay_urlkey_capture_index"):
        result = runner.run_next(db)

    assert result["candidate_learning"]["trained"] is True
    assert result["candidate_learning"]["reward"] > 0
    assert PENDING_PROBES.pop(item.url.id) is None


def test_run_next_trial_blocked_stays_in_memory_without_blocked_url_row() -> None:
    db = _Db()
    item = _runtime_item()
    runner = FrontierRunner(script_execution=MagicMock())
    runner.next_runtime_frontier_item = MagicMock(  # type: ignore[method-assign]
        return_value=(item, [item], {"profile": "runtime-frontier-queue-selection-v1", "durable": False})
    )
    runner._ensure_runtime_frontier_state = MagicMock(return_value=item.frontier_state)  # type: ignore[method-assign]
    runner.script_execution.execute_url.return_value = TrialBlockedResult(
        package_id=5,
        trial_run_id=9,
        url="https://example.com/page",
    )

    result = runner.run_next(db)

    assert result["status"] == "blocked_trial_quota"
    assert result["source"] == "runtime_frontier_queue"
    assert result["reason"] == "trial_quota_exhausted"
    assert item.frontier_state.crawl_status == "queued"
    assert item.frontier_state.suppression_reason is None
    assert db.committed is True


def test_next_decision_reports_selected_runtime_projection() -> None:
    runner = FrontierRunner()
    item = _runtime_item()
    runner.project_frontier = MagicMock(side_effect=[[item], [item]])  # type: ignore[method-assign]

    result = runner.next_decision(MagicMock())

    assert result["status"] == "selected"
    assert result["selected"]["decision_rule_evidence"]["source"] == "runtime_frontier_projection"
    assert result["counts"]["eligible"] == 1


def _runtime_item(*, frontier_id: int = 1, topic_score: int = 70) -> RuntimeFrontierItem:
    now = datetime(2026, 5, 30, 12, tzinfo=UTC)
    url = Url(
        id=frontier_id,
        original_url=f"https://example.com/page-{frontier_id}",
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
        url_id=frontier_id,
        crawl_status="queued",
        priority_score=80,
        topic_score=topic_score,
        uncertainty_score=20,
        discovered_at=now,
    )
    return RuntimeFrontierItem(
        frontier_id=frontier_id,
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
        topic_hit_score=topic_score,
        topic_uncertainty_score=20,
        topic_breakdown={"topic": 70},
        frontier_state=state,
        robots_policy_evidence={"status": "allowed"},
    )


def _frontier_row(item: RuntimeFrontierItem) -> tuple[Url, FullDomain, ApexDomain, TopicFrontierState | None]:
    return item.url, item.full_domain, item.apex_domain, item.frontier_state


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
        return _Query([])


class _Query:
    def __init__(self, rows: Iterable[object]) -> None:
        self._rows = list(rows)

    def join(self, *_args, **_kwargs):
        return self

    def outerjoin(self, *_args, **_kwargs):
        return self

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def limit(self, _limit):
        return self

    def all(self):
        return list(self._rows)
