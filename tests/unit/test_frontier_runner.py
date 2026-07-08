from __future__ import annotations

from collections.abc import Iterable
from unittest.mock import MagicMock, patch

from webarchiver.application import frontier_projection_service
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.frontier_types import FrontierRow, RuntimeFrontierItem
from webarchiver.application.script_execution_types import ScriptExecutionResult, TrialBlockedResult
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE
from webarchiver.candidate_discovery.pending import PENDING_TRAINING_FEATURES
from webarchiver.db.models import ApexDomain, FullDomain, Url
from webarchiver.scheduler.path_heuristics import PathHeuristicHints


def test_project_frontier_page_is_runtime_projection_only() -> None:
    runner = FrontierRunner()
    item = _runtime_item()

    with patch.object(frontier_projection_service, "project_frontier_rows", return_value=[item]), patch(
        "webarchiver.application.frontier_repository.candidate_rows_paginated", return_value=[]
    ):
        result = runner.project_frontier_page(MagicMock(), limit=10)

    assert result["source"] == "runtime_frontier_projection"
    assert result["items"][0]["url_id"] == 1
    assert result["limitations"] == ["runtime_projection_only"]


def test_runtime_frontier_queue_status_is_process_local_and_non_durable() -> None:
    FAST_LANE.clear()
    runner = FrontierRunner(runtime_queue_batch_size=10, runtime_queue_refill_threshold=3)

    status = runner.runtime_frontier_queue_status()

    assert status["profile"] == "runtime-frontier-queue-status-v1"
    assert status["source"] == "process_local_memory"
    assert status["queue_size"] == 0
    assert status["fast_lane_size"] == 0
    assert status["batch_size"] == 10
    assert status["refill_threshold"] == 3
    assert status["durable"] is False


def test_next_runtime_frontier_item_refills_memory_queue_and_returns_current_session_item() -> None:
    FAST_LANE.clear()
    db = MagicMock()
    item1 = _runtime_item(frontier_id=1, topic_score=70)
    item2 = _runtime_item(frontier_id=2, topic_score=90)
    runner = FrontierRunner(runtime_queue_batch_size=2, runtime_queue_refill_threshold=0)
    runner._runtime_queue_load_rows = MagicMock(return_value=[_frontier_row(item1), _frontier_row(item2)])  # type: ignore[method-assign]
    runner._project_frontier_rows = MagicMock(return_value=[item2, item1])  # type: ignore[method-assign]
    runner.get_frontier_item = MagicMock(return_value=item2)  # type: ignore[method-assign]

    selected, report = runner.next_runtime_frontier_item(db)

    assert selected is item2
    assert report["status"] == "selected"
    assert report["selected_source"] == "heap"
    assert report["source"] == "process_local_memory"
    assert report["durable"] is False
    assert runner.runtime_frontier_queue_status()["queue_size"] == 1
    runner._runtime_queue_load_rows.assert_called_once()


def test_fast_lane_id_is_selected_before_heap_and_rechecked() -> None:
    FAST_LANE.clear()
    db = MagicMock()
    item = _runtime_item(frontier_id=42)
    runner = FrontierRunner(runtime_queue_batch_size=2, runtime_queue_refill_threshold=0)
    runner._runtime_queue_load_rows = MagicMock(return_value=[])  # type: ignore[method-assign]
    runner._project_frontier_rows = MagicMock(return_value=[])  # type: ignore[method-assign]
    runner.get_frontier_item = MagicMock(return_value=item)  # type: ignore[method-assign]
    FAST_LANE.push(42)

    selected, report = runner.next_runtime_frontier_item(db)

    assert selected is item
    assert report["selected_source"] == "fast_lane"
    assert FAST_LANE.size() == 0
    # the re-projection recheck ran for the fast-lane id
    runner.get_frontier_item.assert_called_once_with(db, 42)


def test_fast_lane_stale_id_is_skipped_not_executed() -> None:
    FAST_LANE.clear()
    db = MagicMock()
    runner = FrontierRunner(runtime_queue_batch_size=2, runtime_queue_refill_threshold=0)
    runner._runtime_queue_load_rows = MagicMock(return_value=[])  # type: ignore[method-assign]
    runner._project_frontier_rows = MagicMock(return_value=[])  # type: ignore[method-assign]
    runner.get_frontier_item = MagicMock(return_value=None)  # type: ignore[method-assign]
    FAST_LANE.push(42)

    selected, report = runner.next_runtime_frontier_item(db)

    assert selected is None
    assert report["status"] == "empty"
    assert report["skipped_stale_ids"] == [42]


def test_run_next_executes_selected_runtime_queue_item_and_indexes_replay_capture() -> None:
    db = _Db()
    item = _runtime_item()
    runner = FrontierRunner(script_execution=MagicMock())
    queue_report = {"profile": "runtime-frontier-queue-selection-v1", "durable": False}
    runner.next_runtime_frontier_item = MagicMock(return_value=(item, queue_report))  # type: ignore[method-assign]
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
    assert item.url.state == "fetched"
    assert item.url.last_capture_id == 55
    assert db.committed is True
    replay_index.assert_called_once_with(db, capture_kind="get", capture_id=55)


def test_run_next_trains_only_on_pending_hit_with_html_page_score() -> None:
    db = _Db()
    item = _runtime_item(frontier_id=777)
    runner = FrontierRunner(script_execution=MagicMock())
    runner.next_runtime_frontier_item = MagicMock(  # type: ignore[method-assign]
        return_value=(item, {"profile": "runtime-frontier-queue-selection-v1", "durable": False})
    )
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/tmp/script.py",
        capture_id=56,
        capture_kind="get",
        script_id=6,
        result={"page_topic_score": 85, "content_type": "text/html"},
    )
    PENDING_TRAINING_FEATURES.put(item.url.id, apex_domain_id=item.apex_domain.id, x=(101,))

    with patch("webarchiver.application.frontier.upsert_replay_urlkey_capture_index"):
        result = runner.run_next(db)

    assert result["candidate_learning"]["trained"] is True
    assert result["candidate_learning"]["reward"] == 1.0
    assert result["candidate_learning"]["page_topic_score"] == 85
    assert PENDING_TRAINING_FEATURES.pop(item.url.id) is None


def test_run_next_does_not_train_without_page_topic_score() -> None:
    db = _Db()
    item = _runtime_item(frontier_id=778)
    runner = FrontierRunner(script_execution=MagicMock())
    runner.next_runtime_frontier_item = MagicMock(  # type: ignore[method-assign]
        return_value=(item, {"profile": "runtime-frontier-queue-selection-v1", "durable": False})
    )
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/tmp/script.py",
        capture_id=57,
        capture_kind="get",
        script_id=6,
        result={"content_type": "image/png"},
    )
    PENDING_TRAINING_FEATURES.put(item.url.id, apex_domain_id=item.apex_domain.id, x=(102,))

    with patch("webarchiver.application.frontier.upsert_replay_urlkey_capture_index"):
        result = runner.run_next(db)

    assert "candidate_learning" not in result
    # the pending feature was consumed and dropped, never trained
    assert PENDING_TRAINING_FEATURES.pop(item.url.id) is None


def test_run_next_does_not_train_when_scored_payload_is_not_html() -> None:
    db = _Db()
    item = _runtime_item(frontier_id=780)
    runner = FrontierRunner(script_execution=MagicMock())
    runner.next_runtime_frontier_item = MagicMock(  # type: ignore[method-assign]
        return_value=(item, {"profile": "runtime-frontier-queue-selection-v1", "durable": False})
    )
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/tmp/script.py",
        capture_id=58,
        capture_kind="get",
        script_id=6,
        result={"page_topic_score": 85, "content_type": "application/pdf"},
    )
    PENDING_TRAINING_FEATURES.put(item.url.id, apex_domain_id=item.apex_domain.id, x=(103,))

    with patch("webarchiver.application.frontier.upsert_replay_urlkey_capture_index"):
        result = runner.run_next(db)

    # a score alone must not train: the content-type gate defends against
    # custom scripts that emit page_topic_score for non-HTML output
    assert "candidate_learning" not in result
    assert PENDING_TRAINING_FEATURES.pop(item.url.id) is None


def test_run_next_does_not_train_when_scored_payload_lacks_content_type() -> None:
    db = _Db()
    item = _runtime_item(frontier_id=781)
    runner = FrontierRunner(script_execution=MagicMock())
    runner.next_runtime_frontier_item = MagicMock(  # type: ignore[method-assign]
        return_value=(item, {"profile": "runtime-frontier-queue-selection-v1", "durable": False})
    )
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/tmp/script.py",
        capture_id=59,
        capture_kind="get",
        script_id=6,
        result={"page_topic_score": 85},
    )
    PENDING_TRAINING_FEATURES.put(item.url.id, apex_domain_id=item.apex_domain.id, x=(104,))

    with patch("webarchiver.application.frontier.upsert_replay_urlkey_capture_index"):
        result = runner.run_next(db)

    # the gate is hard: training requires an explicitly HTML content_type,
    # so a script that omits it cannot train either
    assert "candidate_learning" not in result
    assert PENDING_TRAINING_FEATURES.pop(item.url.id) is None


def test_run_next_failure_marks_url_failed_and_discards_pending() -> None:
    db = _Db()
    item = _runtime_item(frontier_id=779)
    runner = FrontierRunner(script_execution=MagicMock())
    runner.next_runtime_frontier_item = MagicMock(  # type: ignore[method-assign]
        return_value=(item, {"profile": "runtime-frontier-queue-selection-v1", "durable": False})
    )
    runner.script_execution.execute_url.side_effect = RuntimeError("boom")
    PENDING_TRAINING_FEATURES.put(item.url.id, apex_domain_id=item.apex_domain.id, x=(103,))

    result = runner.run_next(db)

    assert result["status"] == "failed"
    assert item.url.state == "failed"
    assert item.url.consecutive_failures == 1
    assert PENDING_TRAINING_FEATURES.pop(item.url.id) is None
    assert db.committed is True


def test_run_next_trial_blocked_stays_in_memory_without_blocked_url_row() -> None:
    db = _Db()
    item = _runtime_item()
    runner = FrontierRunner(script_execution=MagicMock())
    runner.next_runtime_frontier_item = MagicMock(  # type: ignore[method-assign]
        return_value=(item, {"profile": "runtime-frontier-queue-selection-v1", "durable": False})
    )
    runner.script_execution.execute_url.return_value = TrialBlockedResult(
        package_id=5,
        trial_run_id=9,
        url="https://example.com/page",
    )

    result = runner.run_next(db)

    assert result["status"] == "blocked_trial_quota"
    assert result["source"] == "runtime_frontier_queue"
    assert result["error_kind"] == "quota_exhausted"
    assert result["reason"] == "trial_quota_exhausted"
    assert result["next_action"] == "retry_later"
    assert item.url.state == "queued"
    assert item.url.suppression_reason is None
    assert db.committed is True


def test_next_decision_reports_selected_runtime_projection() -> None:
    runner = FrontierRunner()
    item = _runtime_item()
    runner.project_frontier = MagicMock(side_effect=[[item], [item]])  # type: ignore[method-assign]

    result = runner.next_decision(MagicMock())

    assert result["status"] == "selected"
    assert result["selected"]["url_id"] == 1
    assert result["counts"]["eligible"] == 1


def _runtime_item(*, frontier_id: int = 1, topic_score: int = 70) -> RuntimeFrontierItem:
    url = Url(
        id=frontier_id,
        original_url=f"https://example.com/page-{frontier_id}",
        scheme_code=2,
        method_code=1,
        full_domain_id=1,
        path="/page",
        is_deleted=False,
        state="queued",
        score=80,
        topic_score=topic_score,
        uncertainty=20,
        consecutive_failures=0,
    )
    full_domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    apex = ApexDomain(id=1, apex_hostname="example.com", status="active", crawl_count=0, success_count=0, failure_count=0)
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
        topic_hit_score=topic_score,
        topic_uncertainty_score=20,
    )


def _frontier_row(item: RuntimeFrontierItem) -> FrontierRow:
    return FrontierRow(url=item.url, full_domain=item.full_domain, apex_domain=item.apex_domain)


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
