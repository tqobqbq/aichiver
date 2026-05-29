from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker

from webarchiver.application.frontier_evidence import FrontierClaimMarker, FrontierDecisionEvidence
from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import (
    ApexDomain,
    BranchYieldMetric,
    CaptureSearchDocument,
    CrawlJob,
    FrontierAttempt,
    FrontierLearningEvent,
    FrontierReadyQueue,
    FrontierResultCommit,
    FrontierStrategyVersion,
    FrontierWorkerLease,
    FullDomain,
    HostBudgetState,
    TopicFrontierState,
    TopicPageLabelRecord,
    TopicScorerVersion,
    Url,
)
from webarchiver.application.frontier import FrontierClaimUpdate
from webarchiver.application.frontier import FrontierRunner, RuntimeFrontierItem, _DOMAIN_QUOTA_WINDOW
from webarchiver.application import frontier_projection_policy
from webarchiver.application import frontier_ready_queue_ordering
from webarchiver.frontier_strategy import frontier_strategy_descriptor_from_json
from webarchiver.application.script_execution import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION


@dataclass(frozen=True)
class _FixedClaimToken:
    token: str
    token_hash: str
    token_hash_prefix: str


def _fixed_claim_token(token: str = "frontier-test-token") -> _FixedClaimToken:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return _FixedClaimToken(token=token, token_hash=token_hash, token_hash_prefix=token_hash[:16])


def _query_with_rows(rows):
    query_mock = Mock()
    query_mock.join.return_value = query_mock
    query_mock.outerjoin.return_value = query_mock
    query_mock.filter.return_value = query_mock
    query_mock.order_by.return_value = query_mock
    query_mock.limit.return_value = query_mock
    query_mock.with_for_update.return_value = query_mock
    query_mock.all.return_value = rows
    return query_mock


def _branch_yield_query_with_rows(rows):
    query_mock = _query_with_rows(rows)

    def filter_rows(*criteria):
        matched = list(rows)
        for criterion in criteria:
            right = getattr(criterion, "right", None)
            value = getattr(right, "value", None)
            left = str(getattr(criterion, "left", ""))
            if "scope_type" in left:
                matched = [row for row in matched if row.scope_type == value]
            if "scorer_version" in left:
                matched = [row for row in matched if row.scorer_version == value]
        return _branch_yield_query_with_rows(matched)

    query_mock.filter.side_effect = filter_rows
    return query_mock


def _compiled_order_by_fragments(query_mock: Mock) -> list[str]:
    assert query_mock.order_by.call_args is not None
    return [
        str(expr.compile(dialect=postgresql.dialect())).lower()
        for expr in query_mock.order_by.call_args.args
    ]


def _hints(
    *,
    priority: int,
    should_render: bool,
    suppression: str | None = None,
    reason_tags: tuple[str, ...] = ("content",),
    revisit_hint: str = "normal",
    path_class: str = "content",
):
    return SimpleNamespace(
        path_class=path_class,
        priority_hint=priority,
        revisit_hint=revisit_hint,
        should_render_hint=should_render,
        suppression_hint=suppression,
        reason_tags=reason_tags,
    )


def _decision_rule_evidence(
    *,
    final_decision: str,
    status: str,
    status_decision: str,
    eligible_by_domain: bool = True,
    suppression_hint: str | None = None,
    reason_tags: list[str] | None = None,
    next_eligible_at: str | None = None,
) -> dict[str, object]:
    return {
        "profile": "heritrix-inspired-frontier-decision-rule-evidence-v1",
        "source": "runtime_frontier_projection",
        "final_decision": final_decision,
        "rules": [
            {"rule": "status", "decision": status_decision, "evidence": {"status": status}},
            {
                "rule": "domain_eligibility",
                "decision": "passed" if eligible_by_domain else "blocked",
                "evidence": {"eligible_by_domain": eligible_by_domain},
            },
            {
                "rule": "suppression",
                "decision": "passed" if suppression_hint is None else "suppressed",
                "evidence": {"suppression_hint": suppression_hint, "reason_tags": reason_tags or []},
            },
            {
                "rule": "time",
                "decision": "passed" if next_eligible_at is None else "waiting",
                "evidence": {"next_eligible_at": next_eligible_at},
            },
        ],
    }


def _runner_with_hints(hints):
    return FrontierRunner(evaluate_path_heuristics_fn=Mock(return_value=hints))


def _url(*, url_id: int, original_url: str, path: str, consecutive_failures: int = 0, last_attempted_at=None, last_success_at=None, last_capture_id=None, last_http_status=None, last_error_kind=None):
    return Url(
        id=url_id,
        full_domain_id=1,
        scheme_code=1,
        method_code=1,
        path=path,
        original_url=original_url,
        last_attempted_at=last_attempted_at,
        last_success_at=last_success_at,
        last_capture_id=last_capture_id,
        last_http_status=last_http_status,
        last_error_kind=last_error_kind,
        consecutive_failures=consecutive_failures,
    )


def _added_instance(db, model):
    for call in db.add.call_args_list:
        value = call.args[0]
        if isinstance(value, model):
            return value
    raise AssertionError(f"expected {model.__name__} to be added")


def _decision_evidence_from_result(result: dict[str, object], *, attempt_id: int | None = None) -> FrontierDecisionEvidence:
    payload = result.get("frontier_decision_audit")
    assert isinstance(payload, dict)
    return FrontierDecisionEvidence(
        id=attempt_id,
        decision_kind=payload.get("decision_kind") if isinstance(payload.get("decision_kind"), str) else None,
        status=payload.get("status") if isinstance(payload.get("status"), str) else None,
        reason=payload.get("reason") if isinstance(payload.get("reason"), str) else None,
        selected_url_id=payload.get("selected_url_id") if isinstance(payload.get("selected_url_id"), int) else None,
        selected_url=payload.get("selected_url") if isinstance(payload.get("selected_url"), str) else None,
        selected_status=payload.get("selected_status") if isinstance(payload.get("selected_status"), str) else None,
        decision_json=payload.get("decision_json") if isinstance(payload.get("decision_json"), dict) else {},
        counts_json=payload.get("counts_json") if isinstance(payload.get("counts_json"), dict) else {},
        result_json=payload.get("result_json") if isinstance(payload.get("result_json"), dict) else result,
    )


def _attempt_decision_evidence(db) -> FrontierDecisionEvidence:
    attempt = _added_instance(db, FrontierAttempt)
    return _decision_evidence_from_result(attempt.result_json, attempt_id=attempt.id)


def _decision_payload_from_evidence(audit: FrontierDecisionEvidence) -> dict[str, object]:
    return {
        "profile": "frontier-attempt-embedded-decision-audit-v1",
        "source": "frontier_attempts.result_json",
        "decision_kind": audit.decision_kind,
        "status": audit.status,
        "reason": audit.reason,
        "selected_url_id": audit.selected_url_id,
        "selected_url": audit.selected_url,
        "selected_status": audit.selected_status,
        "decision_json": dict(audit.decision_json or {}),
        "counts_json": dict(audit.counts_json or {}),
        "result_json": dict(audit.result_json or {}),
    }


def _attempts_with_decision_evidence(
    attempts: list[FrontierAttempt],
    audits: list[FrontierDecisionEvidence],
) -> list[FrontierAttempt]:
    used_ids = {attempt.id for attempt in attempts if isinstance(attempt.id, int)}
    next_id = max(used_ids or {0}) + 1
    for index, audit in enumerate(audits):
        if index < len(attempts):
            attempt = attempts[index]
        else:
            audit_id = audit.id if isinstance(audit.id, int) and audit.id not in used_ids else None
            attempt_id = audit_id if audit_id is not None else next_id
            used_ids.add(attempt_id)
            next_id = max(next_id, attempt_id + 1)
            attempt = FrontierAttempt(
                id=attempt_id,
                crawl_job_id=1,
                url_id=audit.selected_url_id or attempt_id,
                status=audit.status or "captured",
                selected_priority=0,
                selected_topic_score=0,
                selected_uncertainty_score=0,
                host_budget_snapshot_json={"eligible_by_domain": True},
                result_json=dict(audit.result_json or {}),
            )
            attempts.append(attempt)
        result_json = dict(attempt.result_json or {})
        result_json["frontier_decision_audit"] = _decision_payload_from_evidence(audit)
        attempt.result_json = result_json
    return attempts


def _claim_from_ready_row(ready: FrontierReadyQueue) -> dict[str, object]:
    row_key_json = ready.row_key_json if isinstance(ready.row_key_json, dict) else {}
    claim = row_key_json.get("claim")
    assert isinstance(claim, dict)
    return claim


def _run_next_from_ready_row(ready: FrontierReadyQueue) -> dict[str, object]:
    row_key_json = ready.row_key_json if isinstance(ready.row_key_json, dict) else {}
    run_next = row_key_json.get("run_next")
    assert isinstance(run_next, dict)
    return run_next


def _assert_no_frontier_attempt_evidence_written(db) -> None:
    assert not any(isinstance(call.args[0], FrontierAttempt) for call in db.add.call_args_list)
    assert not any(isinstance(call.args[0], FrontierDecisionEvidence) for call in db.add.call_args_list)


def _claimed_ready_row(
    *,
    lease_id: int,
    url_id: int,
    status: str,
    claimed_at: datetime | None,
    expires_at: datetime,
    attempt_id: int | None = None,
    renewal: dict[str, object] | None = None,
) -> FrontierReadyQueue:
    claim: dict[str, object] = {
        "status": status,
        "claim_marker_id": lease_id,
        "claim_expires_at": expires_at.isoformat(),
    }
    if claimed_at is not None:
        claim["claimed_at"] = claimed_at.isoformat()
    if attempt_id is not None:
        claim["frontier_attempt_id"] = attempt_id
    if renewal is not None:
        claim["claim_renewal"] = renewal
    return FrontierReadyQueue(
        id=lease_id,
        url_id=url_id,
        crawl_status="claimed",
        row_key_json={"claim": claim},
    )


def test_run_next_uses_frontier_ready_queue_before_projection() -> None:
    runner = FrontierRunner()
    db = Mock()
    ready_result = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
        "status": "captured",
        "default_run_next_source": "frontier_ready_queue",
    }
    runner.run_next_from_frontier_ready_queue = Mock(return_value=ready_result)  # type: ignore[method-assign]
    runner.project_frontier = Mock(side_effect=AssertionError("projection should not be called"))  # type: ignore[method-assign]

    assert runner.run_next(db, crawl_job_id=30) == ready_result
    runner.run_next_from_frontier_ready_queue.assert_called_once_with(db, crawl_job_id=30)


def test_run_next_forwards_worker_lease_claim_fields_to_ready_queue_path() -> None:
    runner = FrontierRunner()
    db = Mock()
    ready_result = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
        "status": "captured",
        "default_run_next_source": "frontier_ready_queue",
    }
    runner.run_next_from_frontier_ready_queue = Mock(return_value=ready_result)  # type: ignore[method-assign]
    runner.project_frontier = Mock(side_effect=AssertionError("projection should not be called"))  # type: ignore[method-assign]

    assert (
        runner.run_next(
            db,
            crawl_job_id=30,
            worker_id="worker-a",
            worker_lease_generation=4,
        )
        == ready_result
    )
    runner.run_next_from_frontier_ready_queue.assert_called_once_with(
        db,
        crawl_job_id=30,
        worker_id="worker-a",
        worker_lease_generation=4,
    )


def test_run_next_requires_worker_lease_fields_when_ready_queue_worker_lease_policy_is_required() -> None:
    runner = FrontierRunner(require_ready_queue_worker_lease=True)
    db = Mock()
    runner.run_next_from_frontier_ready_queue = Mock(side_effect=AssertionError("claim should fail before db access"))  # type: ignore[method-assign]

    with pytest.raises(ValueError, match="worker_id and worker_lease_generation are required"):
        runner.run_next(db)

    runner.run_next_from_frontier_ready_queue.assert_not_called()


def test_run_next_can_opt_into_projection_fallback_after_ready_queue_sync() -> None:
    runner = FrontierRunner(allow_runtime_projection_fallback=True)
    db = Mock()
    fallback_result = {"status": "captured", "default_run_next_source": "runtime_projection_fallback"}
    runner.run_next_from_frontier_ready_queue = Mock(return_value=None)  # type: ignore[method-assign]
    runner.sync_frontier_ready_queue = Mock(return_value={"synced_count": 0})  # type: ignore[method-assign]
    runner._run_next_from_projection_fallback = Mock(return_value=fallback_result)  # type: ignore[attr-defined]

    assert runner.run_next(db, crawl_job_id=30) == fallback_result
    runner.sync_frontier_ready_queue.assert_called_once_with(db, limit=100)
    runner._run_next_from_projection_fallback.assert_called_once_with(db, crawl_job_id=30)


def test_run_next_disables_runtime_projection_fallback_by_default_after_ready_queue_sync() -> None:
    runner = FrontierRunner()
    db = Mock()
    runner.run_next_from_frontier_ready_queue = Mock(return_value=None)  # type: ignore[method-assign]
    runner.sync_frontier_ready_queue = Mock(return_value={"synced_count": 0})  # type: ignore[method-assign]
    runner._run_next_from_projection_fallback = Mock(side_effect=AssertionError("projection fallback disabled"))  # type: ignore[attr-defined]

    result = runner.run_next(db, crawl_job_id=30)

    assert result is None
    assert runner.run_next_from_frontier_ready_queue.call_args_list == [
        call(db, crawl_job_id=30),
        call(db, crawl_job_id=30),
    ]
    runner.sync_frontier_ready_queue.assert_called_once_with(db, limit=100)
    runner._run_next_from_projection_fallback.assert_not_called()


def test_frontier_runner_rejects_invalid_runtime_projection_fallback_flag() -> None:
    with pytest.raises(ValueError, match="allow_runtime_projection_fallback must be a boolean"):
        FrontierRunner(allow_runtime_projection_fallback="false")  # type: ignore[arg-type]


def test_run_next_with_worker_lease_fields_does_not_use_unbound_projection_fallback() -> None:
    runner = FrontierRunner()
    db = Mock()
    runner.run_next_from_frontier_ready_queue = Mock(return_value=None)  # type: ignore[method-assign]
    runner.sync_frontier_ready_queue = Mock(return_value={"synced_count": 0})  # type: ignore[method-assign]
    runner._run_next_from_projection_fallback = Mock(side_effect=AssertionError("projection fallback is not worker-bound"))  # type: ignore[attr-defined]

    result = runner.run_next(db, worker_id="worker-a", worker_lease_generation=4)

    assert result is None
    assert runner.run_next_from_frontier_ready_queue.call_args_list == [
        call(db, worker_id="worker-a", worker_lease_generation=4),
        call(db, worker_id="worker-a", worker_lease_generation=4),
    ]
    runner.sync_frontier_ready_queue.assert_called_once_with(db, limit=100)
    runner._run_next_from_projection_fallback.assert_not_called()


def test_run_next_marks_projection_fallback_result_source() -> None:
    runner = FrontierRunner(allow_runtime_projection_fallback=True)
    db = Mock()
    runner.run_next_from_frontier_ready_queue = Mock(return_value=None)  # type: ignore[method-assign]
    runner.sync_frontier_ready_queue = Mock(return_value={"synced_count": 0})  # type: ignore[method-assign]
    runner._run_next_from_projection_fallback = Mock(return_value={"status": "captured"})  # type: ignore[attr-defined]

    result = runner.run_next(db)

    assert result == {"status": "captured", "default_run_next_source": "runtime_projection_fallback"}


def test_run_next_returns_none_when_no_urls_exist() -> None:
    runner = FrontierRunner()
    db = Mock()
    db.query.return_value = _query_with_rows([])

    assert runner._run_next_from_projection_fallback(db) is None


def test_run_next_selects_new_url_without_latest_state() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    with (
        patch("webarchiver.application.frontier.upsert_replay_urlkey_capture_index") as mock_replay_index,
        patch("webarchiver.application.frontier.upsert_capture_payload_digest_index") as mock_payload_index,
    ):
        result = runner._run_next_from_projection_fallback(db)

    assert result["capture_id"] == 42
    mock_replay_index.assert_called_once_with(db, capture_kind="get", capture_id=42)
    mock_payload_index.assert_called_once_with(db, capture_kind="get", capture_id=42)
    assert runner.script_execution.execute_url.call_args.kwargs["url"] == "https://example.com/test"
    assert url.last_attempted_at is not None
    assert url.last_success_at is not None
    assert url.last_capture_id == 42


def test_run_next_records_success_decision_audit() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    result = runner._run_next_from_projection_fallback(db)

    audit = _attempt_decision_evidence(db)
    assert isinstance(audit, FrontierDecisionEvidence)
    assert audit.decision_kind == "run_next"
    assert audit.status == "captured"
    assert audit.reason == "selected"
    assert audit.selected_url_id == 1
    assert audit.selected_url == "https://example.com/test"
    assert audit.selected_status == "queued"
    assert audit.counts_json == {"total": 1, "eligible": 1, "blocked": 0, "suppressed": 0}
    assert audit.decision_json["selected"]["frontier_id"] == 1
    assert audit.decision_json["action_probability"] == 1.0
    assert audit.decision_json["selection_probability"] == 1.0
    assert audit.decision_json["behavior_policy_id"] == "single-topic-best-first-v1"
    logged_feedback = audit.decision_json["logged_bandit_feedback"]
    assert logged_feedback["profile"] == "open-bandit-vowpal-metarank-inspired-frontier-logged-feedback-metadata-v1"
    assert logged_feedback["source"] == "frontier_runtime_deterministic_policy"
    assert logged_feedback["behavior_policy_kind"] == "deterministic_best_first"
    assert logged_feedback["propensity_model"] == "deterministic_selected_action_probability"
    assert logged_feedback["selected_url_id"] == 1
    assert logged_feedback["selected_action_rank"] == 1
    assert logged_feedback["candidate_action_count"] == 1
    assert len(logged_feedback["candidate_set_hash_prefix"]) == 16
    assert logged_feedback["raw_url_persisted"] is False
    assert "not_exploration_probability" in logged_feedback["limitations"]
    assert "https://example.com" not in str(logged_feedback)
    assert audit.result_json["capture_id"] == 42
    assert audit.result_json["capture_kind"] == "get"
    assert result["capture_id"] == 42


def test_run_next_records_bounded_candidate_snapshot_in_decision_audit() -> None:
    def hints_for(url: str, latest_state=None):
        if url.endswith("/high"):
            return _hints(priority=90, should_render=True, reason_tags=("high-priority",))
        if url.endswith("/blocked"):
            return _hints(priority=60, should_render=False, reason_tags=("blocked-priority",))
        return _hints(priority=30, should_render=False, reason_tags=("low-priority",))

    runner = FrontierRunner(evaluate_path_heuristics_fn=hints_for)
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    high = _url(url_id=1, original_url="https://example.com/high", path="/high")
    low = _url(url_id=2, original_url="https://example.com/low", path="/low")
    blocked_until = datetime.now(UTC) + timedelta(hours=1)
    blocked = _url(
        url_id=3,
        original_url="https://example.com/blocked",
        path="/blocked",
    )
    blocked_state = TopicFrontierState(
        id=3,
        url_id=3,
        crawl_status="retry",
        priority_score=60,
        topic_score=0,
        uncertainty_score=100,
        retry_after=blocked_until,
    )
    db.query.return_value = _query_with_rows([(low, full, apex), (blocked, full, apex, blocked_state), (high, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    audit = _attempt_decision_evidence(db)
    assert audit.decision_json["candidate_snapshot"] == {
        "profile": "compact-frontier-candidate-snapshot-v1",
        "items": [
            {
                "frontier_id": 1,
                "url_id": 1,
                "url": "https://example.com/high",
                "status": "queued",
                "suggested_priority": 90,
                "reason": "high-priority",
                "should_render": True,
                "suppression_hint": None,
                "next_eligible_at": None,
                "attempt_count": 0,
                "topic_hit_score": 0,
                "topic_uncertainty_score": 100,
                "topic_breakdown": {},
                "decision_rule_evidence": _decision_rule_evidence(
                    final_decision="scheduler_selectable",
                    status="queued",
                    status_decision="selectable_status",
                    reason_tags=["high-priority"],
                ),
                "canonical_key": "https://example.com/high",
            },
            {
                "frontier_id": 3,
                "url_id": 3,
                "url": "https://example.com/blocked",
                "status": "blocked",
                "suggested_priority": 60,
                "reason": "blocked-priority",
                "should_render": False,
                "suppression_hint": None,
                "next_eligible_at": blocked_until.isoformat(),
                "attempt_count": 0,
                "topic_hit_score": 0,
                "topic_uncertainty_score": 100,
                "topic_breakdown": {},
                "decision_rule_evidence": _decision_rule_evidence(
                    final_decision="blocked",
                    status="blocked",
                    status_decision="blocked_status",
                    reason_tags=["blocked-priority"],
                    next_eligible_at=blocked_until.isoformat(),
                ),
                "canonical_key": "https://example.com/blocked",
            },
            {
                "frontier_id": 2,
                "url_id": 2,
                "url": "https://example.com/low",
                "status": "queued",
                "suggested_priority": 30,
                "reason": "low-priority",
                "should_render": False,
                "suppression_hint": None,
                "next_eligible_at": None,
                "attempt_count": 0,
                "topic_hit_score": 0,
                "topic_uncertainty_score": 100,
                "topic_breakdown": {},
                "decision_rule_evidence": _decision_rule_evidence(
                    final_decision="scheduler_selectable",
                    status="queued",
                    status_decision="selectable_status",
                    reason_tags=["low-priority"],
                ),
                "canonical_key": "https://example.com/low",
            },
        ],
        "limit": 25,
        "truncated": False,
    }


def test_record_decision_audit_uses_frontier_strategy_audit_policy_candidate_snapshot_limit() -> None:
    runner = FrontierRunner()
    runner._runtime_frontier_strategy = frontier_strategy_descriptor_from_json(
        name="single-topic-best-first",
        version="single-topic-best-first-compact-audit",
        descriptor_json={"audit_policy": {"candidate_snapshot_limit": 2}},
    )
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    projected = [
        RuntimeFrontierItem(
            frontier_id=index,
            url=_url(url_id=index, original_url=f"https://example.com/{path}", path=f"/{path}"),
            full_domain=full,
            apex_domain=apex,
            hints=_hints(priority=100 - index, should_render=False),
            status="queued",
            eligible_by_domain=True,
            next_eligible_at=None,
            attempt_count=0,
            canonical_key=f"https://example.com/{path}",
        )
        for index, path in enumerate(("one", "two", "three"), start=1)
    ]
    result = {"capture_id": 42}
    runner._record_decision_audit(
        db,
        decision_kind="run_next",
        projected=projected,
        selected=projected[0],
        status="captured",
        reason="selected",
        result=result,
    )

    audit = _decision_evidence_from_result(result)
    snapshot = audit.decision_json["candidate_snapshot"]
    assert snapshot["profile"] == "compact-frontier-candidate-snapshot-v1"
    assert snapshot["limit"] == 2
    assert snapshot["truncated"] is True
    assert [item["url"] for item in snapshot["items"]] == [
        "https://example.com/one",
        "https://example.com/two",
    ]
    logged_feedback = audit.decision_json["logged_bandit_feedback"]
    assert logged_feedback["candidate_action_count"] == 3
    assert logged_feedback["selected_action_rank"] == 1
    assert logged_feedback["candidate_action_set_truncated"] is True
    assert len(logged_feedback["candidate_set_hash_prefix"]) == 16
    assert "https://example.com" not in str(logged_feedback)


def test_run_next_records_frontier_claim_marker_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    result = runner._run_next_from_projection_fallback(db)

    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.url_id == 1
    assert attempt.claim_marker_id is not None
    assert attempt.result_json["frontier_result_commit"]["claim_marker_id"] == attempt.claim_marker_id
    assert result["capture_id"] == 42


def test_frontier_claim_update_contract_maps_attempt_status_to_claim_marker_status() -> None:
    assert FrontierClaimUpdate.stage_names() == (
        "scheduler_claim",
        "capture_execute",
        "frontier_state_update",
    )
    assert FrontierClaimUpdate.allowed_claim_marker_statuses() == (
        "claimed",
        "completed",
        "failed",
        "blocked",
        "expired",
    )
    assert FrontierClaimUpdate.for_attempt_status("captured").claim_marker_status == "completed"
    assert FrontierClaimUpdate.for_attempt_status("trial_captured").claim_marker_status == "completed"
    assert FrontierClaimUpdate.for_attempt_status("failed").claim_marker_status == "failed"
    assert FrontierClaimUpdate.for_attempt_status("trial_failed").claim_marker_status == "failed"
    assert FrontierClaimUpdate.for_attempt_status("blocked_trial_quota").claim_marker_status == "blocked"
    assert FrontierClaimUpdate.for_attempt_status("expired").claim_marker_status == "expired"


def test_run_next_records_frontier_claim_update_contract_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    attempt = _added_instance(db, FrontierAttempt)
    expected = {
        "profile": "frontier-claim-update-contract-v1",
        "stage_names": ["scheduler_claim", "capture_execute", "frontier_state_update"],
        "attempt_status": "captured",
        "claim_marker_status": "completed",
        "stage_statuses": {
            "scheduler_claim": "claimed",
            "capture_execute": "captured",
            "frontier_state_update": "completed",
        },
    }
    assert attempt.result_json["frontier_claim_update"] == expected


def test_run_next_records_frontier_result_commit_evidence_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    attempt = _added_instance(db, FrontierAttempt)
    evidence = attempt.result_json["frontier_result_commit"]
    assert evidence["profile"] == "temporal-inspired-frontier-result-commit-v1"
    assert evidence["commit_key"] == (
        f"claim-marker:{attempt.claim_marker_id}:attempt:unknown:url:1"
    )
    assert evidence == {
        "profile": "temporal-inspired-frontier-result-commit-v1",
        "commit_key": f"claim-marker:{attempt.claim_marker_id}:attempt:unknown:url:1",
        "idempotency_scope": "claim_marker_attempt_url",
        "url_id": 1,
        "claim_marker_id": attempt.claim_marker_id,
        "frontier_attempt_id": None,
        "attempt_status": "captured",
        "requires_matching_claim_token": True,
        "at_least_once_risk": True,
        "limitations": [
            "evidence_only",
            "not_frontier_result_commit_ledger_write",
            "not_exactly_once_commit",
        ],
    }


def test_finish_frontier_attempt_writes_result_commit_ledger_when_ids_are_stable() -> None:
    runner = FrontierRunner()
    db = Mock()
    db.supports_frontier_result_commit_ledger = True
    db.query.return_value.filter.return_value.one_or_none.return_value = None
    lease = FrontierClaimMarker(
        id=10,
        url_id=1,
        url="https://example.com/test",
        lease_token="stable-token",
        status="claimed",
        expires_at=datetime(2026, 5, 20, 10, 0, tzinfo=UTC),
    )
    attempt = FrontierAttempt(
        id=20,
        crawl_job_id=1,
        url_id=1,
        claim_marker_id=10,
        status="selected",
    )
    result = {
        "status": "captured",
        "capture_id": 42,
        "capture_kind": "get",
        "script_id": 7,
        "script_path": "/scripts/example.py",
        "saved_information_summary": {"saved_record_count": 3},
    }

    runner._finish_frontier_attempt(
        attempt,
        status="captured",
        result=result,
        db=db,
        lease=lease,
    )

    commit = _added_instance(db, FrontierResultCommit)
    evidence = result["frontier_result_commit"]
    expected_commit_key = "claim-marker:10:attempt:20:url:1"
    assert evidence["commit_key"] == expected_commit_key
    assert evidence["ledger_status"] == "inserted"
    assert evidence["ledger_table"] == "frontier_result_commits"
    assert "evidence_only" not in evidence["limitations"]
    assert "not_frontier_result_commit_ledger_write" not in evidence["limitations"]
    assert "not_atomic_database_upsert" in evidence["limitations"]
    assert commit.commit_key == expected_commit_key
    assert commit.claim_marker_id == 10
    assert commit.frontier_attempt_id == 20
    assert commit.url_id == 1
    assert commit.attempt_status == "captured"
    assert commit.commit_status == "committed"
    assert commit.claim_token_hash_prefix == hashlib.sha256(b"stable-token").hexdigest()[:16]
    assert commit.commit_json == {
        "profile": "frontier-result-commit-ledger-entry-v1",
        "frontier_result_commit": evidence,
        "result_status": "captured",
        "capture_id": 42,
        "capture_kind": "get",
        "script_id": 7,
        "script_path": "/scripts/example.py",
        "ready_queue_id": None,
        "default_run_next_source": None,
    }


def test_finish_frontier_attempt_reuses_existing_result_commit_ledger_row() -> None:
    runner = FrontierRunner()
    db = Mock()
    db.supports_frontier_result_commit_ledger = True
    existing = FrontierResultCommit(
        id=99,
        commit_key="claim-marker:10:attempt:20:url:1",
        claim_marker_id=10,
        frontier_attempt_id=20,
        url_id=1,
        attempt_status="captured",
        commit_status="committed",
        committed_at=datetime(2026, 5, 20, 10, 0, tzinfo=UTC),
        commit_json={"profile": "frontier-result-commit-ledger-entry-v1"},
    )
    db.query.return_value.filter.return_value.one_or_none.return_value = existing
    lease = FrontierClaimMarker(
        id=10,
        url_id=1,
        url="https://example.com/test",
        lease_token="stable-token",
        status="claimed",
        expires_at=datetime(2026, 5, 20, 10, 0, tzinfo=UTC),
    )
    attempt = FrontierAttempt(
        id=20,
        crawl_job_id=1,
        url_id=1,
        claim_marker_id=10,
        status="selected",
    )
    result = {"status": "captured", "capture_id": 42}

    runner._finish_frontier_attempt(
        attempt,
        status="captured",
        result=result,
        db=db,
        lease=lease,
    )

    evidence = result["frontier_result_commit"]
    assert evidence["ledger_status"] == "already_recorded"
    assert evidence["frontier_result_commit_id"] == 99
    assert not any(isinstance(call.args[0], FrontierResultCommit) for call in db.add.call_args_list)


def test_finish_frontier_attempt_uses_postgresql_atomic_result_commit_insert() -> None:
    runner = FrontierRunner()
    db = Mock()
    db.supports_frontier_result_commit_ledger = True
    db.get_bind.return_value = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    execute_result = Mock()
    execute_result.scalar_one_or_none.return_value = 123
    db.execute.return_value = execute_result
    lease = FrontierClaimMarker(
        id=10,
        url_id=1,
        url="https://example.com/test",
        lease_token="stable-token",
        status="claimed",
        expires_at=datetime(2026, 5, 20, 10, 0, tzinfo=UTC),
    )
    attempt = FrontierAttempt(
        id=20,
        crawl_job_id=1,
        url_id=1,
        claim_marker_id=10,
        status="selected",
    )
    result = {"status": "captured", "capture_id": 42}

    runner._finish_frontier_attempt(
        attempt,
        status="captured",
        result=result,
        db=db,
        lease=lease,
    )

    statement = db.execute.call_args.args[0]
    compiled = str(statement.compile(dialect=postgresql.dialect()))
    evidence = result["frontier_result_commit"]
    assert "ON CONFLICT ON CONSTRAINT uq_frontier_result_commits_commit_key DO NOTHING" in compiled
    assert "RETURNING frontier_result_commits.id" in compiled
    assert evidence["ledger_status"] == "inserted"
    assert evidence["frontier_result_commit_id"] == 123
    assert "not_atomic_database_upsert" not in evidence["limitations"]
    assert "not_exactly_once_commit" in evidence["limitations"]
    db.query.assert_not_called()
    db.add.assert_not_called()


def test_finish_frontier_attempt_reads_existing_row_after_postgresql_result_commit_conflict() -> None:
    runner = FrontierRunner()
    db = Mock()
    db.supports_frontier_result_commit_ledger = True
    db.get_bind.return_value = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    execute_result = Mock()
    execute_result.scalar_one_or_none.return_value = None
    db.execute.return_value = execute_result
    existing = FrontierResultCommit(
        id=99,
        commit_key="claim-marker:10:attempt:20:url:1",
        claim_marker_id=10,
        frontier_attempt_id=20,
        url_id=1,
        attempt_status="captured",
        commit_status="committed",
        committed_at=datetime(2026, 5, 20, 10, 0, tzinfo=UTC),
        commit_json={"profile": "frontier-result-commit-ledger-entry-v1"},
    )
    db.query.return_value.filter.return_value.one_or_none.return_value = existing
    lease = FrontierClaimMarker(
        id=10,
        url_id=1,
        url="https://example.com/test",
        lease_token="stable-token",
        status="claimed",
        expires_at=datetime(2026, 5, 20, 10, 0, tzinfo=UTC),
    )
    attempt = FrontierAttempt(
        id=20,
        crawl_job_id=1,
        url_id=1,
        claim_marker_id=10,
        status="selected",
    )
    result = {"status": "captured", "capture_id": 42}

    runner._finish_frontier_attempt(
        attempt,
        status="captured",
        result=result,
        db=db,
        lease=lease,
    )

    evidence = result["frontier_result_commit"]
    assert evidence["ledger_status"] == "already_recorded"
    assert evidence["frontier_result_commit_id"] == 99
    assert "not_atomic_database_upsert" not in evidence["limitations"]
    db.add.assert_not_called()


def test_finish_frontier_attempt_writes_result_commit_ledger_with_real_sqlalchemy_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE frontier_result_commits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    commit_key VARCHAR(255) NOT NULL UNIQUE,
                    claim_marker_id INTEGER NOT NULL,
                    frontier_attempt_id INTEGER NOT NULL,
                    url_id INTEGER NOT NULL,
                    attempt_status VARCHAR(64) NOT NULL,
                    commit_status VARCHAR(32) NOT NULL,
                    claim_token_hash_prefix VARCHAR(16),
                    committed_at DATETIME NOT NULL,
                    commit_json JSON NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
                """
            )
        )
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        lease = FrontierClaimMarker(
            id=10,
            url_id=1,
            url="https://example.com/test",
            lease_token="stable-token",
            status="claimed",
            expires_at=datetime(2026, 5, 20, 10, 0, tzinfo=UTC),
        )
        attempt = FrontierAttempt(
            id=20,
            crawl_job_id=1,
            url_id=1,
            claim_marker_id=10,
            status="selected",
        )
        result = {"status": "captured", "capture_id": 42, "capture_kind": "get"}

        FrontierRunner()._finish_frontier_attempt(
            attempt,
            status="captured",
            result=result,
            db=db,
            lease=lease,
        )
        db.commit()

        commit = db.query(FrontierResultCommit).one()
        evidence = result["frontier_result_commit"]
        assert evidence["ledger_status"] == "inserted"
        assert evidence["ledger_table"] == "frontier_result_commits"
        assert commit.commit_key == "claim-marker:10:attempt:20:url:1"
        assert commit.claim_marker_id == 10
        assert commit.frontier_attempt_id == 20
        assert commit.url_id == 1
        assert commit.commit_json["frontier_result_commit"]["ledger_status"] == "inserted"
    finally:
        db.close()
        engine.dispose()


def test_renew_ready_queue_claim_marker_uses_ready_queue_claim_for_real_sqlalchemy_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE frontier_ready_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url_id INTEGER NOT NULL,
                    topic_frontier_state_id INTEGER,
                    apex_domain_id INTEGER NOT NULL,
                    full_domain_id INTEGER NOT NULL,
                    shard_id INTEGER NOT NULL,
                    ready_bucket INTEGER NOT NULL,
                    ready_at DATETIME NOT NULL,
                    priority_desc INTEGER NOT NULL,
                    priority_score INTEGER NOT NULL,
                    topic_score_bucket INTEGER DEFAULT 0 NOT NULL,
                    branch_yield_score INTEGER DEFAULT 0 NOT NULL,
                    crawl_status VARCHAR(32) NOT NULL,
                    eligible_by_domain BOOLEAN NOT NULL,
                    suppression_hint VARCHAR(64),
                    should_render BOOLEAN NOT NULL,
                    canonical_hash_prefix VARCHAR(16) NOT NULL,
                    host_hash_prefix VARCHAR(16) NOT NULL,
                    row_key_json JSON NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
                """
            )
        )
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    now = datetime(2026, 5, 20, 10, 0, tzinfo=UTC)
    token = "active-token"
    try:
        db.add(
            FrontierReadyQueue(
                url_id=9,
                topic_frontier_state_id=None,
                apex_domain_id=3,
                full_domain_id=4,
                shard_id=7,
                ready_bucket=1,
                ready_at=now,
                priority_desc=-90,
                priority_score=90,
                crawl_status="claimed",
                eligible_by_domain=True,
                suppression_hint=None,
                should_render=False,
                canonical_hash_prefix="abc123abc123abcd",
                host_hash_prefix="def456def456def0",
                row_key_json={
                    "claim": {
                        "status": "claimed",
                        "claimed_at": now.isoformat(),
                        "claim_marker_id": 10,
                        "claim_expires_at": (now + timedelta(minutes=1)).isoformat(),
                        "claim_token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
                        "claim_token_hash_prefix": hashlib.sha256(token.encode("utf-8")).hexdigest()[:16],
                        "frontier_attempt_id": 20,
                        "crawl_job_id": 30,
                    }
                },
            )
        )
        db.commit()

        renewed = FrontierRunner().renew_ready_queue_claim_marker(
            db,
            claim_marker_id=10,
            claim_token=token,
            now=now,
        )

        assert isinstance(renewed, FrontierClaimMarker)
        assert renewed.id == 10
        assert renewed.lease_token is None
        assert renewed.expires_at == now + timedelta(minutes=10)
        row = db.query(FrontierReadyQueue).one()
        assert row.row_key_json["claim"]["claim_expires_at"] == (now + timedelta(minutes=10)).isoformat()
        assert row.row_key_json["claim"]["claim_renewal"]["requires_matching_claim_token"] is True
    finally:
        db.close()
        engine.dispose()


def test_run_next_records_default_crawl_job_and_attempt_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False, reason_tags=("content", "topic-hit")))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    result = runner._run_next_from_projection_fallback(db)

    job = _added_instance(db, CrawlJob)
    assert job.name == "default-frontier"
    assert job.status == "active"
    assert job.frontier_strategy == "single-topic-best-first"
    assert job.policy_snapshot_json["strategy_version"] == "single-topic-best-first-v1"
    assert job.policy_snapshot_json["ranking_factors"] == [
        "domain_eligibility",
        "suppression",
        "topic_score",
        "branch_yield_adjustment",
        "uncertainty",
        "path_priority",
        "render_hint",
    ]
    assert job.policy_snapshot_json["pacing_policy"] == {
        "low_yield_single_concurrency_threshold": -50,
        "high_latency_single_concurrency_ms": 5000,
        "low_yield_cooldown_threshold": -80,
        "low_yield_cooldown_seconds": 600,
        "slow_success_cooldown_latency_ms": 10000,
        "slow_success_cooldown_seconds": 300,
        "autothrottle_enabled": 1,
        "autothrottle_target_latency_ms": 3000,
        "autothrottle_max_concurrency": 4,
        "autothrottle_min_delay_ms": 500,
        "autothrottle_max_delay_ms": 30000,
    }
    assert job.policy_snapshot_json["refetch_policy"] == {
        "source": "path_heuristics.revisit_hint",
        "rapid_revisit_seconds": 3600,
        "normal_revisit_seconds": 604800,
        "slow_revisit_seconds": 2592000,
        "rare_revisit_seconds": 7776000,
    }
    assert job.started_at is not None

    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.crawl_job_id == job.id
    assert attempt.url_id == 1
    assert attempt.status == "captured"
    assert attempt.selected_priority == 50
    assert attempt.selected_topic_score == 0
    assert attempt.selected_uncertainty_score == 100
    assert attempt.selected_frontier_status == "queued"
    assert attempt.decision_reason == "content,topic-hit"
    assert attempt.result_json["robots_policy_evidence"] == {
        "status": "not_evaluated",
        "target_url": "https://example.com/test",
        "robots_url": "https://example.com/robots.txt",
        "policy": {
            "source": "robots_policy",
            "respect_allow_disallow": True,
            "respect_crawl_delay": True,
            "respect_request_rate": True,
        },
        "missing": ["robots_body_not_available"],
    }
    assert attempt.result_json["rendering_policy_evidence"] == {
        "status": "not_selected_for_browser",
        "target_url": "https://example.com/test",
        "should_render": False,
        "reason_tags": ["content", "topic-hit"],
        "policy": {
            "source": "path_heuristics.should_render",
            "browser_capture_mode": "conditional",
            "browser_engine": "playwright",
            "archive_proxy": "not_configured",
        },
    }
    assert {
        key: attempt.host_budget_snapshot_json[key]
        for key in (
            "apex_domain_id",
            "apex_hostname",
            "status",
            "cooldown_until",
            "eligible_by_domain",
            "next_eligible_at",
        )
    } == {
        "apex_domain_id": 1,
        "apex_hostname": "example.com",
        "status": "active",
        "cooldown_until": None,
        "eligible_by_domain": True,
        "next_eligible_at": None,
    }
    assert attempt.result_json["capture_id"] == 42
    assert attempt.result_json["capture_kind"] == "get"
    assert attempt.finished_at is not None
    assert result["capture_id"] == 42


def test_run_next_records_discovery_and_saved_information_summary_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py",
        capture_id=42,
        capture_kind="get",
        script_id=1,
        result={
            "capture_id": 42,
            "capture_kind": "get",
            "status": "stored",
            "discovered_count": 3,
            "discovered_preview": [
                {"url": "https://example.com/a"},
                {"url": "https://example.com/b"},
            ],
            "structured_fields": {"title": "Example", "published_at": "2026-05-17"},
            "record_identity": {
                "record_type": "article",
                "key_fields": ["title"],
                "incremental_cursor_field": "published_at",
            },
            "saved_record_count": 1,
            "saved_tables": ["example_records"],
        },
    )

    result = runner._run_next_from_projection_fallback(db)

    attempt = _added_instance(db, FrontierAttempt)
    audit = _attempt_decision_evidence(db)
    assert result["discovered_count"] == 3
    assert attempt.result_json["discovered_count"] == 3
    assert audit.result_json["discovered_count"] == 3
    expected_identity_digest = hashlib.sha256(
        json.dumps(
            {
                "key_fields": {"title": "Example"},
                "record_type": "article",
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    expected_cursor_digest = hashlib.sha256(
        json.dumps("2026-05-17", sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    assert attempt.result_json["saved_information_summary"] == {
        "capture_result_status": "stored",
        "discovered_count": 3,
        "discovered_preview_count": 2,
        "structured_field_count": 2,
        "saved_record_count": 1,
        "saved_tables": ["example_records"],
        "record_identity_evidence": {
            "profile": "airbyte-singer-inspired-saved-record-identity-v1",
            "source": "script_result.structured_fields",
            "record_type": "article",
            "record_count": 1,
            "key_fields": ["title"],
            "field_names": ["published_at", "title"],
            "identity_digest_count": 1,
            "identity_digest_preview_limit": 5,
            "identity_digests": [expected_identity_digest],
            "identity_digests_truncated": False,
            "incremental_cursor_field": "published_at",
            "cursor_value_digest": expected_cursor_digest,
            "limitations": [
                "compact_identity_evidence_only",
                "raw_record_not_persisted",
                "not_entity_store",
                "not_deduplication_decision",
            ],
        },
    }
    assert "Example" not in json.dumps(attempt.result_json["saved_information_summary"]["record_identity_evidence"])
    assert "2026-05-17" not in json.dumps(
        attempt.result_json["saved_information_summary"]["record_identity_evidence"]
    )


def test_run_next_records_compact_discovery_fanout_summary_without_raw_urls() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py",
        capture_id=42,
        capture_kind="get",
        script_id=1,
        result={
            "capture_id": 42,
            "capture_kind": "get",
            "status": "stored",
            "discovered_count": 1250,
            "discovered_preview": [
                {"url": "https://example.com/a"},
                {"url": "https://example.com/b"},
            ],
            "discovered_urls": [
                "https://example.com/a",
                "https://example.com/b",
                "https://example.com/c",
            ],
        },
    )

    runner._run_next_from_projection_fallback(db)

    attempt = _added_instance(db, FrontierAttempt)
    audit = _attempt_decision_evidence(db)
    expected_summary = {
        "profile": "irlbot-inspired-discovery-fanout-v1",
        "source": "capture_result_discovery_evidence",
        "discovered_count": 1250,
        "preview_count": 2,
        "preview_truncated": True,
        "fanout_bucket": "very_high",
        "raw_url_list_persisted": False,
        "limitations": [
            "count_only",
            "not_spam_classifier",
            "not_durable_request_queue",
        ],
    }
    assert attempt.result_json["discovery_fanout_summary"] == expected_summary
    assert audit.result_json["discovery_fanout_summary"] == expected_summary
    assert "discovered_urls" not in attempt.result_json
    assert "discovered_urls" not in audit.result_json


def test_run_next_records_frontier_strategy_descriptor_in_decision_audit() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    audit = _attempt_decision_evidence(db)
    assert audit.decision_json["strategy"] == {
        "name": "single-topic-best-first",
        "version": "single-topic-best-first-v1",
        "ranking_factors": [
            "domain_eligibility",
            "suppression",
            "topic_score",
            "branch_yield_adjustment",
            "uncertainty",
            "path_priority",
            "render_hint",
        ],
        "pacing_policy": {
            "low_yield_single_concurrency_threshold": -50,
            "high_latency_single_concurrency_ms": 5000,
            "low_yield_cooldown_threshold": -80,
            "low_yield_cooldown_seconds": 600,
            "slow_success_cooldown_latency_ms": 10000,
            "slow_success_cooldown_seconds": 300,
            "autothrottle_enabled": 1,
            "autothrottle_target_latency_ms": 3000,
            "autothrottle_max_concurrency": 4,
            "autothrottle_min_delay_ms": 500,
            "autothrottle_max_delay_ms": 30000,
        },
        "focus_policy": {
            "mode": "soft-focus",
            "irrelevant_page_outlink_policy": "score",
        },
        "refetch_policy": {
            "source": "path_heuristics.revisit_hint",
            "rapid_revisit_seconds": 3600,
            "normal_revisit_seconds": 604800,
            "slow_revisit_seconds": 2592000,
            "rare_revisit_seconds": 7776000,
        },
        "robots_policy": {
            "source": "robots_policy",
            "respect_allow_disallow": True,
            "respect_crawl_delay": True,
            "respect_request_rate": True,
        },
        "rendering_policy": {
            "source": "path_heuristics.should_render",
            "browser_capture_mode": "conditional",
            "browser_engine": "playwright",
            "archive_proxy": "not_configured",
        },
        "queue_policy": {
            "source": "runtime_projection",
            "queue_model": "projection",
            "ordering": "priority",
            "dedupe_scope": "canonical_url",
            "max_retries": 3,
            "session_pool": "not_configured",
        },
        "evaluation_policy": {
            "source": "historical_frontier_attempts",
            "comparison_mode": "shadow-replay",
            "baseline_strategy_version": "single-topic-best-first-v1",
            "lookback_attempts": 500,
            "minimum_labeled_outcomes": 25,
            "metrics": [
                "topic_hit_rate",
                "capture_success_rate",
                "mean_selected_priority",
                "host_budget_block_rate",
                "duplicate_suppression_rate",
                "discovery_hit_rate",
                "mean_discovered_url_count",
                "saved_information_hit_rate",
                "mean_saved_record_count",
                "mean_structured_field_count",
                "saved_identity_evidence_hit_rate",
                "mean_saved_identity_digest_count",
                "search_index_hit_rate",
                "mean_search_index_document_count",
                "readable_search_index_hit_rate",
                "mean_readable_search_index_document_count",
                "low_noise_search_index_hit_rate",
                "mean_low_noise_search_index_document_count",
            ],
            "auto_activation": False,
        },
        "audit_policy": {
            "source": "frontier_attempts.result_json.frontier_decision_audit",
            "candidate_snapshot_profile": "compact-frontier-candidate-snapshot-v1",
            "candidate_snapshot_limit": 25,
            "candidate_snapshot_max_limit": 100,
            "decision_audit_retention_days": 30,
        },
    }


def test_run_next_uses_active_database_frontier_strategy_descriptor() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    active_strategy = FrontierStrategyVersion(
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        status="active",
        descriptor_json={
            "ranking_factors": ["domain_eligibility", "topic_score"],
            "pacing_policy": {
                "low_yield_single_concurrency_threshold": -25,
                "high_latency_single_concurrency_ms": 3000,
                "low_yield_cooldown_threshold": -60,
                "low_yield_cooldown_seconds": 900,
                "slow_success_cooldown_latency_ms": 7000,
                "slow_success_cooldown_seconds": 180,
            },
        },
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    strategy_query = Mock()
    strategy_query.filter.return_value = strategy_query
    strategy_query.order_by.return_value = strategy_query
    strategy_query.first.return_value = active_strategy

    def query_for(*args):
        if args == (FrontierStrategyVersion,):
            return strategy_query
        return candidate_query

    db.query.side_effect = query_for
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    job = _added_instance(db, CrawlJob)
    assert job.frontier_strategy == "single-topic-best-first"
    assert job.policy_snapshot_json == {
        "strategy_version": "single-topic-best-first-v2",
        "ranking_factors": ["domain_eligibility", "topic_score"],
        "pacing_policy": {
            "low_yield_single_concurrency_threshold": -25,
            "high_latency_single_concurrency_ms": 3000,
            "low_yield_cooldown_threshold": -60,
            "low_yield_cooldown_seconds": 900,
            "slow_success_cooldown_latency_ms": 7000,
            "slow_success_cooldown_seconds": 180,
            "autothrottle_enabled": 1,
            "autothrottle_target_latency_ms": 3000,
            "autothrottle_max_concurrency": 4,
            "autothrottle_min_delay_ms": 500,
            "autothrottle_max_delay_ms": 30000,
        },
        "focus_policy": {
            "mode": "soft-focus",
            "irrelevant_page_outlink_policy": "score",
        },
        "refetch_policy": {
            "source": "path_heuristics.revisit_hint",
            "rapid_revisit_seconds": 3600,
            "normal_revisit_seconds": 604800,
            "slow_revisit_seconds": 2592000,
            "rare_revisit_seconds": 7776000,
        },
        "robots_policy": {
            "source": "robots_policy",
            "respect_allow_disallow": True,
            "respect_crawl_delay": True,
            "respect_request_rate": True,
        },
        "rendering_policy": {
            "source": "path_heuristics.should_render",
            "browser_capture_mode": "conditional",
            "browser_engine": "playwright",
            "archive_proxy": "not_configured",
        },
        "queue_policy": {
            "source": "runtime_projection",
            "queue_model": "projection",
            "ordering": "priority",
            "dedupe_scope": "canonical_url",
            "max_retries": 3,
            "session_pool": "not_configured",
        },
        "evaluation_policy": {
            "source": "historical_frontier_attempts",
            "comparison_mode": "shadow-replay",
            "baseline_strategy_version": "single-topic-best-first-v1",
            "lookback_attempts": 500,
            "minimum_labeled_outcomes": 25,
            "metrics": [
                "topic_hit_rate",
                "capture_success_rate",
                "mean_selected_priority",
                "host_budget_block_rate",
                "duplicate_suppression_rate",
                "discovery_hit_rate",
                "mean_discovered_url_count",
                "saved_information_hit_rate",
                "mean_saved_record_count",
                "mean_structured_field_count",
                "saved_identity_evidence_hit_rate",
                "mean_saved_identity_digest_count",
                "search_index_hit_rate",
                "mean_search_index_document_count",
                "readable_search_index_hit_rate",
                "mean_readable_search_index_document_count",
                "low_noise_search_index_hit_rate",
                "mean_low_noise_search_index_document_count",
            ],
            "auto_activation": False,
        },
        "audit_policy": {
            "source": "frontier_attempts.result_json.frontier_decision_audit",
            "candidate_snapshot_profile": "compact-frontier-candidate-snapshot-v1",
            "candidate_snapshot_limit": 25,
            "candidate_snapshot_max_limit": 100,
            "decision_audit_retention_days": 30,
        },
    }
    audit = _attempt_decision_evidence(db)
    assert audit.decision_json["strategy"]["version"] == "single-topic-best-first-v2"
    assert audit.decision_json["strategy"]["ranking_factors"] == ["domain_eligibility", "topic_score"]


def test_run_next_ignores_invalid_active_database_frontier_strategy_descriptor() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    active_strategy = FrontierStrategyVersion(
        id=9,
        name="single-topic-best-first",
        version="single-topic-best-first-invalid-active",
        status="active",
        descriptor_json={"ranking_factors": ["unknown_factor"]},
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    strategy_query = Mock()
    strategy_query.filter.return_value = strategy_query
    strategy_query.order_by.return_value = strategy_query
    strategy_query.first.return_value = active_strategy

    def query_for(*args):
        if args == (FrontierStrategyVersion,):
            return strategy_query
        return candidate_query

    db.query.side_effect = query_for
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    job = _added_instance(db, CrawlJob)
    assert job.policy_snapshot_json["strategy_version"] == "single-topic-best-first-v1"
    audit = _attempt_decision_evidence(db)
    assert audit.decision_json["strategy"]["version"] == "single-topic-best-first-v1"
    assert audit.decision_json["strategy"]["runtime_resolution"] == {
        "status": "fallback_to_default",
        "reason": "invalid_active_descriptor",
        "configured_strategy_version_id": 9,
        "configured_strategy_version": "single-topic-best-first-invalid-active",
        "fallback_strategy_version": "single-topic-best-first-v1",
        "validation_error": "invalid frontier strategy descriptor: unknown ranking factor unknown_factor",
    }


def test_activate_frontier_strategy_version_marks_previous_active_inactive_and_records_review_event() -> None:
    runner = FrontierRunner()
    db = Mock()
    previous = FrontierStrategyVersion(
        id=3,
        name="single-topic-best-first",
        version="single-topic-best-first-v1",
        status="active",
        descriptor_json={},
    )
    target = FrontierStrategyVersion(
        id=7,
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        status="candidate",
        descriptor_json={
            "pacing_policy": {"high_latency_single_concurrency_ms": 3000},
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
            },
        },
    )
    attempt = FrontierAttempt(
        id=1,
        crawl_job_id=1,
        url_id=1,
        status="captured",
        selected_priority=20,
        selected_topic_score=70,
        selected_uncertainty_score=10,
        host_budget_snapshot_json={"eligible_by_domain": True},
        result_json={},
    )
    target_query = Mock()
    target_query.filter.return_value.one_or_none.return_value = target
    active_query = Mock()
    active_query.filter.return_value.all.return_value = [previous]
    attempts_query = _query_with_rows([attempt])
    strategy_query_count = 0

    def query_for(model):
        nonlocal strategy_query_count
        if model is FrontierStrategyVersion:
            strategy_query_count += 1
            return target_query if strategy_query_count == 1 else active_query
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.activate_frontier_strategy_version(db, strategy_version_id=7, reviewer="alice")

    assert previous.status == "inactive"
    assert target.status == "active"
    assert target.activated_at is not None
    assert result["id"] == 7
    assert result["version"] == "single-topic-best-first-v2"
    assert result["status"] == "active"
    event = _added_instance(db, FrontierLearningEvent)
    assert event.event_type == "frontier_strategy_manually_activated"
    assert event.source == "human"
    assert event.reviewed is True
    assert event.reviewer == "alice"
    assert event.review_status == "accepted"
    assert event.policy_version == "single-topic-best-first-v2"
    assert event.after_json["status"] == "active"
    db.commit.assert_called_once()


def test_activate_frontier_strategy_version_rejects_unsupported_strategy_name() -> None:
    runner = FrontierRunner()
    db = Mock()
    target = FrontierStrategyVersion(
        id=7,
        name="experimental-other-strategy",
        version="experimental-other-strategy-v1",
        status="candidate",
        descriptor_json={},
    )
    target_query = Mock()
    target_query.filter.return_value.one_or_none.return_value = target
    active_query = Mock()
    active_query.filter.return_value.all.return_value = []
    db.query.side_effect = [target_query, active_query]

    with pytest.raises(ValueError, match="unsupported frontier strategy name"):
        runner.activate_frontier_strategy_version(db, strategy_version_id=7, reviewer="alice")

    target.status = "candidate"
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_activate_frontier_strategy_version_rejects_invalid_descriptor_without_mutation() -> None:
    runner = FrontierRunner()
    db = Mock()
    target = FrontierStrategyVersion(
        id=7,
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        status="candidate",
        descriptor_json={
            "ranking_factors": "topic_score",
            "pacing_policy": {
                "low_yield_cooldown_seconds": -1,
            },
        },
    )
    target_query = Mock()
    target_query.filter.return_value.one_or_none.return_value = target
    active_query = Mock()
    active_query.filter.return_value.all.return_value = []
    db.query.side_effect = [target_query, active_query]

    with pytest.raises(ValueError, match="invalid frontier strategy descriptor"):
        runner.activate_frontier_strategy_version(db, strategy_version_id=7, reviewer="alice")

    assert target.status == "candidate"
    assert target.activated_at is None
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_activate_frontier_strategy_version_rejects_scorecard_activation_blockers_without_mutation() -> None:
    runner = FrontierRunner()
    db = Mock()
    target = FrontierStrategyVersion(
        id=7,
        name="single-topic-best-first",
        version="single-topic-best-first-v4",
        status="candidate",
        descriptor_json={
            "ranking_factors": ["path_priority", "topic_score"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
    )
    attempt = FrontierAttempt(
        id=1,
        crawl_job_id=1,
        url_id=1,
        status="captured",
        selected_priority=20,
        selected_topic_score=70,
        selected_uncertainty_score=10,
        host_budget_snapshot_json={"eligible_by_domain": True},
        result_json={},
    )
    audit = FrontierDecisionEvidence(
        id=1,
        decision_kind="run_next",
        status="captured",
        selected_url_id=1,
        selected_url="https://example.com/missing-snapshot",
        selected_status="queued",
        decision_json={"selected": {"url": "https://example.com/missing-snapshot"}},
        counts_json={},
        result_json={},
    )
    target_query = Mock()
    target_query.filter.return_value.one_or_none.return_value = target
    active_query = Mock()
    active_query.filter.return_value.all.return_value = []
    attempts_query = _query_with_rows(_attempts_with_decision_evidence([attempt], [audit]))
    strategy_query_count = 0

    def query_for(model):
        nonlocal strategy_query_count
        if model is FrontierStrategyVersion:
            strategy_query_count += 1
            return target_query if strategy_query_count == 1 else active_query
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    with pytest.raises(ValueError, match="candidate_snapshot_replay_evidence_missing"):
        runner.activate_frontier_strategy_version(db, strategy_version_id=7, reviewer="alice")

    assert target.status == "candidate"
    assert target.activated_at is None
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_list_frontier_strategy_versions_marks_descriptor_validation_status() -> None:
    runner = FrontierRunner()
    db = Mock()
    valid = FrontierStrategyVersion(
        id=7,
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        status="candidate",
        descriptor_json={"ranking_factors": ["domain_eligibility", "topic_score"]},
        metadata_json={"source": "operator"},
    )
    invalid = FrontierStrategyVersion(
        id=8,
        name="single-topic-best-first",
        version="single-topic-best-first-invalid",
        status="active",
        descriptor_json={"ranking_factors": ["unknown_factor"]},
        metadata_json={},
    )
    db.query.return_value = _query_with_rows([invalid, valid])

    result = runner.list_frontier_strategy_versions(db, limit=10)

    assert result[0]["descriptor_validation"] == {
        "status": "invalid",
        "validation_error": "invalid frontier strategy descriptor: unknown ranking factor unknown_factor",
    }
    assert result[1]["descriptor_validation"] == {
        "status": "valid",
        "validation_error": None,
    }


def test_create_frontier_strategy_version_adds_candidate_and_learning_event() -> None:
    runner = FrontierRunner()
    db = Mock()

    result = runner.create_frontier_strategy_version(
        db,
        name="single-topic-best-first",
        version="single-topic-best-first-v3",
        descriptor_json={
            "ranking_factors": ["domain_eligibility", "topic_score"],
            "pacing_policy": {"high_latency_single_concurrency_ms": 2500},
        },
        created_by="alice",
        metadata_json={"source": "operator"},
    )

    strategy = _added_instance(db, FrontierStrategyVersion)
    assert strategy.name == "single-topic-best-first"
    assert strategy.version == "single-topic-best-first-v3"
    assert strategy.status == "candidate"
    assert strategy.descriptor_json["ranking_factors"] == ["domain_eligibility", "topic_score"]
    assert strategy.metadata_json == {"source": "operator"}
    event = _added_instance(db, FrontierLearningEvent)
    assert event.event_type == "frontier_strategy_candidate_created"
    assert event.source == "human"
    assert event.reviewed is False
    assert event.reviewer == "alice"
    assert event.policy_version == "single-topic-best-first-v3"
    assert event.after_json["status"] == "candidate"
    assert result["version"] == "single-topic-best-first-v3"
    assert result["status"] == "candidate"
    db.commit.assert_called_once()


def test_create_frontier_strategy_version_rejects_invalid_descriptor() -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(ValueError, match="invalid frontier strategy descriptor"):
        runner.create_frontier_strategy_version(
            db,
            name="single-topic-best-first",
            version="single-topic-best-first-v3",
            descriptor_json={"pacing_policy": {"slow_success_cooldown_seconds": -30}},
            created_by="alice",
            metadata_json=None,
        )

    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_evaluate_frontier_strategy_scorecard_summarizes_historical_attempts() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=80,
            selected_topic_score=70,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"duplicate_of_frontier_id": None},
        ),
        FrontierAttempt(
            id=2,
            crawl_job_id=1,
            url_id=2,
            status="failed",
            selected_priority=20,
            selected_topic_score=0,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"error_kind": "timeout"},
        ),
        FrontierAttempt(
            id=3,
            crawl_job_id=2,
            url_id=3,
            status="blocked",
            selected_priority=0,
            selected_topic_score=0,
            host_budget_snapshot_json={"eligible_by_domain": False},
            result_json={"status": "blocked"},
        ),
        FrontierAttempt(
            id=4,
            crawl_job_id=2,
            url_id=4,
            status="captured",
            selected_priority=40,
            selected_topic_score=0,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"duplicate_of_frontier_id": 1},
        ),
    ]
    db.query.return_value = _query_with_rows(attempts)

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 4,
                "minimum_labeled_outcomes": 2,
                "metrics": [
                    "topic_hit_rate",
                    "capture_success_rate",
                    "mean_selected_priority",
                    "host_budget_block_rate",
                    "duplicate_suppression_rate",
                ],
            }
        },
    )

    assert result == {
        "strategy": {
            "name": "single-topic-best-first",
            "version": "single-topic-best-first-v1",
        },
        "evaluation_policy": {
            "source": "historical_frontier_attempts",
            "comparison_mode": "shadow-replay",
            "baseline_strategy_version": "single-topic-best-first-v1",
            "lookback_attempts": 4,
            "minimum_labeled_outcomes": 2,
            "metrics": [
                "topic_hit_rate",
                "capture_success_rate",
                "mean_selected_priority",
                "host_budget_block_rate",
                "duplicate_suppression_rate",
            ],
            "auto_activation": False,
        },
        "counts": {
            "attempts": 4,
            "labeled_outcomes": 3,
            "captured": 2,
            "failed": 1,
            "host_budget_blocked": 1,
            "duplicate_suppressed": 1,
            "topic_hits": 1,
            "discovery_hits": 0,
            "discovered_urls": 0,
            "discovery_evidence_attempts": 0,
            "saved_information_summary_attempts": 0,
            "saved_information_hits": 0,
            "saved_records": 0,
            "structured_fields": 0,
            "saved_identity_evidence_attempts": 0,
            "saved_identity_digests": 0,
            "search_index_matchable_attempts": 0,
            "search_index_hits": 0,
            "search_index_documents": 0,
            "readable_search_index_hits": 0,
            "readable_search_index_documents": 0,
            "low_noise_search_index_hits": 0,
            "low_noise_search_index_documents": 0,
            "search_index_quality_evidence_hits": 0,
            "search_index_quality_evidence_documents": 0,
        },
        "metrics": {
            "topic_hit_rate": 0.25,
            "capture_success_rate": 0.5,
            "mean_selected_priority": 35.0,
            "host_budget_block_rate": 0.25,
            "duplicate_suppression_rate": 0.25,
        },
        "evidence_coverage": {
            "profile": "frontier-strategy-scorecard-evidence-coverage-v1",
            "discovery": {
                "covered_attempts": 0,
                "missing_attempts": 4,
                "coverage_rate": 0.0,
                "denominator": "attempts",
            },
            "saved_information": {
                "covered_attempts": 0,
                "missing_attempts": 4,
                "coverage_rate": 0.0,
                "denominator": "attempts",
            },
            "search_index_matchable": {
                "covered_attempts": 0,
                "missing_attempts": 4,
                "coverage_rate": 0.0,
                "denominator": "attempts",
            },
            "search_index_quality_evidence": {
                "covered_attempts": 0,
                "missing_attempts": 0,
                "coverage_rate": 0.0,
                "denominator": "search_index_matchable_attempts",
            },
        },
        "evidence_gaps": [
            {
                "evidence": "discovery",
                "reason": "missing_discovery_evidence",
                "missing_attempts": 4,
                "coverage_rate": 0.0,
                "denominator": "attempts",
            },
            {
                "evidence": "saved_information",
                "reason": "missing_saved_information_summary",
                "missing_attempts": 4,
                "coverage_rate": 0.0,
                "denominator": "attempts",
            },
            {
                "evidence": "search_index_matchable",
                "reason": "missing_capture_search_index_key",
                "missing_attempts": 4,
                "coverage_rate": 0.0,
                "denominator": "attempts",
            },
        ],
        "quality_yield_policy": {
            "readable_search_index_signal": "readability_signal.is_probably_readable",
            "low_noise_template_noise_ratio_max": 0.25,
            "source": "capture_search_documents.indexed_fields_json.readable_text_extraction",
        },
        "shadow_replay": {
            "status": "available",
            "comparison_mode": "shadow-replay",
            "baseline_strategy_version": "single-topic-best-first-v1",
            "candidate_strategy_version": "single-topic-best-first-v1",
            "source": "historical_frontier_attempts",
            "evaluated_attempts": 3,
            "skipped_attempts": 1,
            "improved_attempts": 0,
            "regressed_attempts": 0,
            "unchanged_attempts": 3,
            "mean_baseline_score": -263.3333,
            "mean_candidate_score": -263.3333,
            "mean_score_delta": 0.0,
            "limitations": [
                "selected_attempt_only",
                "no_full_candidate_set_replay",
                "no_fetch_side_effect_replay",
            ],
        },
        "candidate_snapshot_replay": {
            "status": "insufficient_evidence",
            "comparison_mode": "shadow-replay",
            "baseline_strategy_version": "single-topic-best-first-v1",
            "candidate_strategy_version": "single-topic-best-first-v1",
            "source": "frontier_attempts.result_json.frontier_decision_audit.candidate_snapshot",
            "total_decisions": 0,
            "evaluated_decisions": 0,
            "skipped_decisions": 0,
            "replay_coverage_rate": 0.0,
            "skipped_decision_rate": 0.0,
            "skipped_reasons": {},
            "truncated_snapshots": 0,
            "truncated_snapshot_rate": 0.0,
            "baseline_selected_url_changes": 0,
            "baseline_selected_url_change_rate": 0.0,
            "candidate_selected_url_changes": 0,
            "candidate_selected_url_change_rate": 0.0,
            "changed_decisions": 0,
            "changed_decision_rate": 0.0,
            "unchanged_decisions": 0,
            "unchanged_decision_rate": 0.0,
            "mean_baseline_top_score": 0.0,
            "mean_candidate_top_score": 0.0,
            "mean_top_score_delta": 0.0,
            "limitations": [
                "bounded_candidate_snapshot_only",
                "no_full_candidate_set_replay",
                "no_fetch_side_effect_replay",
            ],
        },
        "eligible_for_activation": True,
        "activation_blockers": [],
    }


def test_topic_calibration_drift_profile_summarizes_labels_without_urls() -> None:
    runner = FrontierRunner()
    rows = [
        (
            TopicPageLabelRecord(id=6, url_id=6, label=TopicPageLabel.IRRELEVANT),
            _url(url_id=6, original_url="https://example.com/noise-2", path="/noise-2"),
            TopicFrontierState(
                id=6,
                url_id=6,
                topic_score=82,
                uncertainty_score=12,
                score_breakdown_json={"scorer_version": "topic-link-rule-v2"},
            ),
        ),
        (
            TopicPageLabelRecord(id=5, url_id=5, label=TopicPageLabel.WEAK),
            _url(url_id=5, original_url="https://example.com/weak", path="/weak"),
            TopicFrontierState(
                id=5,
                url_id=5,
                topic_score=56,
                uncertainty_score=30,
                score_breakdown_json={"scorer_version": "topic-link-rule-v2"},
            ),
        ),
        (
            TopicPageLabelRecord(id=4, url_id=4, label=TopicPageLabel.STRONG),
            _url(url_id=4, original_url="https://example.com/strong", path="/strong"),
            TopicFrontierState(
                id=4,
                url_id=4,
                topic_score=88,
                uncertainty_score=8,
                score_breakdown_json={"scorer_version": "topic-link-rule-v1"},
            ),
        ),
        (
            TopicPageLabelRecord(id=3, url_id=3, label=TopicPageLabel.IRRELEVANT),
            _url(url_id=3, original_url="https://example.com/noise", path="/noise"),
            TopicFrontierState(
                id=3,
                url_id=3,
                topic_score=12,
                uncertainty_score=70,
                score_breakdown_json={"scorer_version": "topic-link-rule-v1"},
            ),
        ),
    ]
    db = Mock()
    db.query.return_value = _query_with_rows(rows)

    result = runner.topic_calibration_drift_profile(db, limit=10)

    assert result["profile"] == "evidently-river-inspired-topic-calibration-drift-profile-v1"
    assert result["counts"] == {
        "input_labels": 4,
        "profiled_labels": 4,
        "unprofiled_labels": 0,
        "positive_labels": 2,
        "negative_labels": 2,
    }
    assert result["label_counts"] == {"strong": 1, "weak": 1, "irrelevant": 2}
    assert result["scorer_version_counts"] == {"topic-link-rule-v1": 2, "topic-link-rule-v2": 2}
    assert result["calibration"]["confusion"] == {
        "true_positive": 2,
        "false_positive": 1,
        "true_negative": 1,
        "false_negative": 0,
    }
    assert result["calibration"]["precision"] == 0.667
    assert result["calibration"]["recall"] == 1.0
    assert result["score_buckets"]["80-100"] == {"strong": 1, "weak": 0, "irrelevant": 1}
    assert result["window_drift"]["reference_window"]["label_count"] == 2
    assert result["window_drift"]["current_window"]["label_count"] == 2
    assert result["window_drift"]["mean_topic_score_delta"] == 19.0
    assert result["drift_flags"] == []
    assert "https://example.com/strong" not in str(result)


def test_evaluate_frontier_strategy_scorecard_does_not_count_non_budget_block_as_host_budget_block() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="blocked",
            selected_priority=0,
            selected_topic_score=0,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"reason": "robots-crawl-delay"},
        )
    ]
    db.query.return_value = _query_with_rows(attempts)

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={"evaluation_policy": {"lookback_attempts": 1, "minimum_labeled_outcomes": 1}},
    )

    assert result["counts"]["host_budget_blocked"] == 0
    assert result["metrics"]["host_budget_block_rate"] == 0.0
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["minimum_labeled_outcomes_not_met"]


def test_evaluate_frontier_strategy_scorecard_summarizes_saved_information_yield() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=80,
            selected_topic_score=70,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={
                "saved_information_summary": {
                    "saved_record_count": 2,
                    "structured_field_count": 3,
                }
            },
        ),
        FrontierAttempt(
            id=2,
            crawl_job_id=1,
            url_id=2,
            status="captured",
            selected_priority=60,
            selected_topic_score=40,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={
                "saved_information_summary": {
                    "saved_record_count": 0,
                    "structured_field_count": 1,
                }
            },
        ),
        FrontierAttempt(
            id=3,
            crawl_job_id=1,
            url_id=3,
            status="failed",
            selected_priority=10,
            selected_topic_score=0,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"error_kind": "timeout"},
        ),
    ]
    db.query.return_value = _query_with_rows(attempts)

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 3,
                "minimum_labeled_outcomes": 1,
                "metrics": [
                    "saved_information_hit_rate",
                    "mean_saved_record_count",
                    "mean_structured_field_count",
                ],
            }
        },
    )

    assert result["counts"]["saved_information_hits"] == 2
    assert result["counts"]["saved_records"] == 2
    assert result["counts"]["structured_fields"] == 4
    assert result["metrics"] == {
        "saved_information_hit_rate": 0.6667,
        "mean_saved_record_count": 0.6667,
        "mean_structured_field_count": 1.3333,
    }


def test_evaluate_frontier_strategy_scorecard_summarizes_saved_record_identity_evidence() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=80,
            selected_topic_score=70,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={
                "saved_information_summary": {
                    "saved_record_count": 2,
                    "structured_field_count": 5,
                    "record_identity_evidence": {
                        "profile": "airbyte-singer-inspired-saved-record-identity-v1",
                        "identity_digest_count": 2,
                    },
                }
            },
        ),
        FrontierAttempt(
            id=2,
            crawl_job_id=1,
            url_id=2,
            status="captured",
            selected_priority=60,
            selected_topic_score=40,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={
                "saved_information_summary": {
                    "saved_record_count": 1,
                    "structured_field_count": 3,
                }
            },
        ),
        FrontierAttempt(
            id=3,
            crawl_job_id=1,
            url_id=3,
            status="failed",
            selected_priority=10,
            selected_topic_score=0,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"error_kind": "timeout"},
        ),
    ]
    db.query.return_value = _query_with_rows(attempts)

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 3,
                "minimum_labeled_outcomes": 1,
                "metrics": [
                    "saved_identity_evidence_hit_rate",
                    "mean_saved_identity_digest_count",
                ],
            }
        },
    )

    assert result["counts"]["saved_identity_evidence_attempts"] == 1
    assert result["counts"]["saved_identity_digests"] == 2
    assert result["metrics"] == {
        "saved_identity_evidence_hit_rate": 0.3333,
        "mean_saved_identity_digest_count": 0.6667,
    }


def test_evaluate_frontier_strategy_scorecard_summarizes_discovery_yield() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=80,
            selected_topic_score=70,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"discovered_count": 3},
        ),
        FrontierAttempt(
            id=2,
            crawl_job_id=1,
            url_id=2,
            status="captured",
            selected_priority=60,
            selected_topic_score=40,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"saved_information_summary": {"discovered_count": 2}},
        ),
        FrontierAttempt(
            id=3,
            crawl_job_id=1,
            url_id=3,
            status="failed",
            selected_priority=10,
            selected_topic_score=0,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"error_kind": "timeout"},
        ),
    ]
    db.query.return_value = _query_with_rows(attempts)

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 3,
                "minimum_labeled_outcomes": 1,
                "metrics": [
                    "discovery_hit_rate",
                    "mean_discovered_url_count",
                ],
            }
        },
    )

    assert result["counts"]["discovery_hits"] == 2
    assert result["counts"]["discovered_urls"] == 5
    assert result["metrics"] == {
        "discovery_hit_rate": 0.6667,
        "mean_discovered_url_count": 1.6667,
    }


def test_evaluate_frontier_strategy_scorecard_summarizes_search_index_yield() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=80,
            selected_topic_score=70,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"capture_kind": "get", "capture_id": 101},
        ),
        FrontierAttempt(
            id=2,
            crawl_job_id=1,
            url_id=2,
            status="captured",
            selected_priority=60,
            selected_topic_score=40,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"capture_kind": "post", "capture_id": 202},
        ),
        FrontierAttempt(
            id=3,
            crawl_job_id=1,
            url_id=3,
            status="failed",
            selected_priority=10,
            selected_topic_score=0,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"error_kind": "timeout"},
        ),
    ]
    search_documents = [
        CaptureSearchDocument(capture_kind="get", capture_id=101, url_id=1, document="indexed get"),
        CaptureSearchDocument(capture_kind="post", capture_id=202, url_id=2, document="indexed post"),
    ]
    attempts_query = _query_with_rows(attempts)
    search_documents_query = _query_with_rows(search_documents)

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        if model is CaptureSearchDocument:
            return search_documents_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 3,
                "minimum_labeled_outcomes": 1,
                "metrics": [
                    "search_index_hit_rate",
                    "mean_search_index_document_count",
                ],
            }
        },
    )

    assert result["counts"]["search_index_hits"] == 2
    assert result["counts"]["search_index_documents"] == 2
    assert result["metrics"] == {
        "search_index_hit_rate": 0.6667,
        "mean_search_index_document_count": 0.6667,
    }


def test_evaluate_frontier_strategy_scorecard_summarizes_readable_search_index_yield() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=80,
            selected_topic_score=70,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"capture_kind": "get", "capture_id": 101},
        ),
        FrontierAttempt(
            id=2,
            crawl_job_id=1,
            url_id=2,
            status="captured",
            selected_priority=60,
            selected_topic_score=40,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"capture_kind": "post", "capture_id": 202},
        ),
        FrontierAttempt(
            id=3,
            crawl_job_id=1,
            url_id=3,
            status="failed",
            selected_priority=10,
            selected_topic_score=0,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"error_kind": "timeout"},
        ),
    ]
    search_documents = [
        CaptureSearchDocument(
            capture_kind="get",
            capture_id=101,
            url_id=1,
            document="readable indexed get",
            indexed_fields_json={
                "readable_text_extraction": {
                    "readability_signal": {
                        "is_probably_readable": True,
                    }
                }
            },
        ),
        CaptureSearchDocument(
            capture_kind="post",
            capture_id=202,
            url_id=2,
            document="noisy indexed post",
            indexed_fields_json={
                "readable_text_extraction": {
                    "readability_signal": {
                        "is_probably_readable": False,
                    }
                }
            },
        ),
    ]
    attempts_query = _query_with_rows(attempts)
    search_documents_query = _query_with_rows(search_documents)

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        if model is CaptureSearchDocument:
            return search_documents_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 3,
                "minimum_labeled_outcomes": 1,
                "metrics": [
                    "readable_search_index_hit_rate",
                    "mean_readable_search_index_document_count",
                ],
            }
        },
    )

    assert result["counts"]["readable_search_index_hits"] == 1
    assert result["counts"]["readable_search_index_documents"] == 1
    assert result["counts"]["search_index_quality_evidence_hits"] == 2
    assert result["counts"]["search_index_quality_evidence_documents"] == 2
    assert result["metrics"] == {
        "readable_search_index_hit_rate": 0.3333,
        "mean_readable_search_index_document_count": 0.3333,
    }


def test_evaluate_frontier_strategy_scorecard_summarizes_low_noise_search_index_yield() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=80,
            selected_topic_score=70,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"capture_kind": "get", "capture_id": 101},
        ),
        FrontierAttempt(
            id=2,
            crawl_job_id=1,
            url_id=2,
            status="captured",
            selected_priority=60,
            selected_topic_score=40,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"capture_kind": "post", "capture_id": 202},
        ),
        FrontierAttempt(
            id=3,
            crawl_job_id=1,
            url_id=3,
            status="failed",
            selected_priority=10,
            selected_topic_score=0,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"error_kind": "timeout"},
        ),
    ]
    search_documents = [
        CaptureSearchDocument(
            capture_kind="get",
            capture_id=101,
            url_id=1,
            document="low noise indexed get",
            indexed_fields_json={
                "readable_text_extraction": {
                    "readability_signal": {
                        "template_noise_ratio": 0.2,
                    }
                }
            },
        ),
        CaptureSearchDocument(
            capture_kind="post",
            capture_id=202,
            url_id=2,
            document="high noise indexed post",
            indexed_fields_json={
                "readable_text_extraction": {
                    "readability_signal": {
                        "template_noise_ratio": 0.8,
                    }
                }
            },
        ),
    ]
    attempts_query = _query_with_rows(attempts)
    search_documents_query = _query_with_rows(search_documents)

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        if model is CaptureSearchDocument:
            return search_documents_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 3,
                "minimum_labeled_outcomes": 1,
                "metrics": [
                    "low_noise_search_index_hit_rate",
                    "mean_low_noise_search_index_document_count",
                ],
            }
        },
    )

    assert result["counts"]["low_noise_search_index_hits"] == 1
    assert result["counts"]["low_noise_search_index_documents"] == 1
    assert result["quality_yield_policy"] == {
        "readable_search_index_signal": "readability_signal.is_probably_readable",
        "low_noise_template_noise_ratio_max": 0.25,
        "source": "capture_search_documents.indexed_fields_json.readable_text_extraction",
    }
    assert result["metrics"] == {
        "low_noise_search_index_hit_rate": 0.3333,
        "mean_low_noise_search_index_document_count": 0.3333,
    }


def test_evaluate_frontier_strategy_scorecard_reports_yield_evidence_coverage() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=80,
            selected_topic_score=70,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={
                "discovered_count": 0,
                "saved_information_summary": {"saved_record_count": 0},
                "capture_kind": "get",
                "capture_id": 101,
            },
        ),
        FrontierAttempt(
            id=2,
            crawl_job_id=1,
            url_id=2,
            status="captured",
            selected_priority=60,
            selected_topic_score=40,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"saved_information_summary": {"discovered_count": 2, "structured_field_count": 1}},
        ),
        FrontierAttempt(
            id=3,
            crawl_job_id=1,
            url_id=3,
            status="failed",
            selected_priority=10,
            selected_topic_score=0,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={"capture_kind": "post", "capture_id": 202},
        ),
    ]
    attempts_query = _query_with_rows(attempts)
    search_documents_query = _query_with_rows([])

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        if model is CaptureSearchDocument:
            return search_documents_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 3,
                "minimum_labeled_outcomes": 1,
            }
        },
    )

    assert result["counts"]["discovery_evidence_attempts"] == 2
    assert result["counts"]["saved_information_summary_attempts"] == 2
    assert result["counts"]["search_index_matchable_attempts"] == 2
    assert result["counts"]["search_index_quality_evidence_hits"] == 0
    assert result["counts"]["search_index_quality_evidence_documents"] == 0
    assert result["evidence_coverage"] == {
        "profile": "frontier-strategy-scorecard-evidence-coverage-v1",
        "discovery": {
            "covered_attempts": 2,
            "missing_attempts": 1,
            "coverage_rate": 0.6667,
            "denominator": "attempts",
        },
        "saved_information": {
            "covered_attempts": 2,
            "missing_attempts": 1,
            "coverage_rate": 0.6667,
            "denominator": "attempts",
        },
        "search_index_matchable": {
            "covered_attempts": 2,
            "missing_attempts": 1,
            "coverage_rate": 0.6667,
            "denominator": "attempts",
        },
        "search_index_quality_evidence": {
            "covered_attempts": 0,
            "missing_attempts": 2,
            "coverage_rate": 0.0,
            "denominator": "search_index_matchable_attempts",
        },
    }
    assert result["evidence_gaps"] == [
        {
            "evidence": "discovery",
            "reason": "missing_discovery_evidence",
            "missing_attempts": 1,
            "coverage_rate": 0.6667,
            "denominator": "attempts",
        },
        {
            "evidence": "saved_information",
            "reason": "missing_saved_information_summary",
            "missing_attempts": 1,
            "coverage_rate": 0.6667,
            "denominator": "attempts",
        },
        {
            "evidence": "search_index_matchable",
            "reason": "missing_capture_search_index_key",
            "missing_attempts": 1,
            "coverage_rate": 0.6667,
            "denominator": "attempts",
        },
        {
            "evidence": "search_index_quality_evidence",
            "reason": "missing_search_index_quality_evidence",
            "missing_attempts": 2,
            "coverage_rate": 0.0,
            "denominator": "search_index_matchable_attempts",
        },
    ]


def test_evaluate_frontier_strategy_scorecard_includes_shadow_replay_score_comparison() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=15,
            host_budget_snapshot_json={
                "eligible_by_domain": True,
                "rolling_yield_score": 40,
            },
            result_json={"duplicate_of_frontier_id": None},
        ),
        FrontierAttempt(
            id=2,
            crawl_job_id=1,
            url_id=2,
            status="failed",
            selected_priority=90,
            selected_topic_score=0,
            selected_uncertainty_score=20,
            host_budget_snapshot_json={
                "eligible_by_domain": True,
                "rolling_yield_score": -80,
            },
            result_json={"error_kind": "timeout"},
        ),
        FrontierAttempt(
            id=3,
            crawl_job_id=1,
            url_id=3,
            status="blocked",
            selected_priority=50,
            selected_topic_score=50,
            selected_uncertainty_score=50,
            host_budget_snapshot_json={"eligible_by_domain": False},
            result_json={"reason": "host_budget"},
        ),
    ]
    db.query.return_value = _query_with_rows(attempts)

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["domain_eligibility", "topic_score", "branch_yield_adjustment"],
            "evaluation_policy": {
                "lookback_attempts": 3,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-v4",
    )

    assert result["shadow_replay"] == {
        "status": "available",
        "comparison_mode": "shadow-replay",
        "baseline_strategy_version": "single-topic-best-first-v1",
        "candidate_strategy_version": "single-topic-best-first-v4",
        "source": "historical_frontier_attempts",
        "evaluated_attempts": 2,
        "skipped_attempts": 1,
        "improved_attempts": 0,
        "regressed_attempts": 2,
        "unchanged_attempts": 0,
        "mean_baseline_score": 105.0,
        "mean_candidate_score": 32.5,
        "mean_score_delta": -72.5,
        "limitations": [
            "selected_attempt_only",
            "no_full_candidate_set_replay",
            "no_fetch_side_effect_replay",
        ],
    }


def test_evaluate_frontier_strategy_scorecard_rejects_unsupported_replay_baseline_version() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=15,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 20,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 5,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        )
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
                "baseline_strategy_version": "single-topic-best-first-v99",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["shadow_replay"] == {
        "status": "not_applicable",
        "comparison_mode": "shadow-replay",
        "baseline_strategy_version": "single-topic-best-first-v99",
        "supported_baseline_strategy_version": "single-topic-best-first-v1",
        "reason": "unsupported_baseline_strategy_version",
    }
    assert result["candidate_snapshot_replay"] == {
        "status": "not_applicable",
        "comparison_mode": "shadow-replay",
        "baseline_strategy_version": "single-topic-best-first-v99",
        "supported_baseline_strategy_version": "single-topic-best-first-v1",
        "reason": "unsupported_baseline_strategy_version",
    }
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_unsupported_baseline"]


def test_evaluate_frontier_strategy_scorecard_blocks_changed_ranking_when_replay_mode_is_not_shadow_replay() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=15,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    attempts_query = _query_with_rows(attempts)

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "offline-scorecard",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["shadow_replay"] == {
        "status": "not_applicable",
        "comparison_mode": "offline-scorecard",
        "reason": "comparison_mode_not_shadow_replay",
    }
    assert result["candidate_snapshot_replay"] == {
        "status": "not_applicable",
        "comparison_mode": "offline-scorecard",
        "reason": "comparison_mode_not_shadow_replay",
    }
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_comparison_mode_not_shadow_replay"]


def test_evaluate_frontier_strategy_scorecard_replays_bounded_candidate_snapshots() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/baseline",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/baseline"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/baseline",
                            "status": "queued",
                            "suggested_priority": 20,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 5,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/candidate",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 10,
                            "topic_uncertainty_score": 30,
                            "should_render": True,
                        },
                    ],
                    "limit": 25,
                    "truncated": True,
                },
            },
            counts_json={},
            result_json={},
        ),
        FrontierDecisionEvidence(
            id=2,
            decision_kind="run_next",
            status="captured",
            selected_url_id=2,
            selected_url="https://example.com/missing-snapshot",
            selected_status="queued",
            decision_json={"selected": {"url": "https://example.com/missing-snapshot"}},
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 2,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"] == {
        "status": "available",
        "comparison_mode": "shadow-replay",
        "baseline_strategy_version": "single-topic-best-first-v1",
        "candidate_strategy_version": "single-topic-best-first-priority-render",
        "source": "frontier_attempts.result_json.frontier_decision_audit.candidate_snapshot",
        "total_decisions": 2,
        "evaluated_decisions": 1,
        "skipped_decisions": 1,
        "replay_coverage_rate": 0.5,
        "skipped_decision_rate": 0.5,
        "skipped_reasons": {"missing_candidate_snapshot": 1},
        "truncated_snapshots": 1,
        "truncated_snapshot_rate": 0.5,
        "baseline_selected_url_changes": 0,
        "baseline_selected_url_change_rate": 0.0,
        "candidate_selected_url_changes": 1,
        "candidate_selected_url_change_rate": 1.0,
        "changed_decisions": 1,
        "changed_decision_rate": 1.0,
        "unchanged_decisions": 0,
        "unchanged_decision_rate": 0.0,
        "mean_baseline_top_score": 225.0,
        "mean_candidate_top_score": 91.0,
        "mean_top_score_delta": -134.0,
        "limitations": [
            "bounded_candidate_snapshot_only",
            "no_full_candidate_set_replay",
            "no_fetch_side_effect_replay",
        ],
    }


def test_evaluate_frontier_strategy_scorecard_blocks_activation_when_changed_ranking_lacks_snapshot_replay() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/missing-snapshot",
            selected_status="queued",
            decision_json={"selected": {"url": "https://example.com/missing-snapshot"}},
            counts_json={},
            result_json={},
        )
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "topic_score"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-v4",
    )

    assert result["candidate_snapshot_replay"]["status"] == "insufficient_evidence"
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_evidence_missing"]


def test_evaluate_frontier_strategy_scorecard_blocks_activation_when_changed_ranking_uses_truncated_snapshots() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/baseline",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/baseline"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/baseline",
                            "status": "queued",
                            "suggested_priority": 20,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 5,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/candidate",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 10,
                            "topic_uncertainty_score": 30,
                            "should_render": True,
                        },
                    ],
                    "limit": 2,
                    "truncated": True,
                },
            },
            counts_json={},
            result_json={},
        )
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["truncated_snapshots"] == 1
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_truncated"]


def test_evaluate_frontier_strategy_scorecard_counts_string_true_truncated_snapshots() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/baseline",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/baseline"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/baseline",
                            "status": "queued",
                            "suggested_priority": 20,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 5,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": " true ",
                },
            },
            counts_json={},
            result_json={},
        )
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["truncated_snapshots"] == 1
    assert result["candidate_snapshot_replay"]["truncated_snapshot_rate"] == 1.0
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_truncated"]


def test_evaluate_frontier_strategy_scorecard_blocks_activation_when_changed_ranking_has_partial_snapshot_replay() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/baseline",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/baseline"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/baseline",
                            "status": "queued",
                            "suggested_priority": 20,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 5,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/candidate",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 10,
                            "topic_uncertainty_score": 30,
                            "should_render": True,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
        FrontierDecisionEvidence(
            id=2,
            decision_kind="run_next",
            status="captured",
            selected_url_id=2,
            selected_url="https://example.com/missing-snapshot",
            selected_status="queued",
            decision_json={"selected": {"url": "https://example.com/missing-snapshot"}},
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 2,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_reasons"] == {"missing_candidate_snapshot": 1}
    assert result["candidate_snapshot_replay"]["truncated_snapshots"] == 0
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_incomplete"]


def test_evaluate_frontier_strategy_scorecard_blocks_activation_when_baseline_snapshot_replay_mismatches_live_selection() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 10,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/replayed-baseline",
                            "status": "queued",
                            "suggested_priority": 10,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        )
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["truncated_snapshots"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 1
    assert result["candidate_snapshot_replay"]["baseline_selected_url_change_rate"] == 1.0
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_baseline_mismatch"]


def test_evaluate_frontier_strategy_scorecard_treats_missing_selected_url_as_incomplete_snapshot_replay() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/other",
                            "status": "queued",
                            "suggested_priority": 10,
                            "topic_hit_score": 10,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
        FrontierDecisionEvidence(
            id=2,
            decision_kind="run_next",
            status="captured",
            selected_url_id=None,
            selected_url=None,
            selected_status=None,
            decision_json={
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/unknown-live-selection",
                            "status": "queued",
                            "suggested_priority": 80,
                            "topic_hit_score": 160,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 2,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 1
    assert result["candidate_snapshot_replay"]["replay_coverage_rate"] == 0.5
    assert result["candidate_snapshot_replay"]["skipped_reasons"] == {"missing_selected_url": 1}
    assert result["candidate_snapshot_replay"]["truncated_snapshots"] == 0
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_incomplete"]


def test_evaluate_frontier_strategy_scorecard_counts_truncated_snapshot_when_replay_is_skipped() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
        FrontierDecisionEvidence(
            id=2,
            decision_kind="run_next",
            status="captured",
            selected_url_id=None,
            selected_url=None,
            selected_status=None,
            decision_json={
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/unknown-live-selection",
                            "status": "queued",
                            "suggested_priority": 80,
                            "topic_hit_score": 160,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 1,
                    "truncated": True,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 2,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_reasons"] == {"missing_selected_url": 1}
    assert result["candidate_snapshot_replay"]["truncated_snapshots"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decision_rate"] == 0.5
    assert result["candidate_snapshot_replay"]["truncated_snapshot_rate"] == 0.5
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == [
        "candidate_snapshot_replay_truncated",
        "candidate_snapshot_replay_incomplete",
    ]


def test_evaluate_frontier_strategy_scorecard_treats_blank_selected_url_as_incomplete_snapshot_replay() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
        FrontierDecisionEvidence(
            id=2,
            decision_kind="run_next",
            status="captured",
            selected_url_id=2,
            selected_url=None,
            selected_status="queued",
            decision_json={
                "selected": {"url": "   "},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/fallback-selected",
                            "status": "queued",
                            "suggested_priority": 80,
                            "topic_hit_score": 160,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 2,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 1
    assert result["candidate_snapshot_replay"]["replay_coverage_rate"] == 0.5
    assert result["candidate_snapshot_replay"]["skipped_reasons"] == {"missing_selected_url": 1}
    assert result["candidate_snapshot_replay"]["truncated_snapshots"] == 0
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_incomplete"]


def test_evaluate_frontier_strategy_scorecard_treats_non_fetchable_selected_url_as_incomplete_replay() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
        FrontierDecisionEvidence(
            id=2,
            decision_kind="run_next",
            status="captured",
            selected_url_id=2,
            selected_url="mailto:tips@example.com",
            selected_status="queued",
            decision_json={
                "selected": {"url": "mailto:tips@example.com"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/fallback-selected",
                            "status": "queued",
                            "suggested_priority": 80,
                            "topic_hit_score": 160,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 2,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 1
    assert result["candidate_snapshot_replay"]["replay_coverage_rate"] == 0.5
    assert result["candidate_snapshot_replay"]["skipped_reasons"] == {"non_fetchable_selected_url": 1}
    assert result["candidate_snapshot_replay"]["truncated_snapshots"] == 0
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_incomplete"]


def test_compare_frontier_strategy_scorecards_ranks_eligible_candidates_by_quality() -> None:
    class ScorecardRunner(FrontierRunner):
        def evaluate_frontier_strategy_scorecard(self, db, *, descriptor_json, name="single-topic-best-first", version="single-topic-best-first-v1"):
            scorecards = {
                "candidate-a": {
                    "strategy": {"name": name, "version": version},
                    "metrics": {
                        "topic_hit_rate": 0.5,
                        "capture_success_rate": 0.9,
                        "discovery_hit_rate": 0.2,
                        "low_noise_search_index_hit_rate": 0.1,
                    },
                    "eligible_for_activation": True,
                    "activation_blockers": [],
                },
                "candidate-b": {
                    "strategy": {"name": name, "version": version},
                    "metrics": {
                        "topic_hit_rate": 0.7,
                        "capture_success_rate": 0.8,
                        "discovery_hit_rate": 0.4,
                        "low_noise_search_index_hit_rate": 0.3,
                    },
                    "eligible_for_activation": True,
                    "activation_blockers": [],
                },
                "candidate-c": {
                    "strategy": {"name": name, "version": version},
                    "metrics": {
                        "topic_hit_rate": 0.9,
                        "capture_success_rate": 1.0,
                        "discovery_hit_rate": 0.9,
                        "low_noise_search_index_hit_rate": 0.9,
                    },
                    "eligible_for_activation": False,
                    "activation_blockers": ["candidate_snapshot_replay_truncated"],
                },
            }
            return scorecards[version]

    result = ScorecardRunner().compare_frontier_strategy_scorecards(
        Mock(),
        candidates=[
            {"version": "candidate-a", "descriptor": {"ranking_factors": ["topic_score"]}},
            {"version": "candidate-b", "descriptor": {"ranking_factors": ["topic_score", "path_priority"]}},
            {"version": "candidate-c", "descriptor": {"ranking_factors": ["path_priority"]}},
        ],
    )

    assert result["profile"] == "frontier-strategy-comparison-v1"
    assert result["compared_count"] == 3
    assert result["recommended_strategy"] == {"name": "single-topic-best-first", "version": "candidate-b"}
    assert [item["strategy"]["version"] for item in result["items"]] == ["candidate-b", "candidate-a", "candidate-c"]
    assert result["items"][0]["comparison_rank"] == 1
    assert result["items"][0]["comparison_score"] > result["items"][1]["comparison_score"]


def test_compare_frontier_strategy_scorecards_requires_candidate_list() -> None:
    with pytest.raises(ValueError, match="strategy comparison candidates must be a non-empty list"):
        FrontierRunner().compare_frontier_strategy_scorecards(Mock(), candidates=[])


def test_evaluate_frontier_strategy_scorecard_treats_malformed_selected_url_as_incomplete_replay() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
        FrontierDecisionEvidence(
            id=2,
            decision_kind="run_next",
            status="captured",
            selected_url_id=2,
            selected_url="https://example.com:bad/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com:bad/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/fallback-selected",
                            "status": "queued",
                            "suggested_priority": 80,
                            "topic_hit_score": 160,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 2,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 1
    assert result["candidate_snapshot_replay"]["replay_coverage_rate"] == 0.5
    assert result["candidate_snapshot_replay"]["skipped_reasons"] == {"non_fetchable_selected_url": 1}
    assert result["candidate_snapshot_replay"]["truncated_snapshots"] == 0
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_incomplete"]


def test_evaluate_frontier_strategy_scorecard_treats_url_less_snapshot_items_as_incomplete_replay() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
        FrontierDecisionEvidence(
            id=2,
            decision_kind="run_next",
            status="captured",
            selected_url_id=2,
            selected_url="https://example.com/url-less-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/url-less-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "status": "queued",
                            "suggested_priority": 80,
                            "topic_hit_score": 160,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 2,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 1
    assert result["candidate_snapshot_replay"]["replay_coverage_rate"] == 0.5
    assert result["candidate_snapshot_replay"]["skipped_reasons"] == {
        "no_selectable_candidate_snapshot_items": 1
    }
    assert result["candidate_snapshot_replay"]["truncated_snapshots"] == 0
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_incomplete"]


def test_evaluate_frontier_strategy_scorecard_ignores_non_fetchable_snapshot_item_urls() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "mailto:tips@example.com",
                            "status": "queued",
                            "suggested_priority": 100,
                            "topic_hit_score": 250,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 20,
                            "topic_hit_score": 70,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_ignores_malformed_snapshot_item_urls() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com:bad/not-selectable",
                            "status": "queued",
                            "suggested_priority": 100,
                            "topic_hit_score": 250,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 20,
                            "topic_hit_score": 70,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_treats_malformed_snapshot_items_as_incomplete_replay() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
        FrontierDecisionEvidence(
            id=2,
            decision_kind="run_next",
            status="captured",
            selected_url_id=2,
            selected_url="https://example.com/malformed-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/malformed-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/malformed-selected",
                            "status": "queued",
                            "suggested_priority": 80,
                            "topic_hit_score": 160,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        "not-a-snapshot-item",
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 2,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 1
    assert result["candidate_snapshot_replay"]["replay_coverage_rate"] == 0.5
    assert result["candidate_snapshot_replay"]["skipped_reasons"] == {
        "malformed_candidate_snapshot_items": 1
    }
    assert result["candidate_snapshot_replay"]["truncated_snapshots"] == 0
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_incomplete"]


def test_evaluate_frontier_strategy_scorecard_normalizes_candidate_snapshot_item_statuses() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
        FrontierDecisionEvidence(
            id=2,
            decision_kind="run_next",
            status="captured",
            selected_url_id=2,
            selected_url="https://example.com/nonselectable",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/nonselectable"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/blocked",
                            "status": " Blocked ",
                            "suggested_priority": 95,
                            "topic_hit_score": 250,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/suppressed",
                            "status": "SUPPRESSED",
                            "suggested_priority": 90,
                            "topic_hit_score": 240,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 2,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 1
    assert result["candidate_snapshot_replay"]["replay_coverage_rate"] == 0.5
    assert result["candidate_snapshot_replay"]["skipped_reasons"] == {
        "no_selectable_candidate_snapshot_items": 1
    }
    assert result["eligible_for_activation"] is False
    assert result["activation_blockers"] == ["candidate_snapshot_replay_incomplete"]


def test_evaluate_frontier_strategy_scorecard_ignores_non_selectable_snapshot_statuses() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/retired",
                            "status": "retired",
                            "suggested_priority": 95,
                            "topic_hit_score": 250,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 20,
                            "topic_hit_score": 70,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0


def test_evaluate_frontier_strategy_scorecard_ignores_snapshot_items_ineligible_by_domain() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/domain-blocked",
                            "status": "queued",
                            "eligible_by_domain": False,
                            "suggested_priority": 95,
                            "topic_hit_score": 250,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "eligible_by_domain": True,
                            "suggested_priority": 20,
                            "topic_hit_score": 70,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0


def test_evaluate_frontier_strategy_scorecard_treats_string_false_snapshot_domain_eligibility_as_hard_gate() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/domain-blocked",
                            "status": "queued",
                            "eligible_by_domain": " false ",
                            "suggested_priority": 95,
                            "topic_hit_score": 250,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "eligible_by_domain": True,
                            "suggested_priority": 20,
                            "topic_hit_score": 70,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0


def test_evaluate_frontier_strategy_scorecard_treats_numeric_zero_snapshot_domain_eligibility_as_hard_gate() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/domain-blocked",
                            "status": "queued",
                            "eligible_by_domain": 0,
                            "suggested_priority": 95,
                            "topic_hit_score": 250,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "eligible_by_domain": True,
                            "suggested_priority": 20,
                            "topic_hit_score": 70,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0


def test_evaluate_frontier_strategy_scorecard_treats_string_zero_snapshot_domain_eligibility_as_hard_gate() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/domain-blocked",
                            "status": "queued",
                            "eligible_by_domain": "0",
                            "suggested_priority": 95,
                            "topic_hit_score": 250,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "eligible_by_domain": True,
                            "suggested_priority": 20,
                            "topic_hit_score": 70,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0


def test_evaluate_frontier_strategy_scorecard_treats_blank_snapshot_suppression_hint_as_absent() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suppression_hint": "   ",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_treats_false_snapshot_suppression_hint_as_absent() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suppression_hint": False,
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_treats_string_false_snapshot_suppression_hint_as_absent() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suppression_hint": " false ",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_treats_numeric_zero_snapshot_suppression_hint_as_absent() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suppression_hint": 0,
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_treats_string_zero_snapshot_suppression_hint_as_absent() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suppression_hint": " 0 ",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_normalizes_candidate_snapshot_item_urls() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "  https://example.com/live-selected  ",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_compares_snapshot_urls_by_canonical_key() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://Example.com/thread/1/?utm_source=newsletter#comments",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://Example.com/thread/1/?utm_source=newsletter#comments"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/thread/1",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_ignores_snapshot_items_waiting_for_next_eligible_at() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/waiting",
                            "status": "queued",
                            "next_eligible_at": "2026-05-18T12:00:00+00:00",
                            "suggested_priority": 95,
                            "topic_hit_score": 250,
                            "topic_uncertainty_score": 0,
                            "should_render": True,
                        },
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "next_eligible_at": None,
                            "suggested_priority": 20,
                            "topic_hit_score": 70,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_treats_false_snapshot_next_eligible_at_as_absent() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "next_eligible_at": False,
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_treats_string_false_snapshot_next_eligible_at_as_absent() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "next_eligible_at": " false ",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_treats_numeric_zero_snapshot_next_eligible_at_as_absent() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "next_eligible_at": 0,
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_treats_string_zero_snapshot_next_eligible_at_as_absent() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "next_eligible_at": " 0 ",
                            "suggested_priority": 90,
                            "topic_hit_score": 200,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        }
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "ranking_factors": ["path_priority", "render_hint"],
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
        version="single-topic-best-first-priority-render",
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["skipped_decisions"] == 0
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0
    assert result["eligible_for_activation"] is True
    assert result["activation_blockers"] == []


def test_evaluate_frontier_strategy_scorecard_replays_snapshot_top_candidate_with_live_factor_order() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 1,
                            "topic_hit_score": 100,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "url": "https://example.com/high-sum-lower-topic",
                            "status": "queued",
                            "suggested_priority": 1000,
                            "topic_hit_score": 90,
                            "topic_uncertainty_score": 1000,
                            "should_render": True,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["evaluated_decisions"] == 1
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0


def test_evaluate_frontier_strategy_scorecard_falls_back_to_snapshot_url_id_for_tiebreaker() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "frontier_id": 1,
                            "url_id": 1,
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 50,
                            "topic_hit_score": 100,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "frontier_id": "   ",
                            "url_id": 2,
                            "url": "https://example.com/invalid-frontier-id",
                            "status": "queued",
                            "suggested_priority": 50,
                            "topic_hit_score": 100,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0


def test_evaluate_frontier_strategy_scorecard_ignores_fractional_snapshot_id_tiebreakers() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "frontier_id": 2,
                            "url_id": 2,
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 50,
                            "topic_hit_score": 100,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "frontier_id": 1.9,
                            "url_id": 3,
                            "url": "https://example.com/fractional-frontier-id",
                            "status": "queued",
                            "suggested_priority": 50,
                            "topic_hit_score": 100,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0


def test_evaluate_frontier_strategy_scorecard_ignores_float_snapshot_id_tiebreakers() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "frontier_id": 2,
                            "url_id": 2,
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 50,
                            "topic_hit_score": 100,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "frontier_id": 1.0,
                            "url_id": 3,
                            "url": "https://example.com/float-frontier-id",
                            "status": "queued",
                            "suggested_priority": 50,
                            "topic_hit_score": 100,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0


def test_evaluate_frontier_strategy_scorecard_ignores_boolean_snapshot_numeric_factors() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "frontier_id": 1,
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 0,
                            "topic_hit_score": 0,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "frontier_id": 2,
                            "url": "https://example.com/bool-score",
                            "status": "queued",
                            "suggested_priority": 0,
                            "topic_hit_score": True,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0


def test_evaluate_frontier_strategy_scorecard_ignores_fractional_snapshot_numeric_factors() -> None:
    runner = FrontierRunner()
    db = Mock()
    attempts = [
        FrontierAttempt(
            id=1,
            crawl_job_id=1,
            url_id=1,
            status="captured",
            selected_priority=20,
            selected_topic_score=70,
            selected_uncertainty_score=10,
            host_budget_snapshot_json={"eligible_by_domain": True},
            result_json={},
        )
    ]
    audits = [
        FrontierDecisionEvidence(
            id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=1,
            selected_url="https://example.com/live-selected",
            selected_status="queued",
            decision_json={
                "selected": {"url": "https://example.com/live-selected"},
                "candidate_snapshot": {
                    "items": [
                        {
                            "frontier_id": 1,
                            "url": "https://example.com/live-selected",
                            "status": "queued",
                            "suggested_priority": 0,
                            "topic_hit_score": 0,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                        {
                            "frontier_id": 2,
                            "url": "https://example.com/fractional-score",
                            "status": "queued",
                            "suggested_priority": 0,
                            "topic_hit_score": 1.9,
                            "topic_uncertainty_score": 0,
                            "should_render": False,
                        },
                    ],
                    "limit": 25,
                    "truncated": False,
                },
            },
            counts_json={},
            result_json={},
        ),
    ]
    attempts_query = _query_with_rows(_attempts_with_decision_evidence(attempts, audits))

    def query_for(model):
        if model is FrontierAttempt:
            return attempts_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query_for

    result = runner.evaluate_frontier_strategy_scorecard(
        db,
        descriptor_json={
            "evaluation_policy": {
                "lookback_attempts": 1,
                "minimum_labeled_outcomes": 1,
                "comparison_mode": "shadow-replay",
            },
        },
    )

    assert result["candidate_snapshot_replay"]["status"] == "available"
    assert result["candidate_snapshot_replay"]["baseline_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["candidate_selected_url_changes"] == 0
    assert result["candidate_snapshot_replay"]["changed_decisions"] == 0


def test_create_pause_resume_and_finish_crawl_job_lifecycle() -> None:
    runner = FrontierRunner()
    db = Mock()

    created = runner.create_crawl_job(
        db,
        name="topic-run",
        topic="maria-sama",
        objective="find relevant pages",
        seed_urls=["https://example.com/start"],
    )

    assert created.name == "topic-run"
    assert created.status == "active"
    assert created.topic == "maria-sama"
    assert created.objective == "find relevant pages"
    assert created.seed_urls_json == ["https://example.com/start"]
    assert created.started_at is not None

    db.query.return_value.filter.return_value.one_or_none.return_value = created
    paused = runner.pause_crawl_job(db, created.id)
    assert paused is created
    assert created.status == "paused"
    assert created.paused_at is not None

    resumed = runner.resume_crawl_job(db, created.id)
    assert resumed is created
    assert created.status == "active"
    assert created.paused_at is None

    finished = runner.finish_crawl_job(db, created.id, stop_reason="operator")
    assert finished is created
    assert created.status == "finished"
    assert created.finished_at is not None
    assert created.stop_reason == "operator"


def test_enqueue_crawl_job_seed_urls_materializes_ready_queue_rows() -> None:
    runner = FrontierRunner(
        evaluate_path_heuristics_fn=lambda _url, latest_state: _hints(priority=7, should_render=False)
    )
    runner.sync_frontier_ready_queue_item = Mock(return_value=FrontierReadyQueue(id=1))  # type: ignore[method-assign]
    db = Mock()
    job = CrawlJob(
        id=55,
        name="generated-site-crawler-12-request-77",
        status="active",
        seed_urls_json=["https://example.test/start", "not-a-url"],
    )
    url_row = Url(
        id=10,
        full_domain_id=20,
        scheme_code=1,
        method_code=1,
        path="/start",
        original_url="https://example.test/start",
        consecutive_failures=0,
    )
    full_domain = FullDomain(id=20, apex_domain_id=30, subdomain=None)
    apex_domain = ApexDomain(id=30, apex_hostname="example.test", status="active")

    def query_side_effect(*entities):
        query = _query_with_rows([])
        if entities == (CrawlJob,):
            query.filter.return_value.one_or_none.return_value = job
        else:
            query.join.return_value = query
            query.outerjoin.return_value = query
            query.filter.return_value.one_or_none.return_value = (
                url_row,
                full_domain,
                apex_domain,
                None,
            )
        return query

    db.query.side_effect = query_side_effect

    runner._ingest_crawl_job_seed_url = Mock(return_value=url_row)  # type: ignore[method-assign]

    result = runner.enqueue_crawl_job_seed_urls(db, crawl_job_id=55)

    runner._ingest_crawl_job_seed_url.assert_called_once()
    assert runner._ingest_crawl_job_seed_url.call_args.args == (db, "https://example.test/start")
    assert runner.sync_frontier_ready_queue_item.call_count == 1
    synced_item = runner.sync_frontier_ready_queue_item.call_args.args[1]
    assert synced_item.url is url_row
    assert synced_item.frontier_state.crawl_status == "queued"
    assert result["profile"] == "generated-site-crawler-crawl-job-seed-ready-queue-enqueue-v1"
    assert result["crawl_job_id"] == 55
    assert result["seed_url_count"] == 2
    assert result["enqueued_seed_url_count"] == 1
    assert result["invalid_seed_url_count"] == 1
    assert result["ready_status_counts"] == {"queued": 1}
    assert result["raw_seed_urls_returned"] is False


def test_run_next_rejects_paused_explicit_crawl_job() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    paused_job = CrawlJob(id=7, name="paused-run", status="paused")
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    job_query = Mock()
    job_query.filter.return_value.one_or_none.return_value = paused_job
    db.query.side_effect = [candidate_query, branch_yield_query, job_query]

    with pytest.raises(ValueError, match="not active"):
        runner._run_next_from_projection_fallback(db, crawl_job_id=7)

    runner.script_execution.execute_url.assert_not_called()


def test_run_next_records_host_budget_state_snapshot_and_success_update() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    budget = _added_instance(db, HostBudgetState)
    assert budget.apex_domain_id == 1
    assert budget.host_key == "example.com"
    assert budget.status == "active"
    assert budget.crawl_count == 1
    assert budget.recent_success_count == 1
    assert budget.recent_failure_count == 0
    assert budget.cooldown_until == apex.cooldown_until
    assert budget.last_success_at is not None
    assert budget.last_policy_update_source == "frontier_success_adaptive_throttle"

    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.host_budget_snapshot_json["host_budget_state_id"] == budget.id
    assert attempt.host_budget_snapshot_json["allowed_concurrency"] == 1
    assert attempt.host_budget_snapshot_json["in_flight_count"] == 1


def test_run_next_updates_host_budget_rolling_latency_from_execution_duration() -> None:
    times = iter([10.0, 10.25])
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner._monotonic = Mock(side_effect=lambda: next(times))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    budget = _added_instance(db, HostBudgetState)
    assert budget.rolling_latency_ms == 250
    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.host_budget_snapshot_json["rolling_latency_ms"] == 250
    assert attempt.result_json["execution_latency_ms"] == 250


def test_run_next_sets_short_host_budget_cooldown_after_slow_success() -> None:
    times = iter([10.0, 22.0])
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner._monotonic = Mock(side_effect=lambda: next(times))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="slow.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://slow.example/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    budget = _added_instance(db, HostBudgetState)
    assert budget.rolling_latency_ms == 12000
    assert budget.cooldown_until == budget.last_success_at + timedelta(minutes=5)
    assert budget.last_policy_update_source == "frontier_success_latency_cooldown"


def test_run_next_blocks_host_when_budget_is_at_allowed_concurrency() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        in_flight_count=1,
        allowed_concurrency=1,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, budget_query]

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    assert budget.in_flight_count == 1
    runner.script_execution.execute_url.assert_not_called()
    _assert_no_frontier_attempt_evidence_written(db)
    db.commit.assert_called_once_with()


def test_run_next_caps_low_yield_host_budget_to_single_effective_concurrency() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="low-yield.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://low-yield.example/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="low-yield.example",
        status="active",
        in_flight_count=1,
        allowed_concurrency=3,
        rolling_yield_score=-60,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, budget_query]

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    assert budget.in_flight_count == 1
    runner.script_execution.execute_url.assert_not_called()
    _assert_no_frontier_attempt_evidence_written(db)
    db.commit.assert_called_once_with()


def test_run_next_syncs_branch_yield_metric_into_host_budget_before_capacity_check() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="low-yield.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://low-yield.example/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="low-yield.example",
        status="active",
        in_flight_count=1,
        allowed_concurrency=3,
        rolling_yield_score=None,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows(
        [
            BranchYieldMetric(
                scope_type="host",
                scope_key="low-yield.example",
                yield_score=-70,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            )
        ]
    )
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, budget_query]

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    assert budget.rolling_yield_score == -70
    assert budget.in_flight_count == 1
    runner.script_execution.execute_url.assert_not_called()
    _assert_no_frontier_attempt_evidence_written(db)
    db.commit.assert_called_once_with()


def test_run_next_sets_host_budget_cooldown_for_extremely_low_branch_yield() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="low-yield.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://low-yield.example/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="low-yield.example",
        status="active",
        in_flight_count=0,
        allowed_concurrency=3,
        rolling_yield_score=None,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows(
        [
            BranchYieldMetric(
                scope_type="host",
                scope_key="low-yield.example",
                yield_score=-90,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            )
        ]
    )
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, budget_query]

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    assert budget.rolling_yield_score == -90
    assert budget.cooldown_until is not None
    assert budget.last_policy_update_source == "frontier_branch_yield_cooldown"
    runner.script_execution.execute_url.assert_not_called()
    _assert_no_frontier_attempt_evidence_written(db)
    db.commit.assert_called_once_with()


def test_run_next_caps_high_latency_host_budget_to_single_effective_concurrency() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="slow.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://slow.example/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="slow.example",
        status="active",
        in_flight_count=1,
        allowed_concurrency=3,
        rolling_latency_ms=6000,
        rolling_yield_score=50,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, budget_query]

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    assert budget.in_flight_count == 1
    runner.script_execution.execute_url.assert_not_called()
    _assert_no_frontier_attempt_evidence_written(db)
    db.commit.assert_called_once_with()


def test_run_next_records_effective_host_budget_concurrency_in_attempt_snapshot() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="low-yield.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://low-yield.example/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="low-yield.example",
        status="active",
        in_flight_count=0,
        allowed_concurrency=3,
        rolling_yield_score=-60,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    job_query = Mock()
    job_query.filter.return_value.order_by.return_value.one_or_none.return_value = None
    db.query.side_effect = [candidate_query, branch_yield_query, budget_query, job_query]
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.host_budget_snapshot_json["allowed_concurrency"] == 3
    assert attempt.host_budget_snapshot_json["effective_allowed_concurrency"] == 1
    assert attempt.host_budget_snapshot_json["rolling_yield_score"] == -60


def test_run_next_blocks_host_when_budget_policy_is_paused() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="paused",
        in_flight_count=0,
        allowed_concurrency=1,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, budget_query]

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    runner.script_execution.execute_url.assert_not_called()
    _assert_no_frontier_attempt_evidence_written(db)
    db.commit.assert_called_once_with()


def test_run_next_blocks_host_when_budget_policy_cooldown_is_active() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        cooldown_until=datetime.now(UTC) + timedelta(minutes=10),
        in_flight_count=0,
        allowed_concurrency=1,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, budget_query]

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    runner.script_execution.execute_url.assert_not_called()
    _assert_no_frontier_attempt_evidence_written(db)
    db.commit.assert_called_once_with()


def test_run_next_skips_full_host_budget_and_executes_next_eligible_host() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    full_apex = ApexDomain(id=1, apex_hostname="full.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    open_apex = ApexDomain(id=2, apex_hostname="open.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full_domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    open_domain = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    full_url = _url(url_id=1, original_url="https://full.example/test", path="/test")
    open_url = _url(url_id=2, original_url="https://open.example/test", path="/test")
    full_budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="full.example",
        status="active",
        in_flight_count=1,
        allowed_concurrency=1,
    )
    open_budget = HostBudgetState(
        id=6,
        apex_domain_id=2,
        host_key="open.example",
        status="active",
        in_flight_count=0,
        allowed_concurrency=1,
    )
    candidate_query = _query_with_rows([(full_url, full_domain, full_apex), (open_url, open_domain, open_apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    full_budget_query = Mock()
    full_budget_query.filter.return_value.one_or_none.return_value = full_budget
    open_budget_query = Mock()
    open_budget_query.filter.return_value.one_or_none.return_value = open_budget
    job_query = Mock()
    job_query.filter.return_value.order_by.return_value.one_or_none.return_value = None
    db.query.side_effect = [candidate_query, branch_yield_query, full_budget_query, open_budget_query, job_query]
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    result = runner._run_next_from_projection_fallback(db)

    assert result["capture_id"] == 42
    assert runner.script_execution.execute_url.call_args.kwargs["url"] == "https://open.example/test"
    assert full_budget.in_flight_count == 1
    assert open_budget.in_flight_count == 0


def test_run_next_increments_and_releases_host_budget_in_flight_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=1,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    job_query = Mock()
    job_query.filter.return_value.order_by.return_value.one_or_none.return_value = None
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, job_query, budget_query]
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    assert budget.in_flight_count == 0
    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.host_budget_snapshot_json["in_flight_count"] == 1


def test_run_next_releases_host_budget_in_flight_on_exception() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=1,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    job_query = Mock()
    job_query.filter.return_value.order_by.return_value.one_or_none.return_value = None
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, job_query, budget_query]
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner._run_next_from_projection_fallback(db)

    assert budget.in_flight_count == 0


def test_run_next_releases_host_budget_in_flight_on_trial_terminal_outcomes() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=1,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    job_query = Mock()
    job_query.filter.return_value.order_by.return_value.one_or_none.return_value = None
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, job_query, budget_query]
    runner.script_execution.execute_url.return_value = TrialBlockedResult(
        package_id=5,
        trial_run_id=9,
        blocked_url_id=11,
        url="https://example.com/test",
    )

    result = runner._run_next_from_projection_fallback(db)

    assert result["status"] == "blocked_trial_quota"
    assert budget.in_flight_count == 0


def test_run_next_records_unreviewed_frontier_learning_event_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    event = _added_instance(db, FrontierLearningEvent)
    attempt = _added_instance(db, FrontierAttempt)
    budget = _added_instance(db, HostBudgetState)
    assert event.event_type == "frontier_attempt_success"
    assert event.source == "auto"
    assert event.reviewed is False
    assert event.url_id == 1
    assert event.frontier_attempt_id == attempt.id
    assert event.crawl_job_id == attempt.crawl_job_id
    assert event.host_budget_state_id == budget.id
    assert event.effective_at is not None
    assert event.before_json["host_budget"]["crawl_count"] == 0
    assert event.after_json["host_budget"]["crawl_count"] == 1
    assert event.evidence_json["result"]["capture_id"] == 42


def test_run_next_respects_domain_cooldown() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    future = datetime.now(UTC) + timedelta(minutes=10)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=future)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    runner.script_execution.execute_url.assert_not_called()


def test_run_next_records_no_eligible_decision_audit() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    future = datetime.now(UTC) + timedelta(minutes=10)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=future)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    assert not any(isinstance(call.args[0], FrontierAttempt) for call in db.add.call_args_list)
    assert not any(isinstance(call.args[0], FrontierDecisionEvidence) for call in db.add.call_args_list)
    db.commit.assert_called_once_with()


def test_run_next_does_not_claim_lease_when_no_candidate_is_eligible() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    future = datetime.now(UTC) + timedelta(minutes=10)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=future)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    assert not any(isinstance(call.args[0], FrontierClaimMarker) for call in db.add.call_args_list)
    assert not any(isinstance(call.args[0], FrontierAttempt) for call in db.add.call_args_list)


def test_run_next_marks_frontier_lease_failed_on_exception() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner._run_next_from_projection_fallback(db)

    assert not any(isinstance(call.args[0], FrontierClaimMarker) for call in db.add.call_args_list)
    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.status == "failed"
    assert attempt.finished_at is not None
    assert {
        key: attempt.result_json[key]
        for key in ("status", "error_kind", "error")
    } == {"status": "failed", "error_kind": "RuntimeError", "error": "Network error"}
    assert attempt.result_json["frontier_claim_update"]["claim_marker_status"] == "failed"
    assert attempt.result_json["robots_policy_evidence"]["status"] == "not_evaluated"
    assert attempt.result_json["robots_policy_evidence"]["missing"] == ["robots_body_not_available"]


def test_run_next_marks_frontier_attempt_failed_on_exception() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner._run_next_from_projection_fallback(db)

    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.url_id == 1
    assert attempt.status == "failed"
    assert attempt.error_kind == "RuntimeError"
    assert attempt.error_message == "Network error"
    assert {
        key: attempt.result_json[key]
        for key in ("status", "error_kind", "error")
    } == {"status": "failed", "error_kind": "RuntimeError", "error": "Network error"}
    assert attempt.result_json["robots_policy_evidence"]["status"] == "not_evaluated"
    assert attempt.result_json["robots_policy_evidence"]["missing"] == ["robots_body_not_available"]
    assert attempt.finished_at is not None


def test_run_next_updates_host_budget_state_on_exception() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner._run_next_from_projection_fallback(db)

    budget = _added_instance(db, HostBudgetState)
    assert budget.crawl_count == 1
    assert budget.recent_success_count == 0
    assert budget.recent_failure_count == 1
    assert budget.cooldown_until == apex.cooldown_until
    assert budget.last_failure_at is not None
    assert budget.last_policy_update_source == "frontier_failure"


def test_run_next_records_unreviewed_frontier_learning_event_on_exception() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner._run_next_from_projection_fallback(db)

    event = _added_instance(db, FrontierLearningEvent)
    assert event.event_type == "frontier_attempt_failure"
    assert event.source == "auto"
    assert event.reviewed is False
    assert event.evidence_json["result"]["error_kind"] == "RuntimeError"


def test_reclaim_expired_ready_queue_claims_marks_only_expired_claims() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 12, 10, 0, tzinfo=UTC)
    stale = _claimed_ready_row(
        lease_id=10,
        url_id=1,
        status="claimed",
        claimed_at=now - timedelta(minutes=15),
        expires_at=now - timedelta(seconds=1),
    )
    active = _claimed_ready_row(
        lease_id=11,
        url_id=2,
        status="claimed",
        claimed_at=now - timedelta(seconds=30),
        expires_at=now + timedelta(minutes=1),
    )
    completed = _claimed_ready_row(
        lease_id=12,
        url_id=3,
        status="completed",
        claimed_at=now - timedelta(hours=2),
        expires_at=now - timedelta(minutes=2),
    )
    claimed_query = _query_with_rows([stale, active, completed])
    attempts_query = Mock()
    attempts_query.filter.return_value.all.return_value = []
    ready_query = Mock()
    ready_query.filter.return_value.all.return_value = []
    db.query.side_effect = [claimed_query, attempts_query, ready_query]

    expired = runner.reclaim_expired_ready_queue_claims(db, now=now, limit=50)

    assert len(expired) == 1
    assert expired[0].id == 10
    assert expired[0].url_id == 1
    assert expired[0].status == "expired"
    assert expired[0].finished_at == now
    assert expired[0].result_json == {
        "status": "expired",
        "reason": "claim_expired",
        "expired_at": "2026-05-12T10:00:00+00:00",
        "frontier_claim_update": {
            "profile": "frontier-claim-update-contract-v1",
            "stage_names": ["scheduler_claim", "capture_execute", "frontier_state_update"],
            "attempt_status": "expired",
            "claim_marker_status": "expired",
            "stage_statuses": {
                "scheduler_claim": "claimed",
                "capture_execute": "expired",
                "frontier_state_update": "expired",
            },
        },
        "frontier_reclaim_evidence": {
            "profile": "sqs-bullmq-inspired-stalled-claim-reclaim-v1",
            "source": "manual_reclaim_expired_ready_queue_claims",
            "visibility_timeout_seconds": 600,
            "reclaim_limit": 50,
            "reclaim_action": "expire_claim_and_selected_attempt",
            "requeues_url_immediately": False,
            "at_least_once_risk": True,
            "limitations": [
                "not_background_reclaim_scheduler",
                "not_dead_letter_queue",
                "not_lock_renewal_protocol",
            ],
        },
    }
    assert active.row_key_json["claim"]["status"] == "claimed"
    assert completed.row_key_json["claim"]["status"] == "completed"
    db.commit.assert_called_once_with()


def test_reclaim_expired_ready_queue_claims_marks_matching_selected_attempts_expired() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 12, 10, 0, tzinfo=UTC)
    stale = _claimed_ready_row(
        lease_id=10,
        url_id=1,
        status="claimed",
        claimed_at=now - timedelta(minutes=15),
        expires_at=now - timedelta(seconds=1),
        attempt_id=20,
    )
    attempt = FrontierAttempt(
        id=20,
        crawl_job_id=1,
        url_id=1,
        claim_marker_id=10,
        status="selected",
        host_budget_snapshot_json={"host_budget_state_id": 5},
    )
    claimed_query = _query_with_rows([stale])
    attempts_query = Mock()
    attempts_query.filter.return_value.all.return_value = [attempt]
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = None
    ready_query = Mock()
    ready_query.filter.return_value.all.return_value = []
    db.query.side_effect = [claimed_query, attempts_query, budget_query, ready_query]

    runner.reclaim_expired_ready_queue_claims(db, now=now, limit=50)

    assert attempt.status == "expired"
    assert attempt.finished_at == now
    assert attempt.result_json == {
        "status": "expired",
        "reason": "claim_expired",
        "expired_at": "2026-05-12T10:00:00+00:00",
        "frontier_claim_update": {
            "profile": "frontier-claim-update-contract-v1",
            "stage_names": ["scheduler_claim", "capture_execute", "frontier_state_update"],
            "attempt_status": "expired",
            "claim_marker_status": "expired",
            "stage_statuses": {
                "scheduler_claim": "claimed",
                "capture_execute": "expired",
                "frontier_state_update": "expired",
            },
        },
        "frontier_reclaim_evidence": {
            "profile": "sqs-bullmq-inspired-stalled-claim-reclaim-v1",
            "source": "manual_reclaim_expired_ready_queue_claims",
            "visibility_timeout_seconds": 600,
            "reclaim_limit": 50,
            "reclaim_action": "expire_claim_and_selected_attempt",
            "requeues_url_immediately": False,
            "at_least_once_risk": True,
            "limitations": [
                "not_background_reclaim_scheduler",
                "not_dead_letter_queue",
                "not_lock_renewal_protocol",
            ],
        },
        "frontier_result_commit": {
            "profile": "temporal-inspired-frontier-result-commit-v1",
            "commit_key": "claim-marker:10:attempt:20:url:1",
            "idempotency_scope": "claim_marker_attempt_url",
            "url_id": 1,
            "claim_marker_id": 10,
            "frontier_attempt_id": 20,
            "attempt_status": "expired",
            "requires_matching_claim_token": True,
            "at_least_once_risk": True,
            "limitations": [
                "evidence_only",
                "not_frontier_result_commit_ledger_write",
                "not_exactly_once_commit",
            ],
        },
    }


def test_expire_attempts_for_stale_claim_marker_writes_result_commit_ledger_when_ids_are_stable() -> None:
    runner = FrontierRunner()
    db = Mock()
    db.supports_frontier_result_commit_ledger = True
    now = datetime(2026, 5, 12, 10, 0, tzinfo=UTC)
    lease = FrontierClaimMarker(
        id=10,
        url_id=1,
        url="https://example.com/stale",
        lease_token="stale-token",
        status="claimed",
        expires_at=now - timedelta(seconds=1),
    )
    attempt = FrontierAttempt(
        id=20,
        crawl_job_id=1,
        url_id=1,
        claim_marker_id=10,
        status="selected",
        host_budget_snapshot_json={"host_budget_state_id": 5},
    )
    attempts_query = Mock()
    attempts_query.filter.return_value.all.return_value = [attempt]
    ledger_query = Mock()
    ledger_query.filter.return_value.one_or_none.return_value = None
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = None
    db.query.side_effect = [attempts_query, ledger_query, budget_query]
    result = {
        "status": "expired",
        "reason": "claim_expired",
        "expired_at": now.isoformat(),
    }
    runner._attach_frontier_claim_update(result, attempt_status="expired")

    runner._expire_attempts_for_stale_claim_marker(db, lease, result=result, now=now)

    commit = _added_instance(db, FrontierResultCommit)
    evidence = attempt.result_json["frontier_result_commit"]
    assert evidence["commit_key"] == "claim-marker:10:attempt:20:url:1"
    assert evidence["ledger_status"] == "inserted"
    assert evidence["ledger_table"] == "frontier_result_commits"
    assert "evidence_only" not in evidence["limitations"]
    assert "not_frontier_result_commit_ledger_write" not in evidence["limitations"]
    assert "not_atomic_database_upsert" in evidence["limitations"]
    assert commit.commit_key == "claim-marker:10:attempt:20:url:1"
    assert commit.claim_marker_id == 10
    assert commit.frontier_attempt_id == 20
    assert commit.url_id == 1
    assert commit.attempt_status == "expired"
    assert commit.claim_token_hash_prefix == hashlib.sha256(b"stale-token").hexdigest()[:16]


def test_reclaim_expired_ready_queue_claims_releases_host_budget_in_flight_from_attempt_snapshot() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 12, 10, 0, tzinfo=UTC)
    stale = _claimed_ready_row(
        lease_id=10,
        url_id=1,
        status="claimed",
        claimed_at=now - timedelta(minutes=15),
        expires_at=now - timedelta(seconds=1),
        attempt_id=20,
    )
    attempt = FrontierAttempt(
        id=20,
        crawl_job_id=1,
        url_id=1,
        claim_marker_id=10,
        status="selected",
        host_budget_snapshot_json={"host_budget_state_id": 5},
    )
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        in_flight_count=1,
        allowed_concurrency=1,
    )
    claimed_query = _query_with_rows([stale])
    attempts_query = Mock()
    attempts_query.filter.return_value.all.return_value = [attempt]
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    ready_query = Mock()
    ready_query.filter.return_value.all.return_value = []
    db.query.side_effect = [claimed_query, attempts_query, budget_query, ready_query]

    runner.reclaim_expired_ready_queue_claims(db, now=now, limit=50)

    assert budget.in_flight_count == 0
    assert budget.last_policy_update_source == "claim_reclaim"


def test_reclaim_expired_ready_queue_claims_requeues_claimed_ready_queue_row_for_retry_claim() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 14, 0, tzinfo=UTC)
    attempt = FrontierAttempt(
        id=20,
        crawl_job_id=1,
        url_id=9,
        claim_marker_id=10,
        status="selected",
        host_budget_snapshot_json={"host_budget_state_id": 5},
    )
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_285_600,
        ready_at=now - timedelta(minutes=10),
        priority_desc=-90,
        priority_score=90,
        crawl_status="claimed",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={
            "profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1",
            "claim": {
                "status": "claimed",
                "claim_marker_id": 10,
                "frontier_attempt_id": 20,
                "claim_expires_at": (now - timedelta(seconds=1)).isoformat(),
                "crawl_job_id": 1,
            },
        },
    )
    claimed_query = _query_with_rows([ready])
    attempts_query = Mock()
    attempts_query.filter.return_value.all.return_value = [attempt]
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = None
    ready_query = Mock()
    ready_query.filter.return_value.all.return_value = [ready]
    db.query.side_effect = [claimed_query, attempts_query, budget_query, ready_query]

    runner.reclaim_expired_ready_queue_claims(db, now=now, limit=50)

    assert ready.crawl_status == "retry"
    assert ready.ready_at == now
    assert ready.ready_bucket == int(now.timestamp()) // 300 * 300
    assert ready.row_key_json["claim"]["status"] == "expired"
    assert ready.row_key_json["claim"]["expired_at"] == now.isoformat()
    assert ready.row_key_json["claim"]["requeued_at"] == now.isoformat()
    assert ready.row_key_json["claim"]["claim_marker_id"] == 10
    assert ready.row_key_json["reclaim"] == {
        "profile": "sqs-bullmq-inspired-ready-queue-visibility-reclaim-v1",
        "source": "manual_reclaim_expired_ready_queue_claims",
        "claim_marker_id": 10,
        "frontier_attempt_id": 20,
        "status": "requeued",
        "crawl_status": "retry",
        "ready_at": now.isoformat(),
        "requeued_at": now.isoformat(),
        "limitations": [
            "not_background_reclaim_scheduler",
            "not_skip_locked",
            "not_dead_letter_queue",
            "not_exactly_once_commit",
        ],
    }


def test_renew_ready_queue_claim_marker_returns_none_for_fake_session_claim_marker() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 12, 10, 0, tzinfo=UTC)
    lease = FrontierClaimMarker(
        id=10,
        url_id=1,
        url="https://example.com/active",
        lease_token="active-token",
        status="claimed",
        expires_at=now + timedelta(minutes=1),
    )
    lease_query = Mock()
    lease_query.filter.return_value.one_or_none.return_value = lease
    db.query.return_value = lease_query

    renewed = runner.renew_ready_queue_claim_marker(
        db,
        claim_marker_id=10,
        claim_token="active-token",
        now=now,
    )

    assert renewed is None
    assert lease.status == "claimed"
    assert lease.expires_at == now + timedelta(minutes=1)
    assert lease.result_json == {}
    db.commit.assert_not_called()


def test_renew_ready_queue_claim_marker_rejects_missing_or_non_claimed_lease_without_commit() -> None:
    runner = FrontierRunner()
    db = Mock()
    lease_query = Mock()
    lease_query.filter.return_value.one_or_none.return_value = None
    db.query.return_value = lease_query

    result = runner.renew_ready_queue_claim_marker(
        db,
        claim_marker_id=10,
        claim_token="wrong-token",
        now=datetime(2026, 5, 12, 10, 0, tzinfo=UTC),
    )

    assert result is None
    db.commit.assert_not_called()


def test_acquire_frontier_worker_lease_creates_generation_evidence() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 18, 0, tzinfo=UTC)
    lease_query = Mock()
    lease_query.filter.return_value.one_or_none.return_value = None
    db.query.return_value = lease_query

    lease = runner.acquire_frontier_worker_lease(
        db,
        worker_id="worker-a",
        shard_id=7,
        host_partition_id=11,
        worker_set_hash="workers-hash",
        now=now,
    )

    assert isinstance(lease, FrontierWorkerLease)
    assert lease.worker_id == "worker-a"
    assert lease.shard_id == 7
    assert lease.host_partition_id == 11
    assert lease.status == "active"
    assert lease.lease_generation == 1
    assert lease.acquired_at == now
    assert lease.renewed_at == now
    assert lease.expires_at == now + timedelta(seconds=30)
    assert lease.transition_count == 0
    assert lease.lease_json["profile"] == "kubernetes-inspired-frontier-worker-lease-v1"
    assert lease.lease_json["ready_queue_claim_evidence"]["fields"] == [
        "worker_id",
        "worker_lease_generation",
        "claim_marker_id",
        "frontier_attempt_id",
    ]
    db.add.assert_called_once_with(lease)
    db.commit.assert_called_once_with()


def test_acquire_frontier_worker_lease_strips_worker_identity() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 18, 0, tzinfo=UTC)
    lease_query = Mock()
    lease_query.filter.return_value.one_or_none.return_value = None
    db.query.return_value = lease_query

    lease = runner.acquire_frontier_worker_lease(
        db,
        worker_id=" worker-a ",
        shard_id=7,
        now=now,
    )

    assert lease.worker_id == "worker-a"
    assert lease.lease_json["worker_id"] == "worker-a"


def test_acquire_frontier_worker_lease_rejects_blank_worker_identity() -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(ValueError, match="worker_id is required"):
        runner.acquire_frontier_worker_lease(
            db,
            worker_id="   ",
            shard_id=7,
        )

    db.query.assert_not_called()


def test_acquire_frontier_worker_lease_transitions_expired_generation() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 18, 0, tzinfo=UTC)
    existing = FrontierWorkerLease(
        id=5,
        worker_id="worker-old",
        shard_id=7,
        lease_generation=3,
        status="active",
        acquired_at=now - timedelta(minutes=10),
        renewed_at=now - timedelta(minutes=10),
        expires_at=now - timedelta(seconds=1),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_set_hash="old-hash",
        lease_json={"profile": "kubernetes-inspired-frontier-worker-lease-v1"},
    )
    lease_query = Mock()
    lease_query.filter.return_value.one_or_none.return_value = existing
    db.query.return_value = lease_query

    lease = runner.acquire_frontier_worker_lease(
        db,
        worker_id="worker-new",
        shard_id=7,
        worker_set_hash="new-hash",
        now=now,
    )

    assert lease is existing
    assert lease.worker_id == "worker-new"
    assert lease.lease_generation == 4
    assert lease.transition_count == 3
    assert lease.acquired_at == now
    assert lease.renewed_at == now
    assert lease.expires_at == now + timedelta(seconds=30)
    assert lease.lease_json["previous_holder_identity"] == "worker-old"
    db.add.assert_not_called()
    db.commit.assert_called_once_with()


def test_renew_frontier_worker_lease_requires_matching_generation() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 18, 5, tzinfo=UTC)
    lease = FrontierWorkerLease(
        id=5,
        worker_id="worker-a",
        shard_id=7,
        lease_generation=2,
        status="active",
        acquired_at=now - timedelta(minutes=1),
        renewed_at=now - timedelta(seconds=20),
        expires_at=now + timedelta(seconds=10),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=1,
        worker_set_hash="workers-hash",
        lease_json={"profile": "kubernetes-inspired-frontier-worker-lease-v1"},
    )
    lease_query = Mock()
    lease_query.filter.return_value.one_or_none.return_value = lease
    db.query.return_value = lease_query

    renewed = runner.renew_frontier_worker_lease(
        db,
        shard_id=7,
        worker_id="worker-a",
        lease_generation=2,
        now=now,
    )

    assert renewed is lease
    assert lease.renewed_at == now
    assert lease.expires_at == now + timedelta(seconds=30)
    assert lease.lease_json["renewed_at"] == "2026-05-20T18:05:00+00:00"
    db.commit.assert_called_once_with()


def test_renew_frontier_worker_lease_strips_worker_identity_before_lookup() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 18, 5, tzinfo=UTC)
    lease = FrontierWorkerLease(
        id=5,
        worker_id="worker-a",
        shard_id=7,
        lease_generation=2,
        status="active",
        renewed_at=now - timedelta(seconds=20),
        expires_at=now + timedelta(seconds=10),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        lease_json={"profile": "kubernetes-inspired-frontier-worker-lease-v1"},
    )
    lease_query = Mock()
    lease_query.filter.return_value.one_or_none.return_value = lease
    db.query.return_value = lease_query

    renewed = runner.renew_frontier_worker_lease(
        db,
        shard_id=7,
        worker_id=" worker-a ",
        lease_generation=2,
        now=now,
    )

    assert renewed is lease
    assert lease.lease_json["worker_id"] == "worker-a"


def test_renew_frontier_worker_lease_rejects_expired_active_generation() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 18, 6, tzinfo=UTC)
    expired = FrontierWorkerLease(
        id=5,
        worker_id="worker-a",
        shard_id=7,
        lease_generation=2,
        status="active",
        acquired_at=now - timedelta(minutes=2),
        renewed_at=now - timedelta(minutes=2),
        expires_at=now - timedelta(seconds=1),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=1,
        worker_set_hash="workers-hash",
        lease_json={"profile": "kubernetes-inspired-frontier-worker-lease-v1"},
    )
    lease_query = Mock()
    lease_query.filter.return_value.one_or_none.return_value = expired
    db.query.return_value = lease_query

    renewed = runner.renew_frontier_worker_lease(
        db,
        shard_id=7,
        worker_id="worker-a",
        lease_generation=2,
        now=now,
    )

    assert renewed is None
    assert expired.expires_at == now - timedelta(seconds=1)
    db.commit.assert_not_called()


def test_frontier_worker_lease_liveness_profile_summarizes_bounded_worker_lease_sample() -> None:
    runner = FrontierRunner()
    now = datetime(2026, 5, 20, 18, 8, tzinfo=UTC)
    active = FrontierWorkerLease(
        id=1,
        worker_id="worker-a",
        shard_id=7,
        host_partition_id=7,
        lease_generation=2,
        status="active",
        acquired_at=now - timedelta(minutes=2),
        renewed_at=now - timedelta(seconds=5),
        expires_at=now + timedelta(seconds=4),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=1,
        worker_set_hash="workers-hash-a",
        lease_json={"profile": "kubernetes-inspired-frontier-worker-lease-v1"},
    )
    expired = FrontierWorkerLease(
        id=2,
        worker_id="worker-b",
        shard_id=8,
        host_partition_id=8,
        lease_generation=3,
        status="active",
        acquired_at=now - timedelta(minutes=3),
        renewed_at=now - timedelta(seconds=40),
        expires_at=now - timedelta(seconds=1),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_set_hash="workers-hash-b",
        lease_json={"profile": "kubernetes-inspired-frontier-worker-lease-v1"},
    )
    inactive = FrontierWorkerLease(
        id=3,
        worker_id="worker-c",
        shard_id=9,
        lease_generation=1,
        status="released",
        acquired_at=now - timedelta(minutes=4),
        renewed_at=now - timedelta(minutes=4),
        expires_at=now - timedelta(minutes=3),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=1,
        lease_json={"profile": "kubernetes-inspired-frontier-worker-lease-v1"},
    )
    extra = FrontierWorkerLease(id=4, worker_id="worker-d", shard_id=10, lease_generation=1, status="active", expires_at=now)
    db = Mock()
    db.query.return_value = _query_with_rows([active, expired, inactive, extra])

    result = runner.frontier_worker_lease_liveness_profile(db, limit=3, now=now)

    assert result["profile"] == "kubernetes-inspired-frontier-worker-lease-liveness-profile-v1"
    assert result["source"] == "frontier_worker_leases"
    assert result["sample_coverage"] == {
        "lease_limit": 3,
        "sampled_lease_count": 3,
        "lease_sample_truncated": True,
        "shard_id": None,
        "observed_at": "2026-05-20T18:08:00+00:00",
    }
    assert result["status_counts"] == {"active": 2, "released": 1}
    assert result["liveness_counts"] == {"expired_active": 1, "expiring_soon": 1, "released": 1}
    assert result["ownership_summary"]["active_shard_ids"] == [7]
    assert result["ownership_summary"]["expired_active_shard_ids"] == [8]
    assert result["lease_profiles"][0]["worker_id_hash_prefix"] != "worker-a"
    assert result["lease_profiles"][0]["liveness"] == "expiring_soon"
    assert result["execution_policy"]["raw_worker_identity_returned"] is False
    assert "raw_worker_identity_not_returned" in result["limitations"]
    db.commit.assert_not_called()


def test_frontier_worker_lease_liveness_profile_rejects_invalid_limit() -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(ValueError, match="limit must be >= 1"):
        runner.frontier_worker_lease_liveness_profile(db, limit=0)

    db.query.assert_not_called()


def test_frontier_worker_lease_liveness_alert_profile_summarizes_thresholds_without_raw_worker_identity() -> None:
    runner = FrontierRunner()
    now = datetime(2026, 5, 20, 18, 8, tzinfo=UTC)
    expiring = FrontierWorkerLease(
        id=11,
        worker_id="worker-expiring",
        shard_id=7,
        host_partition_id=7,
        lease_generation=2,
        status="active",
        renewed_at=now - timedelta(seconds=5),
        expires_at=now + timedelta(seconds=4),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=1,
        worker_set_hash="workers-hash-a",
    )
    expired = FrontierWorkerLease(
        id=12,
        worker_id="worker-expired",
        shard_id=8,
        host_partition_id=8,
        lease_generation=3,
        status="active",
        renewed_at=now - timedelta(seconds=400),
        expires_at=now - timedelta(seconds=300),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_set_hash="workers-hash-b",
    )
    healthy = FrontierWorkerLease(
        id=13,
        worker_id="worker-healthy",
        shard_id=9,
        host_partition_id=9,
        lease_generation=1,
        status="active",
        renewed_at=now - timedelta(seconds=3),
        expires_at=now + timedelta(seconds=60),
        lease_duration_seconds=90,
        heartbeat_interval_seconds=10,
        transition_count=1,
        worker_set_hash="workers-hash-c",
    )
    db = Mock()
    db.query.return_value = _query_with_rows([expiring, expired, healthy])

    result = runner.frontier_worker_lease_liveness_alert_profile(
        db,
        limit=10,
        expiring_soon_warning_threshold=1,
        expiring_soon_critical_threshold=2,
        expired_active_warning_threshold=1,
        expired_active_critical_threshold=1,
        oldest_expired_active_age_warning_seconds=60,
        oldest_expired_active_age_critical_seconds=240,
        now=now,
    )

    assert result["profile"] == "kubernetes-inspired-frontier-worker-lease-liveness-alert-profile-v1"
    assert result["source"] == "frontier_worker_leases"
    assert result["alert_status"] == "critical"
    assert result["alert_counts"] == {"ok": 0, "warning": 1, "critical": 2}
    alerts = {alert["alert_name"]: alert for alert in result["alerts"]}
    assert alerts["expiring_soon_frontier_worker_leases"]["severity"] == "warning"
    assert alerts["expired_active_frontier_worker_leases"]["severity"] == "critical"
    assert alerts["oldest_expired_active_lease_age_seconds"]["observed_value"] == 300
    assert alerts["oldest_expired_active_lease_age_seconds"]["severity"] == "critical"
    assert result["liveness_summary"] == {
        "expiring_soon_count": 1,
        "expired_active_count": 1,
        "oldest_expired_active_age_seconds": 300,
    }
    assert result["execution_policy"]["derived_from_liveness_profile"] is True
    assert result["execution_policy"]["raw_worker_identity_returned"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "worker-expiring" not in dumped
    assert "worker-expired" not in dumped
    assert "raw_worker_identity_not_returned" in result["limitations"]
    db.commit.assert_not_called()


def test_frontier_worker_lease_liveness_alert_profile_rejects_invalid_threshold_order() -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(ValueError, match="expiring_soon_warning_threshold must be <= expiring_soon_critical_threshold"):
        runner.frontier_worker_lease_liveness_alert_profile(
            db,
            expiring_soon_warning_threshold=2,
            expiring_soon_critical_threshold=1,
        )

    db.query.assert_not_called()


def test_frontier_worker_lease_liveness_runbook_profile_maps_alerts_to_operator_actions_without_raw_worker_identity() -> None:
    runner = FrontierRunner()
    now = datetime(2026, 5, 20, 18, 8, tzinfo=UTC)
    expired = FrontierWorkerLease(
        id=14,
        worker_id="worker-runbook-expired",
        shard_id=8,
        host_partition_id=8,
        lease_generation=3,
        status="active",
        renewed_at=now - timedelta(seconds=400),
        expires_at=now - timedelta(seconds=300),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_set_hash="workers-hash-runbook",
    )
    db = Mock()
    db.query.return_value = _query_with_rows([expired])

    result = runner.frontier_worker_lease_liveness_runbook_profile(
        db,
        limit=10,
        expired_active_warning_threshold=1,
        expired_active_critical_threshold=1,
        oldest_expired_active_age_warning_seconds=60,
        oldest_expired_active_age_critical_seconds=240,
        now=now,
    )

    assert result["profile"] == "kubernetes-inspired-frontier-worker-lease-liveness-runbook-profile-v1"
    assert result["source"] == "frontier_worker_lease_liveness_alert_profile"
    assert result["runbook_status"] == "critical"
    assert result["action_counts"] == {"warning": 0, "critical": 2, "unknown": 0}
    assert result["recommended_action_count"] == 2
    actions = {action["alert_name"]: action for action in result["recommended_actions"]}
    assert actions["expired_active_frontier_worker_leases"]["recommended_action"] == (
        "reacquire_or_replace_expired_frontier_worker_leases"
    )
    assert actions["oldest_expired_active_lease_age_seconds"]["recommended_action"] == (
        "prioritize_oldest_expired_frontier_worker_leases"
    )
    assert actions["expired_active_frontier_worker_leases"]["automation_policy"] == {
        "auto_remediation": False,
        "requires_operator_review": True,
    }
    assert result["execution_policy"]["auto_remediation"] is False
    assert result["execution_policy"]["raw_worker_identity_returned"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "worker-runbook-expired" not in dumped
    assert "raw_worker_identity_not_returned" in result["limitations"]
    db.commit.assert_not_called()


def test_frontier_worker_lease_liveness_prometheus_metrics_renders_low_cardinality_snapshot() -> None:
    runner = FrontierRunner()
    now = datetime(2026, 5, 20, 18, 8, tzinfo=UTC)
    expired = FrontierWorkerLease(
        id=15,
        worker_id="worker-metrics-expired",
        shard_id=8,
        host_partition_id=8,
        lease_generation=3,
        status="active",
        renewed_at=now - timedelta(seconds=400),
        expires_at=now - timedelta(seconds=300),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_set_hash="workers-hash-metrics",
    )
    db = Mock()
    db.query.return_value = _query_with_rows([expired])

    result = runner.frontier_worker_lease_liveness_prometheus_metrics(
        db,
        limit=10,
        expired_active_warning_threshold=1,
        expired_active_critical_threshold=1,
        oldest_expired_active_age_warning_seconds=60,
        oldest_expired_active_age_critical_seconds=240,
        now=now,
    )

    assert result["profile"] == "kubernetes-inspired-frontier-worker-lease-liveness-prometheus-metrics-v1"
    assert result["content_type"] == "text/plain; version=0.0.4"
    assert result["runbook_status"] == "critical"
    assert result["execution_policy"]["low_cardinality_metrics_only"] is True
    text = result["text"]
    assert "webarchiver_frontier_worker_lease_runbook_status 2" in text
    assert 'webarchiver_frontier_worker_lease_runbook_actions_total{severity="critical"} 2' in text
    assert "webarchiver_frontier_worker_lease_expired_active_total 1" in text
    assert "webarchiver_frontier_worker_lease_oldest_expired_active_age_seconds 300" in text
    assert "worker-metrics-expired" not in text
    assert "worker_id_hash_prefix" not in text
    assert "minimal_prometheus_text_snapshot" in result["limitations"]
    db.commit.assert_not_called()


def test_frontier_worker_lease_liveness_prometheus_alert_rules_template_references_metrics_and_runbook() -> None:
    runner = FrontierRunner()

    result = runner.frontier_worker_lease_liveness_prometheus_alert_rules()

    assert result["profile"] == "kubernetes-inspired-frontier-worker-lease-liveness-prometheus-alert-rules-v1"
    assert result["source"] == "frontier_worker_lease_liveness_prometheus_metrics"
    assert result["rule_count"] == 3
    assert result["execution_policy"]["database_read"] is False
    assert result["execution_policy"]["prometheus_rule_execution"] is False
    text = result["text"]
    assert text.startswith("# profile: kubernetes-inspired-frontier-worker-lease-liveness-prometheus-alert-rules-v1")
    assert "webarchiver_frontier_worker_lease_runbook_status >= 2" in text
    assert "webarchiver_frontier_worker_lease_expired_active_total > 0" in text
    assert "GET /api/frontier/worker-leases/liveness-runbook-profile" in text
    assert "not_prometheus_rule_engine" in result["limitations"]


def test_frontier_worker_lease_liveness_webhook_payload_profile_builds_low_cardinality_payload_without_delivery() -> None:
    runner = FrontierRunner()
    now = datetime(2026, 5, 20, 18, 8, tzinfo=UTC)
    expired = FrontierWorkerLease(
        id=16,
        worker_id="worker-webhook-expired",
        shard_id=8,
        host_partition_id=8,
        lease_generation=3,
        status="active",
        renewed_at=now - timedelta(seconds=400),
        expires_at=now - timedelta(seconds=300),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_set_hash="workers-hash-webhook",
    )
    db = Mock()
    db.query.return_value = _query_with_rows([expired])

    result = runner.frontier_worker_lease_liveness_webhook_payload_profile(
        db,
        limit=10,
        min_status="critical",
        expired_active_warning_threshold=1,
        expired_active_critical_threshold=1,
        oldest_expired_active_age_warning_seconds=60,
        oldest_expired_active_age_critical_seconds=240,
        now=now,
    )

    assert result["profile"] == "kubernetes-inspired-frontier-worker-lease-liveness-webhook-payload-profile-v1"
    assert result["delivery_recommended"] is True
    assert result["execution_policy"]["webhook_url_accepted"] is False
    assert result["execution_policy"]["notification_delivery"] is False
    payload = result["payload"]
    assert payload["profile"] == "kubernetes-inspired-frontier-worker-lease-liveness-webhook-payload-v1"
    assert payload["alert_status"] == "critical"
    assert payload["min_status"] == "critical"
    assert payload["delivery_recommended"] is True
    assert payload["delivery_boundaries"]["webhook_url_included"] is False
    assert payload["delivery_boundaries"]["raw_worker_identity_included"] is False
    assert payload["delivery_boundaries"]["worker_hash_included"] is False
    assert payload["delivery_boundaries"]["notification_delivery_performed"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "worker-webhook-expired" not in dumped
    assert "worker_id_hash_prefix" not in dumped
    assert "https://" not in dumped
    assert "low_cardinality_notification_payload" in result["limitations"]
    db.commit.assert_not_called()


def test_frontier_worker_lease_liveness_webhook_payload_profile_rejects_invalid_min_status() -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(ValueError, match="min_status must be warning or critical"):
        runner.frontier_worker_lease_liveness_webhook_payload_profile(db, min_status="ok")

    db.query.assert_not_called()


def test_frontier_worker_tick_renews_lease_and_runs_worker_bound_ready_queue_once() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 18, 10, tzinfo=UTC)
    lease = FrontierWorkerLease(
        id=77,
        worker_id="worker-a",
        shard_id=7,
        lease_generation=4,
        status="active",
        renewed_at=now,
        expires_at=now + timedelta(seconds=30),
        lease_json={"status": "renewed"},
    )
    run_next_result = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
        "status": "captured",
        "ready_queue_id": 5,
    }
    runner.renew_frontier_worker_lease = Mock(return_value=lease)  # type: ignore[method-assign]
    runner.run_next_from_frontier_ready_queue = Mock(return_value=run_next_result)  # type: ignore[method-assign]

    result = runner.frontier_worker_tick(
        db,
        worker_id="worker-a",
        shard_id=7,
        worker_lease_generation=4,
        crawl_job_id=30,
        now=now,
    )

    runner.renew_frontier_worker_lease.assert_called_once_with(
        db,
        shard_id=7,
        worker_id="worker-a",
        lease_generation=4,
        now=now,
    )
    runner.run_next_from_frontier_ready_queue.assert_called_once_with(
        db,
        shard_id=7,
        crawl_job_id=30,
        worker_id="worker-a",
        worker_lease_generation=4,
        now=now,
    )
    assert result["profile"] == "kubernetes-inspired-frontier-worker-tick-v1"
    assert result["source"] == "frontier_worker_leases"
    assert result["status"] == "ran"
    assert result["worker_id"] == "worker-a"
    assert result["shard_id"] == 7
    assert result["worker_lease_generation"] == 4
    assert result["crawl_job_id"] == 30
    assert result["worker_lease"]["worker_lease_id"] == 77
    assert result["worker_lease"]["lease"] == {"status": "renewed"}
    assert result["run_next"] is run_next_result
    assert result["limitations"] == [
        "single_synchronous_tick_only",
        "not_background_worker_daemon",
        "not_leader_election",
        "not_exactly_once_worker_side_effect",
    ]


def test_frontier_worker_tick_returns_no_work_when_ready_queue_has_no_claimable_row() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 18, 11, tzinfo=UTC)
    lease = FrontierWorkerLease(
        id=77,
        worker_id="worker-a",
        shard_id=7,
        lease_generation=4,
        status="active",
        renewed_at=now,
        expires_at=now + timedelta(seconds=30),
        lease_json={"status": "renewed"},
    )
    runner.renew_frontier_worker_lease = Mock(return_value=lease)  # type: ignore[method-assign]
    runner.run_next_from_frontier_ready_queue = Mock(return_value=None)  # type: ignore[method-assign]

    result = runner.frontier_worker_tick(
        db,
        worker_id="worker-a",
        shard_id=7,
        worker_lease_generation=4,
        now=now,
    )

    assert result["status"] == "no_claimable_ready_queue_item"
    assert result["run_next"] is None
    runner.run_next_from_frontier_ready_queue.assert_called_once_with(
        db,
        shard_id=7,
        crawl_job_id=None,
        worker_id="worker-a",
        worker_lease_generation=4,
        now=now,
    )


def test_frontier_worker_tick_returns_worker_lease_not_active_when_renew_fails() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 18, 12, tzinfo=UTC)
    runner.renew_frontier_worker_lease = Mock(return_value=None)  # type: ignore[method-assign]
    runner.run_next_from_frontier_ready_queue = Mock(side_effect=AssertionError("should not run without lease"))  # type: ignore[method-assign]

    result = runner.frontier_worker_tick(
        db,
        worker_id="worker-a",
        shard_id=7,
        worker_lease_generation=4,
        now=now,
    )

    assert result["profile"] == "kubernetes-inspired-frontier-worker-tick-v1"
    assert result["status"] == "worker_lease_not_active"
    assert result["worker_lease"] is None
    assert result["run_next"] is None
    assert "lease_renewal_required_before_claim" in result["limitations"]
    runner.run_next_from_frontier_ready_queue.assert_not_called()


def test_frontier_ready_queue_claim_marker_health_profile_summarizes_bounded_claim_visibility() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 12, 10, 0, tzinfo=UTC)
    fresh = _claimed_ready_row(
        lease_id=12,
        url_id=3,
        status="claimed",
        claimed_at=now - timedelta(seconds=30),
        expires_at=now + timedelta(minutes=5),
        renewal={"profile": "bullmq-temporal-inspired-claim-renewal-v1"},
    )
    stale = _claimed_ready_row(
        lease_id=11,
        url_id=2,
        status="claimed",
        claimed_at=now - timedelta(minutes=15),
        expires_at=now - timedelta(seconds=10),
    )
    completed = _claimed_ready_row(
        lease_id=10,
        url_id=1,
        status="completed",
        claimed_at=now - timedelta(hours=2),
        expires_at=now - timedelta(minutes=1),
    )
    completed.row_key_json["reclaim"] = {"profile": "sqs-bullmq-inspired-ready-queue-visibility-reclaim-v1"}
    db.query.return_value = _query_with_rows([fresh, stale, completed])

    result = runner.frontier_ready_queue_claim_marker_health_profile(db, now=now, limit=50)

    assert result == {
        "profile": "bullmq-sqs-inspired-ready-queue-claim-marker-health-profile-v1",
        "source": "frontier_ready_queue_claims_bounded_sample",
        "sampled_claim_marker_count": 3,
        "limit": 50,
        "visibility_timeout_seconds": 600,
        "status_counts": {
            "claimed": 2,
            "completed": 1,
        },
        "claimed_count": 2,
        "stale_claimed_count": 1,
        "renewable_claimed_count": 1,
        "terminal_count": 1,
        "renewal_evidence_count": 1,
        "reclaim_evidence_count": 1,
        "claimed_age_buckets": {
            "lt_60s": 1,
            "60s_to_10m": 0,
            "10m_to_60m": 1,
            "gte_60m": 0,
            "unknown": 0,
        },
        "oldest_claimed_age_seconds": 900,
        "sample_coverage": {
            "claim_marker_limit": 50,
            "sampled_claim_marker_count": 3,
            "claim_marker_sample_truncated": False,
        },
        "limitations": [
            "bounded_recent_claim_marker_sample",
            "not_full_queue_scan",
            "not_worker_liveness_probe",
            "not_dead_letter_queue",
        ],
    }


def test_run_next_updates_url_latest_state_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=1,
        original_url="https://example.com/retry-success",
        path="/retry-success",
        consecutive_failures=2,
        last_attempted_at=datetime.now(UTC),
        last_http_status=503,
        last_error_kind="TimeoutError",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=150, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    assert url.last_success_at is not None
    assert url.last_capture_id == 150
    assert url.last_http_status is None
    assert url.last_error_kind is None
    assert url.consecutive_failures == 0


def test_run_next_trial_success_does_not_mark_public_url_as_successful() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    previous_attempt = datetime.now(UTC) - timedelta(minutes=20)
    url = _url(
        url_id=1,
        original_url="https://example.com/trial-success",
        path="/trial-success",
        consecutive_failures=2,
        last_attempted_at=previous_attempt,
        last_http_status=503,
        last_error_kind="TimeoutError",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py",
        capture_id=150,
        capture_kind="get",
        script_id=1,
        is_trial=True,
        trial_run_id=9,
    )

    result = runner._run_next_from_projection_fallback(db)

    assert result == {
        "status": "trial_captured",
        "capture_id": 150,
        "capture_kind": "get",
        "script_id": 1,
        "script_path": "/scripts/test.py",
        "trial_run_id": 9,
    }
    assert url.last_attempted_at is not None
    assert url.last_attempted_at != previous_attempt
    assert url.last_success_at is None
    assert url.last_capture_id is None
    assert url.last_http_status == 503
    assert url.last_error_kind == "TimeoutError"
    assert url.consecutive_failures == 2
    assert apex.success_count == 0
    assert apex.failure_count == 0
    assert apex.cooldown_until is None


def test_run_next_hard_isolated_trial_success_omits_child_selected_fields() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/hard-trial", path="/hard-trial")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = TrialCapturedResult(package_id=5, trial_run_id=9)

    result = runner._run_next_from_projection_fallback(db)

    assert result == {
        "status": "trial_captured",
        "package_id": 5,
        "trial_run_id": 9,
    }
    assert "capture_id" not in result
    assert "capture_kind" not in result
    assert "script_id" not in result
    assert "script_path" not in result
    assert "payload" not in result
    assert "error" not in result
    assert url.last_success_at is None
    assert url.last_capture_id is None
    assert apex.success_count == 0
    assert apex.failure_count == 0


def test_run_next_updates_url_latest_state_on_failure() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner._run_next_from_projection_fallback(db)

    assert url.last_attempted_at is not None
    assert url.last_success_at is None
    assert url.consecutive_failures == 1
    assert url.last_error_kind == "RuntimeError"


def test_run_next_returns_blocked_trial_payload_without_incrementing_failure_count() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=1,
        original_url="https://example.com/test",
        path="/test",
        consecutive_failures=2,
        last_error_kind="TimeoutError",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    def blocked_result(_db, *, url: str, url_id: int | None = None):
        assert url == "https://example.com/test"
        assert url_id == 1
        return TrialBlockedResult(
            package_id=5,
            trial_run_id=9,
            blocked_url_id=11,
            url="https://example.com/test",
        )

    runner.script_execution.execute_url.side_effect = blocked_result

    result = runner._run_next_from_projection_fallback(db)

    assert result == {
        "status": "blocked_trial_quota",
        "package_id": 5,
        "trial_run_id": 9,
        "blocked_url_id": 11,
        "reason": "trial_quota_exhausted",
    }
    assert url.last_attempted_at is not None
    assert url.last_success_at is None
    assert url.last_capture_id is None
    assert url.consecutive_failures == 2
    assert url.last_error_kind == "TimeoutError"
    assert apex.success_count == 0
    assert apex.failure_count == 0
    assert apex.cooldown_until is None


def test_run_next_trial_blocked_fresh_url_stays_out_of_frontier_after_cooldown() -> None:
    runner = FrontierRunner()
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=1,
        original_url="https://example.com/thread/fresh",
        path="/thread/fresh",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    def blocked_result(_db, *, url: str, url_id: int | None = None):
        assert url == "https://example.com/thread/fresh"
        assert url_id == 1
        url_row = db.query.return_value.all.return_value[0][0]
        url_row.last_error_kind = "blocked_trial_quota:11"
        return TrialBlockedResult(
            package_id=5,
            trial_run_id=9,
            blocked_url_id=11,
            url="https://example.com/thread/fresh",
        )

    runner.script_execution.execute_url.side_effect = blocked_result

    result = runner._run_next_from_projection_fallback(db)

    assert result["status"] == "blocked_trial_quota"
    assert url.consecutive_failures == 0
    assert url.last_error_kind == "blocked_trial_quota:11"
    assert apex.failure_count == 0
    assert apex.success_count == 0

    apex.cooldown_until = datetime.now(UTC) - timedelta(seconds=1)
    projected = runner.project_frontier(db, include_suppressed=False)

    assert projected == []


def test_run_next_trial_failure_does_not_mark_public_url_or_domain_as_failed() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=1,
        original_url="https://example.com/trial-fail",
        path="/trial-fail",
        consecutive_failures=1,
        last_error_kind="TimeoutError",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = TrialExecutionError(
        package_id=5,
        trial_run_id=9,
        url="https://example.com/trial-fail",
        error_kind="RuntimeError",
    )

    result = runner._run_next_from_projection_fallback(db)

    assert result == {
        "status": "trial_failed",
        "package_id": 5,
        "trial_run_id": 9,
        "error_kind": "RuntimeError",
        "reason": "trial_execution_failed",
    }
    assert url.last_attempted_at is not None
    assert url.last_success_at is None
    assert url.last_capture_id is None
    assert url.consecutive_failures == 1
    assert url.last_error_kind == "TimeoutError"
    assert apex.failure_count == 0
    assert apex.success_count == 0
    assert apex.cooldown_until is None


def test_run_next_trial_failure_normalizes_raw_like_error_kind_for_frontier_facts() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/trial-fail", path="/trial-fail")
    raw_error_kind = "https://secret.example/private RuntimeError stack must-not-copy"
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = TrialExecutionError(
        package_id=5,
        trial_run_id=9,
        url="https://example.com/trial-fail",
        error_kind=raw_error_kind,
    )

    result = runner._run_next_from_projection_fallback(db)

    attempt = _added_instance(db, FrontierAttempt)
    audit = _attempt_decision_evidence(db)
    assert result["error_kind"] == "runtime_error"
    assert attempt.error_kind == "runtime_error"
    assert attempt.result_json["error_kind"] == "runtime_error"
    assert audit.result_json["error_kind"] == "runtime_error"
    dumped = json.dumps({"result": result, "attempt": attempt.result_json, "audit": audit.result_json})
    assert "https://secret.example" not in dumped
    assert "must-not-copy" not in dumped


def test_run_next_updates_apex_domain_counters_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, cooldown_until=None, crawl_count=0)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    assert apex.success_count == 1
    assert apex.cooldown_until is not None


def test_run_next_updates_apex_domain_counters_on_failure() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, cooldown_until=None, crawl_count=0)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner._run_next_from_projection_fallback(db)

    assert apex.failure_count == 1
    assert apex.cooldown_until is not None


def test_run_next_skips_suppressed_urls() -> None:
    runner = _runner_with_hints(
        _hints(priority=-20, should_render=False, suppression="terminal-http", reason_tags=("terminal-http",))
    )
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    runner.script_execution.execute_url.assert_not_called()


def test_project_frontier_marks_banned_domain_as_suppressed() -> None:
    runner = FrontierRunner()
    db = Mock()
    future = datetime.now(UTC) + timedelta(minutes=30)
    apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        status="banned",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=future,
    )
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = Url(
        id=1,
        full_domain_id=1,
        scheme_code=1,
        method_code=1,
        path="/topic",
        original_url="https://example.com/topic",
        consecutive_failures=0,
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])

    assert runner.project_frontier(db, include_suppressed=False) == []

    projected = runner.project_frontier(db, include_suppressed=True)

    assert projected[0].status == "suppressed"
    assert projected[0].eligible_by_domain is False
    assert projected[0].next_eligible_at is None
    assert projected[0].hints.suppression_hint == "domain-banned"
    assert "domain-banned" in projected[0].hints.reason_tags


def test_project_frontier_marks_paused_domain_with_cooldown_as_suppressed_without_next_eligible_at() -> None:
    runner = FrontierRunner()
    db = Mock()
    future = datetime.now(UTC) + timedelta(minutes=30)
    apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        status="paused",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=future,
    )
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/topic", path="/topic")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    assert runner.project_frontier(db, include_suppressed=False) == []

    projected = runner.project_frontier(db, include_suppressed=True)

    assert projected[0].status == "suppressed"
    assert projected[0].hints.suppression_hint == "domain-paused"
    assert projected[0].eligible_by_domain is False
    assert projected[0].next_eligible_at is None


def test_next_decision_exposes_topic_scores_in_selected_payload() -> None:
    runner = FrontierRunner()
    db = Mock()
    selected = SimpleNamespace(
        frontier_id=3,
        url=SimpleNamespace(id=3, original_url="https://example.com/topic"),
        full_domain=SimpleNamespace(id=1, subdomain=None),
        apex_domain=SimpleNamespace(
            id=1,
            apex_hostname="example.com",
            status="active",
            success_count=0,
            failure_count=0,
            crawl_count=0,
            cooldown_until=None,
        ),
        hints=SimpleNamespace(
            priority_hint=80,
            should_render_hint=False,
            reason_tags=("content",),
            suppression_hint=None,
        ),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
        topic_hit_score=88,
        topic_uncertainty_score=14,
        topic_breakdown={"anchor_match": 40},
    )
    runner.project_frontier = Mock(return_value=[selected])  # type: ignore[method-assign]

    decision = runner.next_decision(db)

    assert decision["selected"]["topic_hit_score"] == 88
    assert decision["selected"]["topic_uncertainty_score"] == 14
    assert decision["selected"]["topic_breakdown"] == {"anchor_match": 40}
    assert decision["strategy"]["name"] == "single-topic-best-first"
    assert decision["strategy"]["focus_policy"] == {
        "mode": "soft-focus",
        "irrelevant_page_outlink_policy": "score",
    }


def test_run_next_prefers_higher_priority_candidates() -> None:
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    low = _url(url_id=2, original_url="https://example.com/image.jpg", path="/image.jpg")
    high = _url(url_id=1, original_url="https://example.com/article/interesting-post", path="/article/interesting-post")
    db.query.return_value = _query_with_rows([(low, full, apex), (high, full, apex)])

    def hints_for(url: str, latest_state=None):
        if "article" in url:
            return _hints(priority=80, should_render=True)
        return _hints(priority=-40, should_render=False, suppression="non-html-asset", reason_tags=("asset",))

    runner = FrontierRunner(evaluate_path_heuristics_fn=hints_for)
    runner.script_execution = Mock()
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )
    runner._run_next_from_projection_fallback(db)

    assert "article" in runner.script_execution.execute_url.call_args.kwargs["url"]


def test_project_frontier_prefers_persisted_frontier_state_scores() -> None:
    runner = _runner_with_hints(_hints(priority=15, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/article", path="/article")
    state = TopicFrontierState(
        id=10,
        url_id=1,
        crawl_status="retry",
        priority_score=91,
        topic_score=88,
        uncertainty_score=17,
        retry_after=datetime.now(UTC) - timedelta(minutes=1),
        score_breakdown_json={"anchor_match": 44},
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    projected = runner.project_frontier(db, limit=10, include_suppressed=True)

    assert len(projected) == 1
    assert projected[0].status == "retry"
    assert projected[0].hints.priority_hint == 91
    assert projected[0].topic_hit_score == 88
    assert projected[0].topic_uncertainty_score == 17
    assert projected[0].topic_breakdown == {"anchor_match": 44}


def test_project_frontier_orders_by_topic_score_then_uncertainty_before_generic_priority() -> None:
    runner = _runner_with_hints(_hints(priority=10, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    high_priority_low_topic = _url(
        url_id=1,
        original_url="https://example.com/high-priority-low-topic",
        path="/high-priority-low-topic",
    )
    high_topic_low_uncertainty = _url(
        url_id=2,
        original_url="https://example.com/high-topic-low-uncertainty",
        path="/high-topic-low-uncertainty",
    )
    high_topic_high_uncertainty = _url(
        url_id=3,
        original_url="https://example.com/high-topic-high-uncertainty",
        path="/high-topic-high-uncertainty",
    )
    db.query.return_value = _query_with_rows(
        [
            (
                high_priority_low_topic,
                full,
                apex,
                TopicFrontierState(
                    id=1,
                    url_id=1,
                    crawl_status="queued",
                    priority_score=95,
                    topic_score=20,
                    uncertainty_score=80,
                ),
            ),
            (
                high_topic_low_uncertainty,
                full,
                apex,
                TopicFrontierState(
                    id=2,
                    url_id=2,
                    crawl_status="queued",
                    priority_score=10,
                    topic_score=80,
                    uncertainty_score=10,
                ),
            ),
            (
                high_topic_high_uncertainty,
                full,
                apex,
                TopicFrontierState(
                    id=3,
                    url_id=3,
                    crawl_status="queued",
                    priority_score=5,
                    topic_score=80,
                    uncertainty_score=60,
                ),
            ),
        ]
    )

    projected = runner.project_frontier(db, limit=10, include_suppressed=True)

    assert [item.frontier_id for item in projected] == [3, 2, 1]


def test_project_frontier_applies_bounded_branch_yield_adjustment_to_ranking() -> None:
    runner = _runner_with_hints(_hints(priority=10, should_render=False))
    db = Mock()
    high_apex = ApexDomain(id=1, apex_hostname="high.example.com", cooldown_until=None)
    low_apex = ApexDomain(id=2, apex_hostname="low.example.com", cooldown_until=None)
    high_full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    low_full = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    high_url = _url(url_id=1, original_url="https://high.example.com/article", path="/article")
    low_url = _url(url_id=2, original_url="https://low.example.com/article", path="/article")
    candidate_query = _query_with_rows(
        [
            (
                high_url,
                high_full,
                high_apex,
                TopicFrontierState(
                    id=1,
                    url_id=1,
                    crawl_status="queued",
                    priority_score=50,
                    topic_score=50,
                    uncertainty_score=20,
                ),
            ),
            (
                low_url,
                low_full,
                low_apex,
                TopicFrontierState(
                    id=2,
                    url_id=2,
                    crawl_status="queued",
                    priority_score=55,
                    topic_score=55,
                    uncertainty_score=20,
                ),
            ),
        ]
    )
    branch_yield_query = _branch_yield_query_with_rows(
        [
            BranchYieldMetric(
                scope_type="host",
                scope_key="high.example.com",
                yield_score=80,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            ),
            BranchYieldMetric(
                scope_type="host",
                scope_key="low.example.com",
                yield_score=-80,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            ),
        ]
    )

    def query_for(*args):
        if args == (BranchYieldMetric,):
            return branch_yield_query
        return candidate_query

    db.query.side_effect = query_for

    projected = runner.project_frontier(db, limit=2, include_suppressed=True)

    assert [item.url.original_url for item in projected] == [
        "https://high.example.com/article",
        "https://low.example.com/article",
    ]
    assert projected[0].topic_breakdown["branch_yield_adjustment"] == 10
    assert projected[0].branch_yield_adjustment == 10
    assert projected[1].topic_breakdown["branch_yield_adjustment"] == -10
    assert projected[1].branch_yield_adjustment == -10


def test_project_frontier_uses_branch_yield_for_current_topic_scorer_version() -> None:
    runner = _runner_with_hints(_hints(priority=10, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="versioned.example.com", cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://versioned.example.com/article", path="/article")
    candidate_query = _query_with_rows(
        [
            (
                url,
                full,
                apex,
                TopicFrontierState(
                    id=1,
                    url_id=1,
                    crawl_status="queued",
                    priority_score=50,
                    topic_score=50,
                    uncertainty_score=20,
                ),
            ),
        ]
    )
    branch_yield_query = _branch_yield_query_with_rows(
        [
            BranchYieldMetric(
                scope_type="host",
                scope_key="versioned.example.com",
                yield_score=80,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            ),
            BranchYieldMetric(
                scope_type="host",
                scope_key="versioned.example.com",
                yield_score=-80,
                scorer_version="other-scorer",
            ),
        ]
    )

    def query_for(*args):
        if args == (BranchYieldMetric,):
            return branch_yield_query
        return candidate_query

    db.query.side_effect = query_for

    projected = runner.project_frontier(db, limit=1, include_suppressed=True)

    assert projected[0].topic_breakdown["branch_yield_adjustment"] == 10
    assert projected[0].branch_yield_adjustment == 10


def test_project_frontier_applies_path_signature_branch_yield_within_same_host() -> None:
    runner = _runner_with_hints(_hints(priority=10, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="same.example.com", cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    post_url = _url(url_id=1, original_url="https://same.example.com/post/123", path="/post/123")
    search_url = _url(url_id=2, original_url="https://same.example.com/search/456", path="/search/456")
    candidate_query = _query_with_rows(
        [
            (
                search_url,
                full,
                apex,
                TopicFrontierState(
                    id=2,
                    url_id=2,
                    crawl_status="queued",
                    priority_score=50,
                    topic_score=50,
                    uncertainty_score=20,
                ),
            ),
            (
                post_url,
                full,
                apex,
                TopicFrontierState(
                    id=1,
                    url_id=1,
                    crawl_status="queued",
                    priority_score=50,
                    topic_score=50,
                    uncertainty_score=20,
                ),
            ),
        ]
    )
    branch_yield_query = _branch_yield_query_with_rows(
        [
            BranchYieldMetric(
                scope_type="path_signature",
                scope_key="/post/:id",
                path_signature="/post/:id",
                yield_score=80,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            ),
            BranchYieldMetric(
                scope_type="path_signature",
                scope_key="/search/:id",
                path_signature="/search/:id",
                yield_score=-80,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            ),
        ]
    )

    def query_for(*args):
        if args == (BranchYieldMetric,):
            return branch_yield_query
        return candidate_query

    db.query.side_effect = query_for

    projected = runner.project_frontier(db, limit=2, include_suppressed=True)

    assert [item.url.original_url for item in projected] == [
        "https://same.example.com/post/123",
        "https://same.example.com/search/456",
    ]
    assert projected[0].topic_breakdown["branch_yield_adjustment"] == 10
    assert projected[0].branch_yield_adjustment == 10
    assert projected[0].branch_yield_score is None
    assert projected[1].topic_breakdown["branch_yield_adjustment"] == -10
    assert projected[1].branch_yield_adjustment == -10
    assert projected[1].branch_yield_score is None


def test_project_frontier_caps_combined_host_and_path_branch_yield_adjustment() -> None:
    runner = _runner_with_hints(_hints(priority=10, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="same.example.com", cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://same.example.com/post/123", path="/post/123")
    candidate_query = _query_with_rows(
        [
            (
                url,
                full,
                apex,
                TopicFrontierState(
                    id=1,
                    url_id=1,
                    crawl_status="queued",
                    priority_score=50,
                    topic_score=50,
                    uncertainty_score=20,
                ),
            ),
        ]
    )
    branch_yield_query = _branch_yield_query_with_rows(
        [
            BranchYieldMetric(
                scope_type="host",
                scope_key="same.example.com",
                host_key="same.example.com",
                yield_score=80,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            ),
            BranchYieldMetric(
                scope_type="path_signature",
                scope_key="/post/:id",
                path_signature="/post/:id",
                yield_score=80,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            ),
        ]
    )

    def query_for(*args):
        if args == (BranchYieldMetric,):
            return branch_yield_query
        return candidate_query

    db.query.side_effect = query_for

    projected = runner.project_frontier(db, limit=1, include_suppressed=True)

    assert projected[0].topic_breakdown["branch_yield_adjustment"] == 10
    assert projected[0].branch_yield_adjustment == 10
    assert projected[0].branch_yield_score == 80


def test_project_frontier_uses_branch_yield_for_active_topic_scorer_version() -> None:
    runner = _runner_with_hints(_hints(priority=10, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="active.example.com", cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://active.example.com/article", path="/article")
    candidate_query = _query_with_rows(
        [
            (
                url,
                full,
                apex,
                TopicFrontierState(
                    id=1,
                    url_id=1,
                    crawl_status="queued",
                    priority_score=50,
                    topic_score=50,
                    uncertainty_score=20,
                ),
            ),
        ]
    )
    active_query = Mock()
    active_query.filter.return_value = active_query
    active_query.order_by.return_value = active_query
    active_query.first.return_value = TopicScorerVersion(
        version="topic-link-rule-v1-learned-7",
        status="active",
        scorer_kind="rule_weighted_topic_link",
        weights_json={},
        thresholds_json={},
    )
    branch_yield_query = _branch_yield_query_with_rows(
        [
            BranchYieldMetric(
                scope_type="host",
                scope_key="active.example.com",
                yield_score=-80,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            ),
            BranchYieldMetric(
                scope_type="host",
                scope_key="active.example.com",
                yield_score=80,
                scorer_version="topic-link-rule-v1-learned-7",
            ),
        ]
    )

    def query_for(*args):
        if args == (TopicScorerVersion,):
            return active_query
        if args == (BranchYieldMetric,):
            return branch_yield_query
        return candidate_query

    db.query.side_effect = query_for

    projected = runner.project_frontier(db, limit=1, include_suppressed=True)

    assert projected[0].scorer_version == "topic-link-rule-v1-learned-7"
    assert projected[0].topic_breakdown["branch_yield_adjustment"] == 10
    assert projected[0].branch_yield_adjustment == 10


def test_run_next_records_active_scorer_version_in_decision_audit() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="active.example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://active.example.com/test", path="/test")
    candidate_query = _query_with_rows([(url, full, apex)])
    active_query = Mock()
    active_query.filter.return_value = active_query
    active_query.order_by.return_value = active_query
    active_query.first.return_value = TopicScorerVersion(
        version="topic-link-rule-v1-learned-7",
        status="active",
        scorer_kind="rule_weighted_topic_link",
        weights_json={},
        thresholds_json={},
    )
    branch_yield_query = _branch_yield_query_with_rows([])
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = HostBudgetState(
        id=7,
        apex_domain_id=1,
        host_key="active.example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=1,
    )
    job_query = Mock()
    job_query.filter.return_value.order_by.return_value.one_or_none.return_value = None

    def query_for(*args):
        if args == (TopicScorerVersion,):
            return active_query
        if args == (BranchYieldMetric,):
            return branch_yield_query
        if args == (HostBudgetState,):
            return budget_query
        if args == (CrawlJob,):
            return job_query
        return candidate_query

    db.query.side_effect = query_for
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    audit = _attempt_decision_evidence(db)
    assert audit.decision_json["selected"]["scorer_version"] == "topic-link-rule-v1-learned-7"
    assert audit.result_json["scorer_version"] == "topic-link-rule-v1-learned-7"


def test_project_frontier_queries_persisted_frontier_state() -> None:
    runner = _runner_with_hints(_hints(priority=15, should_render=False))
    db = Mock()
    db.query.return_value = _query_with_rows([])

    runner.project_frontier(db, limit=10, include_suppressed=True)

    db.query.assert_any_call(Url, FullDomain, ApexDomain, TopicFrontierState)
    db.query.assert_any_call(BranchYieldMetric)


def test_project_frontier_keeps_domain_policy_over_persisted_queued_state() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=True))
    db = Mock()
    apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        status="banned",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=None,
    )
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/article", path="/article")
    state = TopicFrontierState(
        id=12,
        url_id=1,
        crawl_status="queued",
        priority_score=80,
        topic_score=70,
        uncertainty_score=20,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    assert runner.project_frontier(db, limit=10, include_suppressed=False) == []

    projected = runner.project_frontier(db, limit=10, include_suppressed=True)
    assert projected[0].status == "suppressed"
    assert projected[0].hints.suppression_hint == "domain-banned"


def test_project_frontier_uses_persisted_suppression_reason() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=True))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/search?q=test", path="/search?q=test")
    state = TopicFrontierState(
        id=11,
        url_id=1,
        crawl_status="suppressed",
        priority_score=1,
        topic_score=0,
        uncertainty_score=100,
        suppression_reason="calendar-trap",
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    projected = runner.project_frontier(db, limit=10, include_suppressed=True)

    assert len(projected) == 1
    assert projected[0].status == "suppressed"
    assert projected[0].hints.priority_hint == 1
    assert projected[0].hints.suppression_hint == "calendar-trap"
    assert "calendar-trap" in projected[0].hints.reason_tags


def test_project_frontier_hard_focus_suppresses_outlinks_from_irrelevant_source_page() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=False))
    runner._runtime_frontier_strategy = frontier_strategy_descriptor_from_json(
        name="single-topic-best-first",
        version="single-topic-best-first-hard-focus",
        descriptor_json={
            "focus_policy": {
                "mode": "hard-focus",
                "irrelevant_page_outlink_policy": "discard",
            }
        },
    )
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    source_url = _url(url_id=1, original_url="https://example.com/archive", path="/archive")
    child_url = _url(url_id=2, original_url="https://example.com/archive/page-2", path="/archive/page-2")
    source_state = TopicFrontierState(
        id=11,
        url_id=1,
        crawl_status="revisit",
        priority_score=20,
        topic_score=0,
        uncertainty_score=10,
    )
    child_state = TopicFrontierState(
        id=12,
        url_id=2,
        discovery_source_url_id=1,
        crawl_status="queued",
        priority_score=70,
        topic_score=30,
        uncertainty_score=40,
    )
    db.query.return_value = _query_with_rows([(source_url, full, apex, source_state), (child_url, full, apex, child_state)])

    projected = runner.project_frontier(db, limit=10, include_suppressed=True)
    child = next(item for item in projected if item.frontier_id == 2)

    assert child.status == "suppressed"
    assert child.hints.suppression_hint == "hard-focus-source-irrelevant"
    assert "hard-focus-source-irrelevant" in child.hints.reason_tags


def test_project_frontier_soft_focus_keeps_outlinks_from_irrelevant_source_page_scoreable() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    source_url = _url(url_id=1, original_url="https://example.com/archive", path="/archive")
    child_url = _url(url_id=2, original_url="https://example.com/archive/page-2", path="/archive/page-2")
    source_state = TopicFrontierState(
        id=11,
        url_id=1,
        crawl_status="revisit",
        priority_score=20,
        topic_score=0,
        uncertainty_score=10,
    )
    child_state = TopicFrontierState(
        id=12,
        url_id=2,
        discovery_source_url_id=1,
        crawl_status="queued",
        priority_score=70,
        topic_score=30,
        uncertainty_score=40,
    )
    db.query.return_value = _query_with_rows([(source_url, full, apex, source_state), (child_url, full, apex, child_state)])

    projected = runner.project_frontier(db, limit=10, include_suppressed=True)
    child = next(item for item in projected if item.frontier_id == 2)

    assert child.status == "queued"
    assert child.hints.suppression_hint is None


def test_project_frontier_rendering_policy_always_overrides_path_render_hint() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=False))
    runner._runtime_frontier_strategy = frontier_strategy_descriptor_from_json(
        name="single-topic-best-first",
        version="single-topic-best-first-render-always",
        descriptor_json={"rendering_policy": {"browser_capture_mode": "always"}},
    )
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/static", path="/static")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    projected = runner.project_frontier(db, limit=1, include_suppressed=True)

    assert projected[0].hints.should_render_hint is True
    assert "rendering-policy-always" in projected[0].hints.reason_tags


def test_project_frontier_rendering_policy_never_overrides_path_render_hint() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=True, reason_tags=("render-hint",)))
    runner._runtime_frontier_strategy = frontier_strategy_descriptor_from_json(
        name="single-topic-best-first",
        version="single-topic-best-first-render-never",
        descriptor_json={"rendering_policy": {"browser_capture_mode": "never"}},
    )
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/app", path="/app")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    projected = runner.project_frontier(db, limit=1, include_suppressed=True)

    assert projected[0].hints.should_render_hint is False
    assert "rendering-policy-never" in projected[0].hints.reason_tags


def test_project_frontier_uses_active_database_frontier_strategy_focus_policy() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    source_url = _url(url_id=1, original_url="https://example.com/archive", path="/archive")
    child_url = _url(url_id=2, original_url="https://example.com/archive/page-2", path="/archive/page-2")
    source_state = TopicFrontierState(
        id=11,
        url_id=1,
        crawl_status="revisit",
        priority_score=20,
        topic_score=0,
        uncertainty_score=10,
    )
    child_state = TopicFrontierState(
        id=12,
        url_id=2,
        discovery_source_url_id=1,
        crawl_status="queued",
        priority_score=70,
        topic_score=30,
        uncertainty_score=40,
    )
    active_strategy = FrontierStrategyVersion(
        name="single-topic-best-first",
        version="single-topic-best-first-hard-focus",
        status="active",
        descriptor_json={
            "focus_policy": {
                "mode": "hard-focus",
                "irrelevant_page_outlink_policy": "discard",
            }
        },
    )
    candidate_query = _query_with_rows([(source_url, full, apex, source_state), (child_url, full, apex, child_state)])
    strategy_query = Mock()
    strategy_query.filter.return_value = strategy_query
    strategy_query.order_by.return_value = strategy_query
    strategy_query.first.return_value = active_strategy
    topic_scorer_query = Mock()
    topic_scorer_query.filter.return_value = topic_scorer_query
    topic_scorer_query.order_by.return_value = topic_scorer_query
    topic_scorer_query.first.return_value = None

    def query_for(*args):
        if args == (FrontierStrategyVersion,):
            return strategy_query
        if args == (TopicScorerVersion,):
            return topic_scorer_query
        if args == (BranchYieldMetric,):
            return _branch_yield_query_with_rows([])
        return candidate_query

    db.query.side_effect = query_for

    projected = runner.project_frontier(db, limit=10, include_suppressed=True)
    child = next(item for item in projected if item.frontier_id == 2)

    assert child.status == "suppressed"
    assert child.hints.suppression_hint == "hard-focus-source-irrelevant"


def test_project_frontier_uses_active_database_frontier_strategy_ranking_factors_for_live_order() -> None:
    runner = _runner_with_hints(_hints(priority=10, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    high_topic_low_priority = _url(
        url_id=1,
        original_url="https://example.com/high-topic-low-priority",
        path="/high-topic-low-priority",
    )
    low_topic_high_priority = _url(
        url_id=2,
        original_url="https://example.com/low-topic-high-priority",
        path="/low-topic-high-priority",
    )
    active_strategy = FrontierStrategyVersion(
        name="single-topic-best-first",
        version="single-topic-best-first-priority-live",
        status="active",
        descriptor_json={
            "ranking_factors": ["domain_eligibility", "suppression", "path_priority"],
        },
    )
    candidate_query = _query_with_rows(
        [
            (
                high_topic_low_priority,
                full,
                apex,
                TopicFrontierState(
                    id=1,
                    url_id=1,
                    crawl_status="queued",
                    priority_score=5,
                    topic_score=90,
                    uncertainty_score=10,
                ),
            ),
            (
                low_topic_high_priority,
                full,
                apex,
                TopicFrontierState(
                    id=2,
                    url_id=2,
                    crawl_status="queued",
                    priority_score=95,
                    topic_score=10,
                    uncertainty_score=10,
                ),
            ),
        ]
    )
    strategy_query = Mock()
    strategy_query.filter.return_value = strategy_query
    strategy_query.order_by.return_value = strategy_query
    strategy_query.first.return_value = active_strategy
    topic_scorer_query = Mock()
    topic_scorer_query.filter.return_value = topic_scorer_query
    topic_scorer_query.order_by.return_value = topic_scorer_query
    topic_scorer_query.first.return_value = None

    def query_for(*args):
        if args == (FrontierStrategyVersion,):
            return strategy_query
        if args == (TopicScorerVersion,):
            return topic_scorer_query
        if args == (BranchYieldMetric,):
            return _branch_yield_query_with_rows([])
        return candidate_query

    db.query.side_effect = query_for

    projected = runner.project_frontier(db, limit=10, include_suppressed=True)

    assert [item.frontier_id for item in projected] == [2, 1]


def test_run_next_updates_frontier_state_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/frontier-success", path="/frontier-success")
    state = TopicFrontierState(
        id=13,
        url_id=1,
        crawl_status="queued",
        priority_score=80,
        topic_score=75,
        uncertainty_score=25,
        selected_count=0,
        success_count=0,
        failure_count=0,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=150, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    assert state.last_selected_at is not None
    assert state.selected_count == 1
    assert state.success_count == 1
    assert state.failure_count == 0
    assert state.crawl_status == "revisit"
    assert state.retry_after is None
    assert state.revisit_after is not None
    assert state.next_eligible_at == state.revisit_after


@pytest.mark.parametrize(
    ("revisit_hint", "expected_delay"),
    [
        ("rapid", timedelta(hours=1)),
        ("normal", timedelta(days=7)),
        ("slow", timedelta(days=30)),
        ("rare", timedelta(days=90)),
    ],
)
def test_run_next_sets_revisit_after_from_revisit_hint_on_success(
    revisit_hint: str,
    expected_delay: timedelta,
) -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True, revisit_hint=revisit_hint))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url=f"https://example.com/{revisit_hint}", path=f"/{revisit_hint}")
    state = TopicFrontierState(
        id=13,
        url_id=1,
        crawl_status="queued",
        priority_score=80,
        topic_score=75,
        uncertainty_score=25,
        selected_count=0,
        success_count=0,
        failure_count=0,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=150, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    assert state.last_selected_at is not None
    assert state.revisit_after == state.last_selected_at + expected_delay
    assert state.next_eligible_at == state.revisit_after


def test_run_next_updates_frontier_state_on_failure() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/frontier-failure", path="/frontier-failure")
    state = TopicFrontierState(
        id=14,
        url_id=1,
        crawl_status="queued",
        priority_score=80,
        topic_score=75,
        uncertainty_score=25,
        selected_count=0,
        success_count=0,
        failure_count=0,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner._run_next_from_projection_fallback(db)

    assert state.last_selected_at is not None
    assert state.selected_count == 1
    assert state.success_count == 0
    assert state.failure_count == 1
    assert state.crawl_status == "retry"
    assert state.retry_after is not None
    assert state.revisit_after is None
    assert state.next_eligible_at == state.retry_after


def test_run_next_does_not_execute_future_retry_state() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    future = datetime.now(UTC) + timedelta(hours=1)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/future-retry", path="/future-retry")
    state = TopicFrontierState(
        id=15,
        url_id=1,
        crawl_status="retry",
        priority_score=80,
        topic_score=75,
        uncertainty_score=25,
        retry_after=future,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    runner.script_execution.execute_url.assert_not_called()
    projected = runner.project_frontier(db, include_suppressed=True)
    assert projected[0].status == "blocked"
    assert projected[0].next_eligible_at == future


def test_run_next_does_not_execute_future_revisit_state() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    future = datetime.now(UTC) + timedelta(days=3)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/future-revisit", path="/future-revisit")
    state = TopicFrontierState(
        id=16,
        url_id=1,
        crawl_status="revisit",
        priority_score=80,
        topic_score=75,
        uncertainty_score=25,
        revisit_after=future,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    runner.script_execution.execute_url.assert_not_called()
    projected = runner.project_frontier(db, include_suppressed=True)
    assert projected[0].status == "blocked"
    assert projected[0].next_eligible_at == future


def test_run_next_does_not_execute_retired_frontier_state() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/retired", path="/retired")
    state = TopicFrontierState(
        id=17,
        url_id=1,
        crawl_status="retired",
        priority_score=80,
        topic_score=75,
        uncertainty_score=25,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    result = runner._run_next_from_projection_fallback(db)

    assert result is None
    runner.script_execution.execute_url.assert_not_called()


def test_project_frontier_limit_applies_after_projection() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    urls = [_url(url_id=i, original_url=f"https://example.com/thread/{i}", path=f"/thread/{i}") for i in range(1, 6)]
    db.query.return_value = _query_with_rows([(url, full, apex) for url in reversed(urls)])

    projected = runner.project_frontier(db, limit=3, include_suppressed=False)

    assert len(projected) == 3
    assert [item.url.id for item in projected] == [1, 2, 3]


def test_project_frontier_suppresses_canonical_duplicate_urls_in_diagnostics() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=True))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    canonical = _url(
        url_id=1,
        original_url="https://Example.com/thread/1?utm_source=newsletter#comments",
        path="/thread/1",
    )
    duplicate = _url(
        url_id=2,
        original_url="https://example.com/thread/1/",
        path="/thread/1/",
    )
    db.query.return_value = _query_with_rows([(canonical, full, apex), (duplicate, full, apex)])

    visible = runner.project_frontier(db, include_suppressed=False)
    diagnostic = runner.project_frontier(db, include_suppressed=True)

    assert [item.url.id for item in visible] == [1]
    assert [item.url.id for item in diagnostic] == [1, 2]
    assert diagnostic[0].status == "queued"
    assert diagnostic[1].status == "suppressed"
    assert diagnostic[1].hints.suppression_hint == "duplicate-canonical-url"
    assert "duplicate-canonical-url" in diagnostic[1].hints.reason_tags
    assert diagnostic[0].canonical_key == "https://example.com/thread/1"
    assert diagnostic[1].canonical_key == "https://example.com/thread/1"
    assert diagnostic[1].duplicate_of_frontier_id == 1


def test_project_frontier_suppresses_url_disallowed_by_persisted_robots_body() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=False))
    db = Mock()
    apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=None,
        notes_json={"robots_txt_body": "User-agent: *\nDisallow: /private\n"},
    )
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/private/page", path="/private/page")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    [item] = runner.project_frontier(db, include_suppressed=True)

    assert item.status == "suppressed"
    assert item.hints.suppression_hint == "robots-disallowed"
    assert "robots-disallowed" in item.hints.reason_tags
    assert item.robots_policy_evidence["status"] == "disallowed"
    assert item.robots_policy_evidence["result"]["allowed"] is False
    assert item.robots_policy_evidence["source"] == "apex_domain.notes_json.robots_txt_body"


def test_project_frontier_blocks_candidate_until_robots_crawl_delay_elapsed() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=False))
    db = Mock()
    recent_attempt = datetime.now(UTC) - timedelta(seconds=5)
    apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=None,
        notes_json={"robots_txt_body": "User-agent: WebArchiverBot\nAllow: /\nCrawl-delay: 30\n"},
    )
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    recently_attempted = _url(
        url_id=1,
        original_url="https://example.com/recent",
        path="/recent",
        last_attempted_at=recent_attempt,
    )
    candidate = _url(url_id=2, original_url="https://example.com/public/page", path="/public/page")
    db.query.return_value = _query_with_rows([(recently_attempted, full, apex), (candidate, full, apex)])

    projected = runner.project_frontier(db, include_suppressed=True)

    candidate_item = next(item for item in projected if item.url.id == 2)
    assert candidate_item.status == "blocked"
    assert candidate_item.hints.suppression_hint is None
    assert "robots-crawl-delay" in candidate_item.hints.reason_tags
    assert candidate_item.next_eligible_at == recent_attempt + timedelta(seconds=30)
    assert candidate_item.robots_policy_evidence["result"]["crawl_delay_seconds"] == 30


def test_project_frontier_blocks_candidate_until_robots_request_rate_window_allows_next_request() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=False))
    db = Mock()
    now = datetime.now(UTC)
    recent_attempt = now - timedelta(seconds=50)
    attempt_outside_window = now - timedelta(seconds=400)
    apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=None,
        notes_json={"robots_txt_body": "User-agent: WebArchiverBot\nAllow: /\nRequest-rate: 1/60\n"},
    )
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    older_attempted = _url(
        url_id=1,
        original_url="https://example.com/older",
        path="/older",
        last_attempted_at=attempt_outside_window,
    )
    recently_attempted = _url(
        url_id=2,
        original_url="https://example.com/recent",
        path="/recent",
        last_attempted_at=recent_attempt,
    )
    candidate = _url(url_id=3, original_url="https://example.com/public/page", path="/public/page")
    db.query.return_value = _query_with_rows(
        [
            (older_attempted, full, apex),
            (recently_attempted, full, apex),
            (candidate, full, apex),
        ]
    )

    projected = runner.project_frontier(db, include_suppressed=True)

    candidate_item = next(item for item in projected if item.url.id == 3)
    assert candidate_item.status == "blocked"
    assert candidate_item.hints.suppression_hint is None
    assert "robots-request-rate" in candidate_item.hints.reason_tags
    assert candidate_item.next_eligible_at == recent_attempt + timedelta(seconds=60)
    assert candidate_item.robots_policy_evidence["result"]["request_rate"] == {"requests": 1, "seconds": 60}


def test_run_next_records_allowed_persisted_robots_body_evidence() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=None,
        notes_json={
            "robots_txt_body": "User-agent: WebArchiverBot\nAllow: /\nCrawl-delay: 3\nRequest-rate: 2/10\n"
        },
    )
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/public/page", path="/public/page")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.result_json["robots_policy_evidence"] == {
        "status": "allowed",
        "target_url": "https://example.com/public/page",
        "robots_url": "https://example.com/robots.txt",
        "policy": {
            "source": "robots_policy",
            "respect_allow_disallow": True,
            "respect_crawl_delay": True,
            "respect_request_rate": True,
        },
        "source": "apex_domain.notes_json.robots_txt_body",
        "result": {
            "target_url": "https://example.com/public/page",
            "robots_url": "https://example.com/robots.txt",
            "user_agent": "WebArchiverBot",
            "allowed": True,
            "crawl_delay_seconds": 3,
            "request_rate": {"requests": 2, "seconds": 10},
            "source": "robots_body",
        },
    }


def test_next_decision_serializes_canonical_frontier_key() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=True))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=1,
        original_url="https://Example.com/thread/1?utm_source=newsletter#comments",
        path="/thread/1",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])

    decision = runner.next_decision(db)

    assert decision["selected"]["canonical_key"] == "https://example.com/thread/1"


def test_project_frontier_persists_compact_duplicate_cluster_hash_from_canonical_frontier_key() -> None:
    runner = FrontierRunner()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    state = TopicFrontierState(
        id=1,
        url_id=1,
        crawl_status="queued",
        priority_score=0,
        topic_score=0,
        uncertainty_score=100,
    )
    url = _url(
        url_id=1,
        original_url="https://Example.com/thread/1?utm_source=newsletter#comments",
        path="/thread/1",
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    projected = runner.project_frontier(db, include_suppressed=True)

    assert projected[0].canonical_key == "https://example.com/thread/1"
    assert state.duplicate_cluster_key == hashlib.sha256(b"https://example.com/thread/1").hexdigest()


def test_next_decision_includes_stormcrawler_style_status_flow_summary() -> None:
    db = Mock()
    future = datetime.now(UTC) + timedelta(minutes=10)
    queued_apex = ApexDomain(id=1, apex_hostname="queued.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    blocked_apex = ApexDomain(id=2, apex_hostname="blocked.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=future)
    suppressed_apex = ApexDomain(id=3, apex_hostname="assets.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    retired_apex = ApexDomain(id=4, apex_hostname="old.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    queued_url = _url(url_id=1, original_url="https://queued.example/article", path="/article")
    blocked_url = _url(url_id=2, original_url="https://blocked.example/article", path="/article")
    suppressed_url = _url(url_id=3, original_url="https://assets.example/logo.png", path="/logo.png")
    retired_url = _url(url_id=4, original_url="https://old.example/article", path="/article")
    db.query.return_value = _query_with_rows(
        [
            (queued_url, FullDomain(id=1, apex_domain_id=1, subdomain=None), queued_apex),
            (blocked_url, FullDomain(id=2, apex_domain_id=2, subdomain=None), blocked_apex),
            (suppressed_url, FullDomain(id=3, apex_domain_id=3, subdomain=None), suppressed_apex),
            (
                retired_url,
                FullDomain(id=4, apex_domain_id=4, subdomain=None),
                retired_apex,
                TopicFrontierState(
                    id=4,
                    url_id=4,
                    crawl_status="retired",
                    priority_score=10,
                    topic_score=0,
                    uncertainty_score=10,
                ),
            ),
        ]
    )

    def hints_for(url: str, latest_state=None):
        if url.endswith(".png"):
            return _hints(priority=-40, should_render=False, suppression="non-html-asset", reason_tags=("asset",))
        return _hints(priority=50, should_render=False)

    runner = FrontierRunner(evaluate_path_heuristics_fn=hints_for)

    decision = runner.next_decision(db)

    assert decision["status_flow_summary"] == {
        "profile": "stormcrawler-inspired-url-status-v1",
        "source": "runtime_frontier_projection",
        "status_counts": {
            "blocked": 1,
            "queued": 1,
            "retired": 1,
            "suppressed": 1,
        },
        "stage_counts": {
            "scheduler_selectable": 1,
            "waiting": 1,
            "suppressed": 1,
            "terminal": 1,
            "unknown": 0,
        },
    }


def test_next_decision_includes_heritrix_style_frontier_queue_summary() -> None:
    db = Mock()
    blocked_until = datetime.now(UTC) + timedelta(minutes=10)
    example_apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    blocked_apex = ApexDomain(id=2, apex_hostname="blocked.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=blocked_until)
    example_full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    blocked_full = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    article = _url(url_id=1, original_url="https://example.com/article", path="/article")
    asset = _url(url_id=2, original_url="https://example.com/static/logo.png", path="/static/logo.png")
    blocked = _url(url_id=3, original_url="https://blocked.example/article", path="/article")
    db.query.return_value = _query_with_rows(
        [
            (article, example_full, example_apex),
            (asset, example_full, example_apex),
            (blocked, blocked_full, blocked_apex),
        ]
    )

    def hints_for(url: str, latest_state=None):
        if url.endswith(".png"):
            return _hints(priority=-40, should_render=False, suppression="non-html-asset", reason_tags=("asset",))
        return _hints(priority=50, should_render=False)

    runner = FrontierRunner(evaluate_path_heuristics_fn=hints_for)

    decision = runner.next_decision(db)

    assert decision["frontier_queue_summary"] == {
        "profile": "heritrix-inspired-frontier-queue-summary-v1",
        "source": "runtime_frontier_projection",
        "queue_count": 2,
        "limit": 10,
        "truncated": False,
        "queue_limit": 10,
        "returned_queue_count": 2,
        "queue_truncated": False,
        "queues": [
            {
                "queue_key": "example.com",
                "total": 2,
                "eligible": 1,
                "blocked": 0,
                "suppressed": 1,
                "terminal": 0,
                "unknown": 0,
                "next_eligible_at": None,
                "max_priority": 50,
            },
            {
                "queue_key": "blocked.example",
                "total": 1,
                "eligible": 0,
                "blocked": 1,
                "suppressed": 0,
                "terminal": 0,
                "unknown": 0,
                "next_eligible_at": blocked_until.isoformat(),
                "max_priority": 50,
            },
        ],
    }


def test_host_pacing_profile_summarizes_wait_reasons_and_host_budget_pressure_without_urls() -> None:
    db = Mock()
    now = datetime.now(UTC)
    cooldown = now + timedelta(minutes=10)
    robots_attempt = now - timedelta(seconds=5)
    open_apex = ApexDomain(id=1, apex_hostname="open.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    cooldown_apex = ApexDomain(
        id=2,
        apex_hostname="cooldown.example",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=cooldown,
    )
    robots_apex = ApexDomain(
        id=3,
        apex_hostname="robots.example",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=None,
        notes_json={"robots_txt_body": "User-agent: *\nCrawl-delay: 30\n"},
    )
    open_full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    cooldown_full = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    robots_full = FullDomain(id=3, apex_domain_id=3, subdomain=None)
    open_url = _url(url_id=1, original_url="https://open.example/article", path="/article")
    cooldown_url = _url(url_id=2, original_url="https://cooldown.example/article", path="/article")
    robots_url = _url(
        url_id=3,
        original_url="https://robots.example/article",
        path="/article",
        last_attempted_at=robots_attempt,
    )
    retry_url = _url(url_id=4, original_url="https://open.example/retry", path="/retry")
    retry_state = TopicFrontierState(
        id=4,
        url_id=4,
        crawl_status="retry",
        priority_score=40,
        topic_score=50,
        uncertainty_score=20,
        next_eligible_at=now + timedelta(hours=1),
        retry_after=now + timedelta(hours=1),
    )
    frontier_query = _query_with_rows(
        [
            (open_url, open_full, open_apex),
            (cooldown_url, cooldown_full, cooldown_apex),
            (robots_url, robots_full, robots_apex),
            (retry_url, open_full, open_apex, retry_state),
        ]
    )
    budget_query = _query_with_rows(
        [
            HostBudgetState(
                id=1,
                apex_domain_id=1,
                host_key="open.example",
                status="active",
                cooldown_until=None,
                in_flight_count=1,
                allowed_concurrency=1,
                rolling_latency_ms=12000,
                target_latency_ms=5000,
                adaptive_delay_ms=3000,
            ),
            HostBudgetState(
                id=2,
                apex_domain_id=2,
                host_key="cooldown.example",
                status="paused",
                cooldown_until=cooldown,
                in_flight_count=0,
                allowed_concurrency=1,
            ),
        ]
    )

    def query_for(*entities):
        if entities and entities[0] is HostBudgetState:
            return budget_query
        return frontier_query

    db.query.side_effect = query_for
    runner = _runner_with_hints(_hints(priority=50, should_render=False, reason_tags=("content",)))

    result = runner.host_pacing_profile(db, limit=100)

    assert result == {
        "profile": "scrapy-autothrottle-inspired-host-pacing-profile-v1",
        "source": "runtime_frontier_projection_and_host_budget_states",
        "projected_url_count": 4,
        "projected_host_count": 3,
        "scheduler_selectable_count": 1,
        "waiting_count": 3,
        "suppressed_count": 0,
        "wait_reason_counts": {
            "domain_cooldown": 1,
            "frontier_next_eligible": 1,
            "robots_crawl_delay": 1,
        },
        "host_budget_count": 2,
        "host_budget_status_counts": {"active": 1, "paused": 1},
        "saturated_host_budget_count": 1,
        "cooldown_host_budget_count": 1,
        "latency_profile": {
            "observed_host_budget_count": 1,
            "target_latency_configured_count": 1,
            "over_target_latency_count": 1,
            "adaptive_delay_configured_count": 1,
        },
        "sample_coverage": {
            "projection_limit": 100,
            "projected_url_count": 4,
            "projection_truncated": False,
            "host_budget_limit": 100,
            "host_budget_count": 2,
            "host_budget_truncated": False,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_projection_only",
            "not_full_frontier_queue",
            "not_runtime_autothrottle_controller",
            "raw_urls_not_returned",
            "not_worker_lease",
        ],
    }
    dumped = json.dumps(result)
    assert "https://open.example" not in dumped
    assert "https://cooldown.example" not in dumped
    assert "https://robots.example" not in dumped


def test_frontier_cardinality_observation_profile_summarizes_projection_without_raw_urls() -> None:
    db = Mock()
    news_apex = ApexDomain(id=1, apex_hostname="news.example", success_count=0, failure_count=0, crawl_count=0)
    docs_apex = ApexDomain(id=2, apex_hostname="docs.example", success_count=0, failure_count=0, crawl_count=0)
    assets_apex = ApexDomain(id=3, apex_hostname="assets.example", success_count=0, failure_count=0, crawl_count=0)
    news_full = FullDomain(id=1, apex_domain_id=1, subdomain="www")
    news_cdn_full = FullDomain(id=2, apex_domain_id=1, subdomain="cdn")
    docs_full = FullDomain(id=3, apex_domain_id=2, subdomain=None)
    assets_full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    rows = [
        (
            _url(url_id=1, original_url="https://www.news.example/a", path="/a"),
            news_full,
            news_apex,
            TopicFrontierState(
                id=1,
                url_id=1,
                crawl_status="queued",
                priority_score=80,
                topic_score=95,
                uncertainty_score=10,
            ),
        ),
        (
            _url(url_id=2, original_url="https://cdn.news.example/a.js", path="/a.js"),
            news_cdn_full,
            news_apex,
            TopicFrontierState(
                id=2,
                url_id=2,
                crawl_status="suppressed",
                priority_score=5,
                topic_score=5,
                uncertainty_score=90,
            ),
        ),
        (
            _url(url_id=3, original_url="https://docs.example/guide", path="/guide"),
            docs_full,
            docs_apex,
            TopicFrontierState(
                id=3,
                url_id=3,
                crawl_status="retry",
                priority_score=60,
                topic_score=55,
                uncertainty_score=50,
            ),
        ),
        (
            _url(url_id=4, original_url="https://assets.example/img.png", path="/img.png"),
            assets_full,
            assets_apex,
            TopicFrontierState(
                id=4,
                url_id=4,
                crawl_status="blocked",
                priority_score=10,
                topic_score=10,
                uncertainty_score=80,
            ),
        ),
    ]
    db.query.return_value = _query_with_rows(rows)
    runner = _runner_with_hints(_hints(priority=50, should_render=False, reason_tags=("content",)))

    result = runner.frontier_cardinality_observation_profile(db, limit=100)

    assert result == {
        "profile": "datasketches-inspired-frontier-cardinality-observation-profile-v1",
        "source": "runtime_frontier_projection",
        "projected_url_count": 4,
        "observed_full_domain_count": 4,
        "observed_apex_domain_count": 3,
        "observed_host_queue_count": 3,
        "status_counts": {"blocked": 1, "queued": 1, "retry": 1, "suppressed": 1},
        "topic_score_bucket_counts": {"0-24": 2, "50-74": 1, "75-100": 1},
        "sketch_candidate_dimensions": ["url_id", "full_domain", "apex_domain", "host_queue", "topic_score_bucket"],
        "cardinality_plan_hint": {
            "sketch_family": "hll",
            "mergeable": True,
            "default_relative_standard_error": 0.01,
            "counter_scope": "per_shard_dimension",
        },
        "sample_coverage": {
            "limit": 100,
            "sampled_projection_fraction": 1.0,
            "truncated": False,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_projection_only",
            "not_full_frontier_queue",
            "not_runtime_hll_counter",
            "not_url_seen_store",
            "raw_urls_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://www.news.example" not in dumped
    assert "https://cdn.news.example" not in dumped
    assert "https://docs.example" not in dumped


def test_frontier_cardinality_observation_profile_does_not_mark_exact_limit_truncated() -> None:
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="news.example", success_count=0, failure_count=0, crawl_count=0)
    full = FullDomain(id=1, apex_domain_id=1, subdomain="www")
    rows = [
        (
            _url(url_id=1, original_url="https://www.news.example/a", path="/a"),
            full,
            apex,
            TopicFrontierState(
                id=1,
                url_id=1,
                crawl_status="queued",
                priority_score=80,
                topic_score=95,
                uncertainty_score=10,
            ),
        ),
        (
            _url(url_id=2, original_url="https://www.news.example/b", path="/b"),
            full,
            apex,
            TopicFrontierState(
                id=2,
                url_id=2,
                crawl_status="retry",
                priority_score=70,
                topic_score=55,
                uncertainty_score=20,
            ),
        ),
    ]
    db.query.return_value = _query_with_rows(rows)
    runner = _runner_with_hints(_hints(priority=50, should_render=False, reason_tags=("content",)))

    result = runner.frontier_cardinality_observation_profile(db, limit=2)

    assert result["projected_url_count"] == 2
    assert result["sample_coverage"] == {
        "limit": 2,
        "sampled_projection_fraction": 1.0,
        "truncated": False,
    }


def test_frontier_url_seen_observation_profile_summarizes_canonical_duplicates_without_raw_urls() -> None:
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="shop.example", success_count=0, failure_count=0, crawl_count=0)
    full = FullDomain(id=1, apex_domain_id=1, subdomain="www")
    other_apex = ApexDomain(id=2, apex_hostname="docs.example", success_count=0, failure_count=0, crawl_count=0)
    other_full = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    rows = [
        (
            _url(url_id=1, original_url="https://www.shop.example/product?utm_source=newsletter", path="/product"),
            full,
            apex,
            TopicFrontierState(id=1, url_id=1, crawl_status="queued", priority_score=80, topic_score=60, uncertainty_score=20),
        ),
        (
            _url(url_id=2, original_url="https://www.shop.example/product", path="/product"),
            full,
            apex,
            TopicFrontierState(id=2, url_id=2, crawl_status="queued", priority_score=70, topic_score=50, uncertainty_score=30),
        ),
        (
            _url(url_id=3, original_url="https://docs.example/guide", path="/guide"),
            other_full,
            other_apex,
            TopicFrontierState(id=3, url_id=3, crawl_status="retry", priority_score=60, topic_score=40, uncertainty_score=40),
        ),
    ]
    db.query.return_value = _query_with_rows(rows)
    runner = _runner_with_hints(_hints(priority=50, should_render=False, reason_tags=("content",)))

    result = runner.frontier_url_seen_observation_profile(db, limit=100, false_positive_rate=0.01)

    assert result["profile"] == "redisbloom-rocksdb-inspired-url-seen-observation-profile-v1"
    assert result["source"] == "runtime_frontier_projection"
    assert result["membership_model"] == "probabilistic_approximate_membership"
    assert result["projected_url_count"] == 3
    assert result["observed_canonical_key_count"] == 2
    assert result["canonical_duplicate_url_count"] == 1
    assert result["observed_duplicate_rate"] == 0.333
    assert result["status_counts"] == {"queued": 1, "retry": 1, "suppressed": 1}
    assert result["false_positive_budget"] == {
        "false_positive_rate": 0.01,
        "expected_false_positive_count_for_sample": 1,
        "budget_scope": "observed_canonical_key_count",
    }
    assert result["top_duplicate_cluster_limit"] == 10
    assert result["top_duplicate_cluster_count"] == 1
    assert result["top_duplicate_cluster_truncated"] is False
    assert result["top_duplicate_clusters"] == [
        {
            "canonical_hash_prefix": result["top_duplicate_clusters"][0]["canonical_hash_prefix"],
            "item_count": 2,
            "duplicate_item_count": 1,
            "kept_frontier_id": 1,
            "status_counts": {"queued": 1, "suppressed": 1},
        }
    ]
    assert len(result["top_duplicate_clusters"][0]["canonical_hash_prefix"]) == 16
    assert result["seen_filter_plan_hint"] == {
        "key_source": "scheduler.url_identity.canonical_frontier_key",
        "hash_algorithm": "sha256",
        "default_false_positive_rate": 0.01,
        "storage_candidates": ["RedisBloom Bloom filter", "RocksDB Bloom filter"],
    }
    assert result["sample_coverage"] == {
        "limit": 100,
        "sampled_projection_fraction": 1.0,
        "truncated": False,
    }
    assert result["limitations"] == [
        "compact_profile_only",
        "bounded_projection_only",
        "not_full_frontier_queue",
        "not_runtime_membership_check",
        "not_url_seen_store",
        "false_positive_possible",
        "raw_urls_not_returned",
    ]
    dumped = json.dumps(result)
    assert "https://www.shop.example" not in dumped
    assert "https://docs.example" not in dumped
    assert "utm_source" not in dumped


def test_frontier_url_seen_observation_profile_marks_top_duplicate_clusters_truncated() -> None:
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="shop.example", success_count=0, failure_count=0, crawl_count=0)
    full = FullDomain(id=1, apex_domain_id=1, subdomain="www")
    rows = []
    for index in range(11):
        first_url_id = index * 2 + 1
        second_url_id = first_url_id + 1
        path = f"/product-{index}"
        rows.extend(
            [
                (
                    _url(
                        url_id=first_url_id,
                        original_url=f"https://www.shop.example{path}?utm_source=newsletter",
                        path=path,
                    ),
                    full,
                    apex,
                    TopicFrontierState(
                        id=first_url_id,
                        url_id=first_url_id,
                        crawl_status="queued",
                        priority_score=80,
                        topic_score=60,
                        uncertainty_score=20,
                    ),
                ),
                (
                    _url(url_id=second_url_id, original_url=f"https://www.shop.example{path}", path=path),
                    full,
                    apex,
                    TopicFrontierState(
                        id=second_url_id,
                        url_id=second_url_id,
                        crawl_status="queued",
                        priority_score=70,
                        topic_score=50,
                        uncertainty_score=30,
                    ),
                ),
            ]
        )
    db.query.return_value = _query_with_rows(rows)
    runner = _runner_with_hints(_hints(priority=50, should_render=False, reason_tags=("content",)))

    result = runner.frontier_url_seen_observation_profile(db, limit=100, false_positive_rate=0.01)

    assert result["canonical_duplicate_url_count"] == 11
    assert result["top_duplicate_cluster_limit"] == 10
    assert result["top_duplicate_cluster_count"] == 10
    assert result["top_duplicate_cluster_truncated"] is True
    assert len(result["top_duplicate_clusters"]) == 10
    dumped = json.dumps(result)
    assert "https://www.shop.example" not in dumped
    assert "utm_source" not in dumped


def test_frontier_url_seen_observation_profile_does_not_mark_exact_limit_truncated() -> None:
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="shop.example", success_count=0, failure_count=0, crawl_count=0)
    full = FullDomain(id=1, apex_domain_id=1, subdomain="www")
    rows = [
        (
            _url(url_id=1, original_url="https://www.shop.example/a", path="/a"),
            full,
            apex,
            TopicFrontierState(
                id=1,
                url_id=1,
                crawl_status="queued",
                priority_score=80,
                topic_score=60,
                uncertainty_score=20,
            ),
        ),
        (
            _url(url_id=2, original_url="https://www.shop.example/b", path="/b"),
            full,
            apex,
            TopicFrontierState(
                id=2,
                url_id=2,
                crawl_status="retry",
                priority_score=70,
                topic_score=50,
                uncertainty_score=30,
            ),
        ),
    ]
    db.query.return_value = _query_with_rows(rows)
    runner = _runner_with_hints(_hints(priority=50, should_render=False, reason_tags=("content",)))

    result = runner.frontier_url_seen_observation_profile(db, limit=2)

    assert result["projected_url_count"] == 2
    assert result["sample_coverage"] == {
        "limit": 2,
        "sampled_projection_fraction": 1.0,
        "truncated": False,
    }


def test_frontier_scope_profile_summarizes_scope_without_raw_urls() -> None:
    db = Mock()
    blocked_until = datetime.now(UTC) + timedelta(minutes=10)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    runner = FrontierRunner()
    runner.project_frontier = Mock(
        return_value=[
            RuntimeFrontierItem(
                frontier_id=1,
                url=_url(url_id=1, original_url="https://example.com/ready", path="/ready"),
                full_domain=full,
                apex_domain=apex,
                hints=_hints(priority=50, should_render=False, reason_tags=("content", "new-candidate")),
                status="queued",
                eligible_by_domain=True,
                next_eligible_at=None,
                attempt_count=0,
            ),
            RuntimeFrontierItem(
                frontier_id=2,
                url=_url(url_id=2, original_url="https://example.com/waiting", path="/waiting"),
                full_domain=full,
                apex_domain=apex,
                hints=_hints(priority=40, should_render=False, reason_tags=("content",)),
                status="blocked",
                eligible_by_domain=False,
                next_eligible_at=blocked_until,
                attempt_count=1,
            ),
            RuntimeFrontierItem(
                frontier_id=3,
                url=_url(url_id=3, original_url="https://example.com/private-logo.png", path="/private-logo.png"),
                full_domain=full,
                apex_domain=apex,
                hints=_hints(priority=-20, should_render=False, suppression="non-html-asset", reason_tags=("asset",)),
                status="suppressed",
                eligible_by_domain=True,
                next_eligible_at=None,
                attempt_count=0,
            ),
            RuntimeFrontierItem(
                frontier_id=4,
                url=_url(url_id=4, original_url="https://example.com/done", path="/done"),
                full_domain=full,
                apex_domain=apex,
                hints=_hints(priority=10, should_render=False, reason_tags=("captured",)),
                status="captured",
                eligible_by_domain=True,
                next_eligible_at=None,
                attempt_count=1,
            ),
        ]
    )

    profile = runner.frontier_scope_profile(db, limit=10)

    assert profile["profile"] == "heritrix-inspired-frontier-scope-profile-v1"
    assert profile["input_count"] == 4
    assert profile["input_truncated"] is False
    assert profile["scope_decision_counts"] == {
        "in_scope_ready": 1,
        "in_scope_waiting": 1,
        "out_of_scope": 1,
        "terminal": 1,
    }
    assert {"rule": "suppression:passed", "candidate_count": 3} in profile["scope_rule_profiles"]
    assert {"rule": "time:waiting", "candidate_count": 1} in profile["scope_rule_profiles"]
    assert profile["suppression_hint_profiles"] == [{"suppression_hint": "non-html-asset", "candidate_count": 1}]
    dumped = json.dumps(profile)
    assert "https://example.com" not in dumped
    assert "private-logo" not in dumped


def test_frontier_crawl_trap_pressure_profile_summarizes_traps_without_raw_urls() -> None:
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    runner = FrontierRunner()
    runner.project_frontier = Mock(
        return_value=[
            RuntimeFrontierItem(
                frontier_id=1,
                url=_url(url_id=1, original_url="https://example.com/topic-hit", path="/topic-hit"),
                full_domain=full,
                apex_domain=apex,
                hints=_hints(
                    priority=70,
                    should_render=False,
                    reason_tags=("content", "topic-hit"),
                    path_class="content",
                ),
                status="queued",
                eligible_by_domain=True,
                next_eligible_at=None,
                attempt_count=0,
            ),
            RuntimeFrontierItem(
                frontier_id=2,
                url=_url(
                    url_id=2,
                    original_url="https://example.com/list?tag=a&tag=b&tag=c&tag=d",
                    path="/list",
                ),
                full_domain=full,
                apex_domain=apex,
                hints=_hints(
                    priority=-80,
                    should_render=False,
                    suppression="query-trap",
                    reason_tags=("query-trap", "query-search"),
                    path_class="query_trap",
                ),
                status="suppressed",
                eligible_by_domain=True,
                next_eligible_at=None,
                attempt_count=0,
            ),
            RuntimeFrontierItem(
                frontier_id=3,
                url=_url(url_id=3, original_url="https://example.com/search?q=topic", path="/search"),
                full_domain=full,
                apex_domain=apex,
                hints=_hints(
                    priority=-40,
                    should_render=False,
                    suppression="search-results",
                    reason_tags=("search", "query-search"),
                    path_class="search",
                ),
                status="suppressed",
                eligible_by_domain=True,
                next_eligible_at=None,
                attempt_count=0,
            ),
            RuntimeFrontierItem(
                frontier_id=4,
                url=_url(url_id=4, original_url="https://example.com/calendar/2026/05", path="/calendar/2026/05"),
                full_domain=full,
                apex_domain=apex,
                hints=_hints(
                    priority=1,
                    should_render=False,
                    suppression="calendar-trap",
                    reason_tags=("calendar-trap",),
                    path_class="content",
                ),
                status="suppressed",
                eligible_by_domain=True,
                next_eligible_at=None,
                attempt_count=0,
            ),
            RuntimeFrontierItem(
                frontier_id=5,
                url=_url(url_id=5, original_url="https://example.com/not-sampled", path="/not-sampled"),
                full_domain=full,
                apex_domain=apex,
                hints=_hints(priority=5, should_render=False, reason_tags=("content",), path_class="content"),
                status="queued",
                eligible_by_domain=True,
                next_eligible_at=None,
                attempt_count=0,
            ),
        ]
    )

    profile = runner.frontier_crawl_trap_pressure_profile(db, limit=4)

    assert profile["profile"] == "bubing-heritrix-inspired-frontier-crawl-trap-pressure-profile-v1"
    assert profile["source"] == "runtime_frontier_projection"
    assert profile["sampled_candidate_count"] == 4
    assert profile["sample_truncated"] is True
    assert profile["trap_candidate_count"] == 3
    assert profile["non_trap_candidate_count"] == 1
    assert profile["trap_candidate_rate"] == 0.75
    assert {"trap_signal": "path_class:query_trap", "candidate_count": 1} in profile["trap_signal_profiles"]
    assert {"trap_signal": "suppression:search-results", "candidate_count": 1} in profile["trap_signal_profiles"]
    assert {"suppression_hint": "calendar-trap", "candidate_count": 1} in profile["trap_suppression_hint_profiles"]
    assert {"reason_tag": "query-search", "candidate_count": 2} in profile["trap_reason_tag_profiles"]
    assert profile["trap_policy"]["classification_boundary"] == "crawl_trap_evidence_not_topic_negative_label"
    assert "not_auto_suppression_update" in profile["limitations"]
    dumped = json.dumps(profile)
    assert "https://example.com" not in dumped
    assert "topic-hit" not in dumped
    assert "calendar/2026/05" not in dumped
    runner.project_frontier.assert_called_once_with(db, limit=5, include_suppressed=True)


def test_next_decision_serializes_heritrix_style_decision_rule_evidence() -> None:
    db = Mock()
    blocked_until = datetime.now(UTC) + timedelta(minutes=10)
    allowed_apex = ApexDomain(id=1, apex_hostname="allowed.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    blocked_apex = ApexDomain(id=2, apex_hostname="blocked.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=blocked_until)
    allowed_full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    blocked_full = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    allowed = _url(url_id=1, original_url="https://allowed.example/article", path="/article")
    blocked = _url(url_id=2, original_url="https://blocked.example/article", path="/article")
    db.query.return_value = _query_with_rows(
        [
            (allowed, allowed_full, allowed_apex),
            (blocked, blocked_full, blocked_apex),
        ]
    )
    runner = _runner_with_hints(_hints(priority=50, should_render=False, reason_tags=("content", "topic-hit")))

    decision = runner.next_decision(db)

    assert decision["selected"]["decision_rule_evidence"] == {
        "profile": "heritrix-inspired-frontier-decision-rule-evidence-v1",
        "source": "runtime_frontier_projection",
        "final_decision": "scheduler_selectable",
        "rules": [
            {"rule": "status", "decision": "selectable_status", "evidence": {"status": "queued"}},
            {"rule": "domain_eligibility", "decision": "passed", "evidence": {"eligible_by_domain": True}},
            {
                "rule": "suppression",
                "decision": "passed",
                "evidence": {"suppression_hint": None, "reason_tags": ["content", "topic-hit"]},
            },
            {"rule": "time", "decision": "passed", "evidence": {"next_eligible_at": None}},
        ],
    }
    blocked_item = next(
        item for item in decision["frontier_queue_summary"]["queues"] if item["queue_key"] == "blocked.example"
    )
    assert blocked_item["blocked"] == 1


def test_run_next_uses_current_failure_count_for_attempt_number() -> None:
    runner = _runner_with_hints(_hints(priority=70, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=80,
        original_url="https://example.com/retry-me",
        path="/retry-me",
        consecutive_failures=2,
        last_attempted_at=datetime.now(UTC),
        last_http_status=503,
        last_error_kind="TimeoutError",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("boom")

    with pytest.raises(RuntimeError):
        runner._run_next_from_projection_fallback(db)

    assert url.consecutive_failures == 3
    assert apex.failure_count == 1
    assert apex.cooldown_until is not None


def test_frontier_runner_uses_stable_candidate_row_order() -> None:
    runner = FrontierRunner()
    db = Mock()
    query_mock = _query_with_rows([])
    db.query.return_value = query_mock

    runner._candidate_rows(db)

    query_mock.order_by.assert_called_once()


def test_sync_frontier_ready_queue_item_materializes_compact_ready_row() -> None:
    runner = FrontierRunner()
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = None
    projection_now = datetime(2026, 5, 20, 12, 3, 45, tzinfo=UTC)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=87)
    item = RuntimeFrontierItem(
        frontier_id=9,
        url=_url(url_id=9, original_url="https://Example.com/thread/1/?utm_source=x#comments", path="/thread/1/"),
        full_domain=full,
        apex_domain=apex,
        hints=_hints(priority=87, should_render=True, reason_tags=("content",)),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
        frontier_state=state,
    )

    row = runner.sync_frontier_ready_queue_item(
        db,
        item,
        partition_count=128,
        ready_bucket_seconds=300,
        projection_now=projection_now,
    )

    assert isinstance(row, FrontierReadyQueue)
    assert row.url_id == 9
    assert row.topic_frontier_state_id == 12
    assert row.apex_domain_id == 3
    assert row.full_domain_id == 4
    assert row.ready_at == projection_now
    assert row.ready_bucket == int(projection_now.timestamp()) // 300 * 300
    assert row.priority_score == 87
    assert row.priority_desc == -87
    assert row.crawl_status == "queued"
    assert row.eligible_by_domain is True
    assert row.suppression_hint is None
    assert row.should_render is True
    assert row.canonical_hash_prefix == hashlib.sha256(b"https://example.com/thread/1").hexdigest()[:16]
    assert row.host_hash_prefix == hashlib.sha256(b"example.com").hexdigest()[:16]
    assert row.row_key_json["profile"] == "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"
    assert row.row_key_json["partition_key"]["shard_id"] == row.shard_id
    assert row.row_key_json["clustering_key"]["url_id"] == 9
    assert row.row_key_json["value_shape"]["url_digest64"] == row.canonical_hash_prefix
    db.add.assert_called_once_with(row)


def test_sync_frontier_ready_queue_item_persists_topic_score_bucket_and_branch_yield_score() -> None:
    runner = FrontierRunner()
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = None
    projection_now = datetime(2026, 5, 22, 12, 0, tzinfo=UTC)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=87, topic_score=72)
    item = RuntimeFrontierItem(
        frontier_id=9,
        url=_url(url_id=9, original_url="https://example.com/a", path="/a"),
        full_domain=full,
        apex_domain=apex,
        hints=_hints(priority=87, should_render=False),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
        frontier_state=state,
        topic_hit_score=72,
        branch_yield_score=18,
    )

    row = runner.sync_frontier_ready_queue_item(db, item, projection_now=projection_now)

    assert row.topic_score_bucket == 7
    assert row.branch_yield_score == 18

    evidence = (row.row_key_json or {}).get("claim_ordering_evidence") or {}
    assert evidence.get("profile") == "frontier-ready-queue-topic-aware-claim-ordering-v1"
    assert evidence.get("topic_score_bucket") == 7
    assert evidence.get("branch_yield_score") == 18
    limitations = evidence.get("limitations") or []
    assert "bucketed_topic_score_only" in limitations
    assert "not_runtime_recompute_at_claim" in limitations
    assert "not_replacement_for_priority_score" in limitations


def test_sync_frontier_ready_queue_item_clamps_invalid_topic_and_branch_yield_inputs() -> None:
    runner = FrontierRunner()
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = None
    projection_now = datetime(2026, 5, 22, 12, 0, tzinfo=UTC)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=87, topic_score=0)
    item = RuntimeFrontierItem(
        frontier_id=9,
        url=_url(url_id=9, original_url="https://example.com/a", path="/a"),
        full_domain=full,
        apex_domain=apex,
        hints=_hints(priority=87, should_render=False),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
        frontier_state=state,
        topic_hit_score=None,  # type: ignore[arg-type]
        branch_yield_score=float("nan"),  # type: ignore[arg-type]
    )

    row = runner.sync_frontier_ready_queue_item(db, item, projection_now=projection_now)

    assert row.topic_score_bucket == 0
    assert row.branch_yield_score == 0


def test_sync_frontier_ready_queue_item_refreshes_existing_row_topic_columns() -> None:
    runner = FrontierRunner()
    existing_row = FrontierReadyQueue(
        url_id=9,
        topic_score_bucket=2,
        branch_yield_score=5,
    )
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = existing_row
    projection_now = datetime(2026, 5, 22, 12, 0, tzinfo=UTC)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=87, topic_score=95)
    item = RuntimeFrontierItem(
        frontier_id=9,
        url=_url(url_id=9, original_url="https://example.com/a", path="/a"),
        full_domain=full,
        apex_domain=apex,
        hints=_hints(priority=87, should_render=False),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
        frontier_state=state,
        topic_hit_score=95,
        branch_yield_score=30,
    )

    row = runner.sync_frontier_ready_queue_item(db, item, projection_now=projection_now)

    assert row is existing_row
    assert row.topic_score_bucket == 9
    assert row.branch_yield_score == 30


def test_sync_frontier_ready_queue_materializes_bounded_execution_projection() -> None:
    runner = FrontierRunner()
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = None
    projection_now = datetime(2026, 5, 20, 12, 10, tzinfo=UTC)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    first = RuntimeFrontierItem(
        frontier_id=9,
        url=_url(url_id=9, original_url="https://example.com/a", path="/a"),
        full_domain=full,
        apex_domain=apex,
        hints=_hints(priority=90, should_render=False, reason_tags=("content",)),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
        frontier_state=TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90),
    )
    second_ready = projection_now + timedelta(minutes=15)
    second = RuntimeFrontierItem(
        frontier_id=10,
        url=_url(url_id=10, original_url="https://example.com/b", path="/b"),
        full_domain=full,
        apex_domain=apex,
        hints=_hints(priority=70, should_render=True, reason_tags=("content",)),
        status="blocked",
        eligible_by_domain=True,
        next_eligible_at=second_ready,
        attempt_count=0,
        frontier_state=TopicFrontierState(id=13, url_id=10, crawl_status="queued", priority_score=70),
    )
    runner.project_frontier = Mock(return_value=[first, second])  # type: ignore[method-assign]

    result = runner.sync_frontier_ready_queue(
        db,
        limit=2,
        partition_count=128,
        ready_bucket_seconds=300,
        projection_now=projection_now,
    )

    assert result == {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-sync-v1",
        "source": "runtime_frontier_projection",
        "limit": 2,
        "partition_count": 128,
        "ready_bucket_seconds": 300,
        "projection_limit": 2,
        "projected_count": 2,
        "projection_truncated": False,
        "synced_count": 2,
        "status_counts": {"blocked": 1, "queued": 1},
        "ready_at_min": projection_now.isoformat(),
        "ready_at_max": second_ready.isoformat(),
        "limitations": [
            "bounded_projection_sync_only",
            "not_live_claim_source",
            "not_worker_lease",
            "not_queue_delete_reconciliation",
        ],
    }
    runner.project_frontier.assert_called_once_with(db, limit=3, include_suppressed=False)
    assert db.add.call_count == 2
    assert db.flush.call_count == 1


def test_sync_frontier_ready_queue_reports_truncated_projection_probe() -> None:
    runner = FrontierRunner()
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = None
    projection_now = datetime(2026, 5, 20, 12, 20, tzinfo=UTC)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    items = [
        RuntimeFrontierItem(
            frontier_id=url_id,
            url=_url(url_id=url_id, original_url=f"https://example.com/{url_id}", path=f"/{url_id}"),
            full_domain=full,
            apex_domain=apex,
            hints=_hints(priority=90 - url_id, should_render=False, reason_tags=("content",)),
            status="queued",
            eligible_by_domain=True,
            next_eligible_at=None,
            attempt_count=0,
            frontier_state=TopicFrontierState(
                id=100 + url_id,
                url_id=url_id,
                crawl_status="queued",
                priority_score=90 - url_id,
            ),
        )
        for url_id in (9, 10, 11)
    ]
    runner.project_frontier = Mock(return_value=items)  # type: ignore[method-assign]

    result = runner.sync_frontier_ready_queue(
        db,
        limit=2,
        partition_count=128,
        ready_bucket_seconds=300,
        projection_now=projection_now,
    )

    assert result["projected_count"] == 2
    assert result["synced_count"] == 2
    assert result["projection_limit"] == 2
    assert result["projection_truncated"] is True
    assert db.add.call_count == 2
    runner.project_frontier.assert_called_once_with(db, limit=3, include_suppressed=False)


def test_reconcile_frontier_ready_queue_marks_stale_rows_without_raw_urls() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 12, 30, tzinfo=UTC)
    future_ready_at = now + timedelta(minutes=30)
    stale_missing = FrontierReadyQueue(
        id=1,
        url_id=101,
        topic_frontier_state_id=201,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(minutes=5),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="aaaabbbbccccdddd",
        host_hash_prefix="1111222233334444",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    future_blocked = FrontierReadyQueue(
        id=2,
        url_id=102,
        topic_frontier_state_id=202,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(minutes=4),
        priority_desc=-80,
        priority_score=80,
        crawl_status="retry",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="bbbbccccddddeeee",
        host_hash_prefix="1111222233334444",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    fresh = FrontierReadyQueue(
        id=3,
        url_id=103,
        topic_frontier_state_id=203,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(minutes=3),
        priority_desc=-70,
        priority_score=70,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="ccccddddeeeeffff",
        host_hash_prefix="1111222233334444",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    extra = FrontierReadyQueue(
        id=4,
        url_id=104,
        topic_frontier_state_id=204,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=8,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(minutes=2),
        priority_desc=-60,
        priority_score=60,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="ddddeeeeffff0000",
        host_hash_prefix="5555666677778888",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    ready_query = _query_with_rows([stale_missing, future_blocked, fresh, extra])
    url = _url(url_id=102, original_url="https://example.com/future", path="/future")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    future_state = TopicFrontierState(
        id=202,
        url_id=102,
        crawl_status="retry",
        priority_score=80,
        next_eligible_at=future_ready_at,
    )
    fresh_url = _url(url_id=103, original_url="https://example.com/fresh", path="/fresh")
    fresh_state = TopicFrontierState(id=203, url_id=103, crawl_status="queued", priority_score=70)

    def one(value):
        query_mock = _query_with_rows([value] if value is not None else [])
        query_mock.one_or_none.return_value = value
        return query_mock

    def query(model, *extra_models):
        if model is FrontierReadyQueue:
            return ready_query
        if model is Url and extra_models:
            def filter_for_url(*criteria):
                url_id = None
                for criterion in criteria:
                    left = str(getattr(criterion, "left", ""))
                    right = getattr(criterion, "right", None)
                    value = getattr(right, "value", None)
                    if "urls.id" in left and isinstance(value, int):
                        url_id = value
                if url_id == 101:
                    return one(None)
                if url_id == 102:
                    return one((url, full, apex, future_state))
                if url_id == 103:
                    return one((fresh_url, full, apex, fresh_state))
                raise AssertionError(f"unexpected URL id filter: {url_id!r}")

            query_mock = _query_with_rows([])
            query_mock.filter.side_effect = filter_for_url
            return query_mock
        raise AssertionError(f"unexpected query model {model!r} {extra_models!r}")

    db.query.side_effect = query

    result = runner.reconcile_frontier_ready_queue(db, limit=3, shard_id=7, now=now)

    assert result == {
        "profile": "kafka-inspired-frontier-ready-queue-reconciliation-v1",
        "source": "frontier_ready_queue",
        "limit": 3,
        "shard_id": 7,
        "ready_at_lte": now.isoformat(),
        "scanned_count": 3,
        "scan_truncated": True,
        "stale_row_count": 2,
        "fresh_row_count": 1,
        "mutated_row_count": 2,
        "stale_reason_counts": {
            "frontier-next-eligible-at": 1,
            "url-missing-or-deleted": 1,
        },
        "mutated_status_counts": {"blocked": 1, "stale_projection": 1},
        "limitations": [
            "bounded_ready_rows_only",
            "claimable_rows_only",
            "not_full_queue_reconciliation",
            "not_queue_delete",
            "not_worker_lease",
            "raw_urls_not_returned",
        ],
    }
    assert stale_missing.crawl_status == "stale_projection"
    assert stale_missing.eligible_by_domain is False
    assert stale_missing.row_key_json["reconciliation"] == {
        "profile": "kafka-inspired-frontier-ready-queue-reconciliation-v1",
        "status": "stale",
        "reason": "url-missing-or-deleted",
        "reconciled_at": now.isoformat(),
    }
    assert future_blocked.crawl_status == "blocked"
    assert future_blocked.ready_at == future_ready_at
    assert future_blocked.ready_bucket == int(future_ready_at.timestamp()) // 300 * 300
    assert future_blocked.row_key_json["reconciliation"]["reason"] == "frontier-next-eligible-at"
    assert "reconciliation" not in fresh.row_key_json
    assert db.commit.call_count == 1
    assert "https://" not in json.dumps(result)
    assert "example.com" not in json.dumps(result)
    ready_query.with_for_update.assert_called_once_with(skip_locked=True)
    ready_query.limit.assert_called_once_with(4)


def test_frontier_ready_queue_claim_preview_reads_ready_rows_without_raw_urls() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 0, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    db.query.return_value = _query_with_rows([ready])

    result = runner.frontier_ready_queue_claim_preview(db, limit=10, shard_id=7, now=now)

    assert result == {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-preview-v1",
        "source": "frontier_ready_queue",
        "limit": 10,
        "shard_id": 7,
        "ready_at_lte": now.isoformat(),
        "ready_row_count": 1,
        "preview_limit": 10,
        "preview_count": 1,
        "preview_truncated": False,
        "claim_order_policy": {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1",
            "scope": "single_shard_hot_key_order",
            "ordering_fields": [
                "shard_id",
                "ready_bucket",
                "topic_score_bucket_desc",
                "branch_yield_score_desc",
                "ready_at",
                "priority_desc",
                "url_id",
            ],
            "fairness_policy": "caller_or_worker_owned_shard_scope",
        },
        "items": [
            {
                "ready_queue_id": 5,
                "url_id": 9,
                "topic_frontier_state_id": 12,
                "apex_domain_id": 3,
                "full_domain_id": 4,
                "shard_id": 7,
                "ready_bucket": 1_779_282_000,
                "ready_at": (now - timedelta(seconds=30)).isoformat(),
                "priority_score": 90,
                "priority_desc": -90,
                "crawl_status": "queued",
                "eligible_by_domain": True,
                "suppression_hint": None,
                "should_render": False,
                "canonical_hash_prefix": "abc123abc123abcd",
                "host_hash_prefix": "def456def456def0",
            }
        ],
            "limitations": [
                "preview_only",
                "bounded_preview",
                "not_live_claim",
                "not_worker_lease",
                "raw_urls_not_returned",
            ],
        }
    query = db.query.return_value
    query.order_by.assert_called_once()
    query.limit.assert_called_once_with(11)
    assert "https://" not in json.dumps(result)


def test_frontier_ready_queue_claim_preview_marks_truncated_without_returning_extra_row() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 0, tzinfo=UTC)
    rows = [
        FrontierReadyQueue(
            id=index + 1,
            url_id=100 + index,
            topic_frontier_state_id=200 + index,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=7,
            ready_bucket=1_779_282_000,
            ready_at=now - timedelta(seconds=index + 1),
            priority_desc=-(90 - index),
            priority_score=90 - index,
            crawl_status="queued",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=False,
            canonical_hash_prefix=f"abc123abc123abc{index}",
            host_hash_prefix="def456def456def0",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
        )
        for index in range(3)
    ]
    db.query.return_value = _query_with_rows(rows)

    result = runner.frontier_ready_queue_claim_preview(db, limit=2, shard_id=7, now=now)

    assert result["preview_limit"] == 2
    assert result["preview_count"] == 2
    assert result["ready_row_count"] == 2
    assert result["preview_truncated"] is True
    assert [item["ready_queue_id"] for item in result["items"]] == [1, 2]
    db.query.return_value.limit.assert_called_once_with(3)


def test_frontier_ready_queue_claim_preview_uses_shard_hot_key_order_when_shard_scoped() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 0, tzinfo=UTC)
    db.query.return_value = _query_with_rows([])

    runner.frontier_ready_queue_claim_preview(db, limit=10, shard_id=7, now=now)

    order_fragments = _compiled_order_by_fragments(db.query.return_value)
    assert order_fragments == [
        "frontier_ready_queue.shard_id asc",
        "frontier_ready_queue.ready_bucket asc",
        "frontier_ready_queue.topic_score_bucket desc",
        "frontier_ready_queue.branch_yield_score desc",
        "frontier_ready_queue.ready_at asc",
        "frontier_ready_queue.priority_desc asc",
        "frontier_ready_queue.url_id asc",
    ]
    assert db.query.return_value.order_by.call_count == 1


def test_frontier_ready_queue_claim_preview_uses_global_topic_order_without_shard_bias() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 0, tzinfo=UTC)
    db.query.return_value = _query_with_rows([])

    result = runner.frontier_ready_queue_claim_preview(db, limit=10, now=now)

    order_fragments = _compiled_order_by_fragments(db.query.return_value)
    assert order_fragments == [
        "frontier_ready_queue.ready_bucket asc",
        "frontier_ready_queue.topic_score_bucket desc",
        "frontier_ready_queue.branch_yield_score desc",
        "frontier_ready_queue.ready_at asc",
        "frontier_ready_queue.priority_desc asc",
        "frontier_ready_queue.shard_id asc",
        "frontier_ready_queue.url_id asc",
    ]
    assert result["claim_order_policy"] == {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1",
        "scope": "global_ready_bucket_topic_order",
        "ordering_fields": [
            "ready_bucket",
            "topic_score_bucket_desc",
            "branch_yield_score_desc",
            "ready_at",
            "priority_desc",
            "shard_id",
            "url_id",
        ],
        "fairness_policy": "shard_id_tie_breaker_only_to_avoid_low_shard_bias",
    }


def test_frontier_ready_queue_claim_preview_orders_by_topic_score_bucket_within_ready_bucket() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 22, 13, 0, tzinfo=UTC)
    ready_bucket = int(now.timestamp()) // 300 * 300
    # Pre-sort by production ordering (ready_bucket ASC,
    # topic_score_bucket DESC, branch_yield_score DESC, ready_at ASC, ...);
    # the mock returns rows verbatim so the assertion matches the SUT's
    # claim-preview ordering only when this order is the production order.
    rows = []
    for entry in [
        {
            "url_id": 402,
            "shard_id": 0,
            "topic_score_bucket": 9,
            "branch_yield_score": 0,
            "ready_at_seconds_ago": 90,
        },
        {
            "url_id": 403,
            "shard_id": 0,
            "topic_score_bucket": 6,
            "branch_yield_score": 0,
            "ready_at_seconds_ago": 30,
        },
        {
            "url_id": 401,
            "shard_id": 0,
            "topic_score_bucket": 3,
            "branch_yield_score": 0,
            "ready_at_seconds_ago": 5,
        },
    ]:
        rows.append(
            FrontierReadyQueue(
                id=entry["url_id"] + 1000,
                url_id=entry["url_id"],
                topic_frontier_state_id=entry["url_id"] + 2000,
                apex_domain_id=3,
                full_domain_id=4,
                shard_id=entry["shard_id"],
                ready_bucket=ready_bucket,
                ready_at=now - timedelta(seconds=entry["ready_at_seconds_ago"]),
                priority_desc=0,
                priority_score=0,
                topic_score_bucket=entry["topic_score_bucket"],
                branch_yield_score=entry["branch_yield_score"],
                crawl_status="queued",
                eligible_by_domain=True,
                suppression_hint=None,
                should_render=False,
                canonical_hash_prefix=f"{entry['url_id']:016d}",
                host_hash_prefix="example_com_____",
                row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
            )
        )
    db.query.return_value = _query_with_rows(rows)

    result = runner.frontier_ready_queue_claim_preview(db, limit=10, now=now)

    items = result.get("items") or []
    url_ids = [item.get("url_id") for item in items]
    assert url_ids[:3] == [402, 403, 401]


def test_frontier_ready_queue_claim_pressure_profile_classifies_candidate_scan_pressure_without_mutation() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 5, tzinfo=UTC)
    future_ready_at = now + timedelta(minutes=5)
    stale_missing = FrontierReadyQueue(
        id=1,
        url_id=101,
        topic_frontier_state_id=201,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(minutes=3),
        priority_desc=-95,
        priority_score=95,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="aaaabbbbccccdddd",
        host_hash_prefix="hosthash00000001",
    )
    future_blocked = FrontierReadyQueue(
        id=2,
        url_id=102,
        topic_frontier_state_id=202,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(minutes=2),
        priority_desc=-90,
        priority_score=90,
        crawl_status="retry",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="bbbbccccddddeeee",
        host_hash_prefix="hosthash00000001",
    )
    fresh = FrontierReadyQueue(
        id=3,
        url_id=103,
        topic_frontier_state_id=203,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_300,
        ready_at=now - timedelta(minutes=1),
        priority_desc=-80,
        priority_score=80,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=True,
        canonical_hash_prefix="ccccddddeeeeffff",
        host_hash_prefix="hosthash00000001",
    )
    ready_query = _query_with_rows([stale_missing, future_blocked, fresh])
    url = _url(url_id=102, original_url="https://example.com/future", path="/future")
    fresh_url = _url(url_id=103, original_url="https://example.com/fresh", path="/fresh")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", status="active", success_count=0, failure_count=0, crawl_count=0)
    future_state = TopicFrontierState(
        id=202,
        url_id=102,
        crawl_status="retry",
        priority_score=90,
        next_eligible_at=future_ready_at,
    )
    fresh_state = TopicFrontierState(id=203, url_id=103, crawl_status="queued", priority_score=80)
    host_budget = HostBudgetState(
        id=40,
        apex_domain_id=3,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=2,
    )

    def one(value):
        query_mock = _query_with_rows([value] if value is not None else [])
        query_mock.one_or_none.return_value = value
        return query_mock

    def query(model, *extra_models):
        if model is FrontierReadyQueue:
            return ready_query
        if model is HostBudgetState:
            return one(host_budget)
        if model is Url and extra_models:
            query_mock = _query_with_rows([])

            def filter_for_url(*criteria):
                url_id = None
                for criterion in criteria:
                    left = str(getattr(criterion, "left", ""))
                    right = getattr(criterion, "right", None)
                    value = getattr(right, "value", None)
                    if "urls.id" in left and isinstance(value, int):
                        url_id = value
                if url_id == 101:
                    return one(None)
                if url_id == 102:
                    return one((url, full, apex, future_state))
                if url_id == 103:
                    return one((fresh_url, full, apex, fresh_state))
                raise AssertionError(f"unexpected URL id filter: {url_id!r}")

            query_mock.filter.side_effect = filter_for_url
            return query_mock
        raise AssertionError(f"unexpected query model {model!r} {extra_models!r}")

    db.query.side_effect = query

    result = runner.frontier_ready_queue_claim_pressure_profile(db, limit=3, shard_id=7, now=now)

    assert result["profile"] == "solid-queue-pgmq-inspired-frontier-ready-queue-claim-pressure-profile-v1"
    assert result["source"] == "frontier_ready_queue"
    assert result["sampled_count"] == 3
    assert result["sample_truncated"] is False
    assert result["claimability_counts"] == {"blocked": 1, "claimable": 1, "stale": 1}
    assert result["reason_counts"] == {
        "frontier-next-eligible-at": 1,
        "url-missing-or-deleted": 1,
    }
    assert result["single_row_dequeue_readiness"] == {
        "profile": "solid-queue-pgmq-inspired-ready-queue-single-row-dequeue-readiness-v1",
        "top_candidate_claimable": False,
        "claimable_within_sample": True,
        "first_claimable_position": 3,
        "would_single_row_dequeue_stall_on_top_candidate": True,
        "bounded_scan_required_to_find_first_claimable": True,
    }
    assert [item["claimability"] for item in result["candidate_profiles"]] == ["stale", "blocked", "claimable"]
    assert result["candidate_profiles"][0]["reason"] == "url-missing-or-deleted"
    assert result["candidate_profiles"][1]["reason"] == "frontier-next-eligible-at"
    assert result["candidate_profiles"][2]["reason"] is None
    assert "read_only_pressure_profile" in result["limitations"]
    assert "not_live_claim" in result["limitations"]
    assert "https://" not in json.dumps(result)
    assert db.add.call_count == 0
    assert db.commit.call_count == 0
    ready_query.with_for_update.assert_not_called()
    ready_query.limit.assert_called_once_with(4)


def test_frontier_ready_queue_claim_pressure_profile_reports_host_budget_capacity_pressure() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 6, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=103,
        topic_frontier_state_id=203,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_300,
        ready_at=now - timedelta(minutes=1),
        priority_desc=-80,
        priority_score=80,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=True,
        canonical_hash_prefix="ccccddddeeeeffff",
        host_hash_prefix="hosthash00000001",
    )
    url = _url(url_id=103, original_url="https://example.com/fresh", path="/fresh")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", status="active", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(id=203, url_id=103, crawl_status="queued", priority_score=80)
    host_budget = HostBudgetState(
        id=40,
        apex_domain_id=3,
        host_key="example.com",
        status="active",
        in_flight_count=1,
        allowed_concurrency=1,
    )

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        return query_mock

    def query(model, *extra_models):
        if model is FrontierReadyQueue:
            return _query_with_rows([ready])
        if model is HostBudgetState:
            return one(host_budget)
        if model is Url and extra_models:
            return one((url, full, apex, state))
        raise AssertionError(f"unexpected query model {model!r} {extra_models!r}")

    db.query.side_effect = query

    result = runner.frontier_ready_queue_claim_pressure_profile(db, limit=10, shard_id=7, now=now)

    assert result["claimability_counts"] == {"blocked": 1}
    assert result["reason_counts"] == {"host-budget-capacity": 1}
    assert result["single_row_dequeue_readiness"]["top_candidate_claimable"] is False
    assert result["candidate_profiles"] == [
        {
            "ready_queue_id": 5,
            "url_id": 103,
            "shard_id": 7,
            "ready_bucket": 1_779_282_300,
            "ready_at": (now - timedelta(minutes=1)).isoformat(),
            "crawl_status": "queued",
            "priority_score": 80,
            "topic_score_bucket": 0,
            "branch_yield_score": 0,
            "claimability": "blocked",
            "reason": "host-budget-capacity",
        }
    ]
    assert db.add.call_count == 0
    assert db.commit.call_count == 0


def test_frontier_ready_queue_single_sql_claim_plan_sizes_pgmq_style_visibility_claim() -> None:
    runner = FrontierRunner()

    result = runner.frontier_ready_queue_single_sql_claim_plan(
        expected_ready_row_count=50_000_000,
        expected_claims_per_second=100_000,
        visibility_timeout_seconds=300,
        average_claim_row_bytes=256,
        shard_count=4096,
        worker_count=512,
    )

    assert result == {
        "profile": "pgmq-inspired-ready-queue-single-sql-claim-plan-v1",
        "source": "frontier_runner.frontier_ready_queue_single_sql_claim_plan",
        "claim_model": "select_for_update_skip_locked_plus_update_returning_visibility_timeout",
        "expected_ready_row_count": 50_000_000,
        "expected_claims_per_second": 100_000,
        "visibility_timeout_seconds": 300,
        "average_claim_row_bytes": 256,
        "estimated_ready_rows_per_shard": 12_208,
        "estimated_claims_per_second_per_shard": 24.414,
        "worker_count": 512,
        "estimated_claims_per_second_per_worker": 195.312,
        "estimated_in_flight_visibility_row_count": 30_000_000,
        "estimated_in_flight_visibility_rows_per_shard": 7_325,
        "estimated_claim_state_bytes": 7_680_000_000,
        "estimated_claim_state_gibibytes": 7.153,
        "single_sql_claim_contract": {
            "reference_model": "pgmq_read_select_for_update_skip_locked_update_vt_returning",
            "candidate_selection": "claim_order_policy_then_select_for_update_skip_locked_limit_1",
            "mutation": "update_ready_row_to_claimed_and_set_visibility_timeout_in_same_statement",
            "returning_shape": [
                "ready_queue_id",
                "url_id",
                "topic_frontier_state_id",
                "apex_domain_id",
                "shard_id",
                "claim_marker_id",
                "frontier_attempt_id",
                "claim_expires_at",
            ],
            "must_preserve_worker_claim_evidence": True,
            "must_preserve_host_budget_gate": True,
            "must_preserve_topic_claim_ordering": True,
        },
        "migration_requirements": [
            "add_or_reuse_claim_expires_at_visibility_column",
            "single_statement_candidate_lock_and_claim_update",
            "stale_projection_rejection_before_attempt_creation",
            "host_budget_capacity_check_before_returning_claim",
            "idempotent_result_commit_key_remains_claim_marker_attempt_url",
            "manual_rollout_after_claim_pressure_profile_is_healthy",
        ],
        "current_runtime_mapping": {
            "current_claim_next": "bounded_scan_plus_locked_candidate_helper",
            "current_locking": "for_update_skip_locked_candidate_rows",
            "current_visibility_reclaim": "manual_reclaim_expired_ready_queue_claims_endpoint",
            "current_commit_boundary": "ready_queue_claim_markers_attempts_and_result_commit_ledger",
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_pgmq_extension_install",
            "not_single_sql_claim_runtime",
            "not_ready_queue_migration",
            "not_visibility_timeout_column_migration",
            "not_background_reclaim_scheduler",
            "not_claim_order_change",
            "not_frontier_claim",
            "not_crawler_execution",
            "not_exactly_once_commit",
            "raw_urls_not_returned",
            "raw_worker_identity_not_returned",
        ],
    }


@pytest.mark.parametrize(
    "kwargs",
    [
        {"expected_ready_row_count": 0},
        {"expected_claims_per_second": 0},
        {"visibility_timeout_seconds": 0},
        {"average_claim_row_bytes": 0},
        {"shard_count": 0},
        {"worker_count": 0},
    ],
)
def test_frontier_ready_queue_single_sql_claim_plan_rejects_invalid_inputs(kwargs: dict[str, object]) -> None:
    runner = FrontierRunner()

    with pytest.raises(ValueError):
        runner.frontier_ready_queue_single_sql_claim_plan(**kwargs)


def test_frontier_ready_queue_worker_commit_profile_summarizes_worker_claim_and_commit_coverage() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 22, 12, 0, tzinfo=UTC)
    commit_key = "claim-marker:101:attempt:201:url:11"
    ready_rows = [
        FrontierReadyQueue(
            id=1,
            url_id=11,
            topic_frontier_state_id=111,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=7,
            ready_bucket=1_779_282_000,
            ready_at=now - timedelta(minutes=10),
            priority_desc=-90,
            priority_score=90,
            crawl_status="claimed",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=False,
            canonical_hash_prefix="aaaabbbbccccdddd",
            host_hash_prefix="hosthash00000001",
            row_key_json={
                "claim": {
                    "status": "claimed",
                    "claimed_at": (now - timedelta(minutes=5)).isoformat(),
                    "claim_marker_id": 101,
                    "frontier_attempt_id": 201,
                    "crawl_job_id": 301,
                    "worker_claim_evidence": {
                        "profile": "kubernetes-inspired-ready-queue-worker-claim-v1",
                        "worker_id": "worker-secret",
                    },
                }
            },
        ),
        FrontierReadyQueue(
            id=2,
            url_id=12,
            topic_frontier_state_id=112,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=7,
            ready_bucket=1_779_282_000,
            ready_at=now - timedelta(minutes=1),
            priority_desc=-80,
            priority_score=80,
            crawl_status="claimed",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=False,
            canonical_hash_prefix="bbbbccccddddeeee",
            host_hash_prefix="hosthash00000002",
            row_key_json={"claim": {"status": "missing"}},
        ),
    ]
    attempts = [
        FrontierAttempt(
            id=201,
            crawl_job_id=301,
            url_id=11,
            claim_marker_id=101,
            status="captured",
            result_json={
                "frontier_result_commit": {
                    "profile": "temporal-inspired-frontier-result-commit-v1",
                    "commit_key": commit_key,
                    "ledger_status": "inserted",
                    "frontier_result_commit_id": 501,
                }
            },
            finished_at=now - timedelta(seconds=30),
        ),
        FrontierAttempt(
            id=202,
            crawl_job_id=301,
            url_id=12,
            claim_marker_id=102,
            status="failed",
            result_json={},
            finished_at=now - timedelta(seconds=20),
        ),
    ]
    ledger_rows = [
        FrontierResultCommit(
            id=501,
            commit_key=commit_key,
            claim_marker_id=101,
            frontier_attempt_id=201,
            url_id=11,
            attempt_status="captured",
            commit_status="committed",
            committed_at=now,
            commit_json={"frontier_result_commit": {"ledger_status": "inserted"}},
        )
    ]
    ready_query = _query_with_rows(ready_rows)
    attempt_query = _query_with_rows(attempts)
    ledger_query = _query_with_rows(ledger_rows)

    def query(model):
        if model is FrontierReadyQueue:
            return ready_query
        if model is FrontierAttempt:
            return attempt_query
        if model is FrontierResultCommit:
            return ledger_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query

    result = runner.frontier_ready_queue_worker_commit_profile(
        db,
        limit=2,
        attempt_limit=2,
        shard_id=7,
        now=now,
    )

    assert result["profile"] == "sidekiq-temporal-inspired-frontier-worker-commit-profile-v1"
    assert result["source"] == "frontier_ready_queue_and_frontier_attempts"
    assert result["claimed_ready_row_sample_count"] == 2
    assert result["claimed_ready_row_sample_truncated"] is False
    assert result["terminal_attempt_sample_count"] == 2
    assert result["terminal_attempt_sample_truncated"] is False
    assert result["worker_claim_coverage"] == {
        "claim_frontier_attempt_id_rows": 1,
        "claim_marker_id_rows": 1,
        "claimed_ready_rows": 2,
        "missing_worker_claim_evidence_rows": 1,
        "non_claimed_claim_status_rows": 1,
        "worker_claim_evidence_rows": 1,
        "worker_claim_evidence_rate": 0.5,
        "claim_marker_id_rate": 0.5,
        "claim_frontier_attempt_id_rate": 0.5,
        "worker_lease_policy_required": False,
    }
    assert result["result_commit_coverage"] == {
        "commit_key_attempts": 1,
        "frontier_result_commit_ledger_rows": 1,
        "ledger_status_attempts": 1,
        "missing_ledger_status_attempts": 1,
        "missing_result_commit_evidence_attempts": 1,
        "result_commit_evidence_attempts": 1,
        "terminal_attempts": 2,
        "attempt_status_counts": {"captured": 1, "failed": 1},
        "ledger_status_counts": {"inserted": 1},
        "result_commit_evidence_rate": 0.5,
        "ledger_status_rate": 0.5,
        "frontier_result_commit_ledger_row_rate": 0.5,
    }
    assert result["idempotency_contract"] == {
        "reference_model": "sidekiq_at_least_once_idempotent_jobs",
        "current_commit_evidence": "frontier_result_commit",
        "ledger_table": "frontier_result_commits",
        "unique_constraint": "uq_frontier_result_commits_commit_key",
        "commit_key_scope": "claim_marker_attempt_url",
        "worker_claim_source": "frontier_worker_leases",
        "retry_policy": "late_or_duplicate_worker_results_must_reuse_commit_key",
        "raw_worker_identity_returned": False,
        "raw_urls_returned": False,
    }
    assert result["ready_queue_claim_profiles"][0]["claim_age_seconds"] == 300
    assert result["ready_queue_claim_profiles"][0]["has_worker_claim_evidence"] is True
    assert result["ready_queue_claim_profiles"][1]["claim_status"] == "missing"
    assert result["terminal_attempt_profiles"][0]["commit_key_digest_prefix"] == hashlib.sha256(
        commit_key.encode("utf-8")
    ).hexdigest()[:16]
    assert result["terminal_attempt_profiles"][0]["has_frontier_result_commit_ledger_row"] is True
    assert "commit_key" not in result["terminal_attempt_profiles"][0]
    assert '"worker_id"' not in json.dumps(result)
    assert "worker-secret" not in json.dumps(result)
    assert commit_key not in json.dumps(result)
    assert "raw_urls_not_returned" in result["limitations"]
    assert "raw_worker_identity_not_returned" in result["limitations"]
    ready_query.limit.assert_called_once_with(3)
    attempt_query.limit.assert_called_once_with(3)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0},
        {"limit": 1001},
        {"limit": True},
        {"attempt_limit": 0},
        {"attempt_limit": 1001},
        {"attempt_limit": True},
        {"shard_id": -1},
        {"shard_id": True},
    ],
)
def test_frontier_ready_queue_worker_commit_profile_rejects_invalid_inputs(kwargs: dict[str, object]) -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(ValueError):
        runner.frontier_ready_queue_worker_commit_profile(db, **kwargs)

    db.query.assert_not_called()


def test_record_frontier_attempt_cold_export_manifest_returns_removed_ledger_evidence_without_raw_urls() -> None:
    runner = FrontierRunner()
    db = Mock()
    cutoff = datetime(2026, 5, 24, 0, 0, tzinfo=UTC)
    now = datetime(2026, 5, 24, 1, 0, tzinfo=UTC)
    attempts = [
        FrontierAttempt(
            id=101,
            crawl_job_id=30,
            url_id=9001,
            claim_marker_id=501,
            status="captured",
            result_json={"frontier_result_commit": {"ledger_status": "inserted"}},
            finished_at=datetime(2026, 5, 20, 12, 0, tzinfo=UTC),
        ),
        FrontierAttempt(
            id=102,
            crawl_job_id=30,
            url_id=9002,
            claim_marker_id=None,
            status="failed",
            result_json={},
            finished_at=datetime(2026, 5, 20, 12, 5, tzinfo=UTC),
        ),
        FrontierAttempt(
            id=103,
            crawl_job_id=31,
            url_id=9003,
            claim_marker_id=503,
            status="expired",
            result_json={"frontier_result_commit": {"ledger_status": "inserted"}},
            finished_at=datetime(2026, 5, 20, 12, 10, tzinfo=UTC),
        ),
    ]
    db.query.return_value = _query_with_rows(attempts)

    result = runner.record_frontier_attempt_cold_export_manifest(
        db,
        cutoff_before=cutoff,
        limit=2,
        now=now,
    )

    assert result["profile"] == "frontier-attempt-cold-export-manifest-record-v1"
    assert result["ledger_table"] is None
    assert result["removed_table"] == "frontier_attempt_cold_export_manifests"
    assert result["ledger_status"] == "not_persisted_removed_ledger"
    assert result["removed_ledger_table_query"] is False
    assert result["frontier_attempt_cold_export_manifest_id"] is None
    assert result["attempt_count"] == 2
    assert result["attempt_sample_truncated"] is True
    assert result["partition_key"] == "finished_day=2026-05-20"
    assert result["manifest"]["status_counts"] == {"captured": 1, "failed": 1}
    assert result["manifest"]["entries"][0]["url_id_hash_prefix"] != "9001"
    assert result["execution_policy"]["removed_ledger_table_query"] is False
    assert result["execution_policy"]["hot_row_delete"] is False
    assert "frontier_attempt_cold_export_manifest_ledger_removed" in result["limitations"]
    assert "not_persisted_manifest_ledger" in result["limitations"]
    assert "raw_urls_not_returned" in result["limitations"]
    db.add.assert_not_called()
    db.commit.assert_not_called()
    db.query.assert_called_once_with(FrontierAttempt)


def test_record_frontier_attempt_cold_export_manifest_rejects_invalid_limit() -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(ValueError, match="limit must be >= 1"):
        runner.record_frontier_attempt_cold_export_manifest(
            db,
            cutoff_before=datetime(2026, 5, 24, tzinfo=UTC),
            limit=0,
        )

    db.query.assert_not_called()


@pytest.mark.parametrize(
    ("method_name", "kwargs"),
    [
        ("export_frontier_attempt_cold_export_artifact", {"manifest_id": 7}),
        ("export_frontier_attempt_cold_export_artifact", {"export_key": "frontier-attempts-cold-export/key"}),
        ("export_frontier_attempt_full_fidelity_cold_export_artifact", {"manifest_id": 7}),
        (
            "export_frontier_attempt_full_fidelity_cold_export_artifact",
            {"export_key": "frontier-attempts-cold-export/key"},
        ),
    ],
)
def test_frontier_attempt_cold_export_direct_artifact_writers_reject_removed_manifest_ledger(
    method_name: str,
    kwargs: dict[str, object],
) -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(ValueError, match="frontier attempt cold export manifest ledger table has been removed"):
        getattr(runner, method_name)(db, **kwargs)

    db.query.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize(
    "method_name",
    [
        "export_pending_frontier_attempt_cold_export_artifacts",
        "record_frontier_attempt_cold_export_artifact_fixity",
        "record_frontier_attempt_hot_row_delete_candidates",
        "execute_frontier_attempt_hot_row_deletes",
        "restore_frontier_attempts_from_full_fidelity_cold_export",
    ],
)
def test_frontier_attempt_cold_export_mutating_batch_helpers_skip_removed_manifest_ledger(
    method_name: str,
) -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 24, 3, 0, tzinfo=UTC)

    result = getattr(runner, method_name)(db, limit=10, now=now)

    assert result["removed_table"] == "frontier_attempt_cold_export_manifests"
    assert result["ledger_status"] == "skipped_removed_ledger"
    assert result["removed_ledger_table_query"] is False
    assert result["selected_manifest_count"] == 0
    assert result["manifest_profiles"] == []
    assert result["recorded_at"] == now.isoformat()
    assert "frontier_attempt_cold_export_manifest_ledger_removed" in result["limitations"]
    assert result["execution_policy"]["removed_ledger_table_query"] is False
    db.query.assert_not_called()
    db.add.assert_not_called()
    db.delete.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize(
    ("method_name", "count_key", "profiles_key"),
    [
        ("frontier_attempt_cold_export_artifact_fixity_profile", "sampled_artifact_count", "artifact_profiles"),
        ("frontier_attempt_hot_row_delete_candidate_profile", "sampled_manifest_count", "manifest_profiles"),
        ("frontier_attempt_cold_restore_verification_profile", "sampled_manifest_count", "restore_profiles"),
        (
            "frontier_attempt_full_fidelity_cold_restore_verification_profile",
            "sampled_manifest_count",
            "verification_profiles",
        ),
        ("frontier_attempt_cold_restore_plan", "sampled_manifest_count", "manifest_profiles"),
    ],
)
def test_frontier_attempt_cold_export_read_profiles_skip_removed_manifest_ledger(
    method_name: str,
    count_key: str,
    profiles_key: str,
) -> None:
    runner = FrontierRunner()
    db = Mock()

    result = getattr(runner, method_name)(db, limit=10)

    assert result["removed_table"] == "frontier_attempt_cold_export_manifests"
    assert result["ledger_status"] == "skipped_removed_ledger"
    assert result["removed_ledger_table_query"] is False
    assert result[count_key] == 0
    assert result[profiles_key] == []
    assert "frontier_attempt_cold_export_manifest_ledger_removed" in result["limitations"]
    assert result["execution_policy"]["removed_ledger_table_query"] is False
    db.query.assert_not_called()
    db.commit.assert_not_called()


def test_frontier_attempt_cold_restore_plan_removed_ledger_keeps_restore_contract_shape() -> None:
    runner = FrontierRunner()
    db = Mock()

    result = runner.frontier_attempt_cold_restore_plan(db, limit=10)

    assert result["profile"] == "frontier-attempt-cold-restore-plan-v1"
    assert result["restore_readiness_counts"] == {"skipped_removed_ledger": 1}
    assert result["attempt_entry_count"] == 0
    assert result["full_restore_ready"] is False
    assert result["restore_model"]["current_artifact_format"] is None
    assert result["restore_model"]["restore_mode"] == "skipped_removed_manifest_ledger"
    assert "id_from_attempt_id" in result["restore_model"]["restorable_columns"]
    assert "url_id_raw" in result["restore_model"]["non_restorable_columns"]


@pytest.mark.parametrize(
    "method_name",
    [
        "export_pending_frontier_attempt_cold_export_artifacts",
        "frontier_attempt_cold_export_artifact_fixity_profile",
        "record_frontier_attempt_cold_export_artifact_fixity",
        "frontier_attempt_hot_row_delete_candidate_profile",
        "record_frontier_attempt_hot_row_delete_candidates",
        "execute_frontier_attempt_hot_row_deletes",
        "frontier_attempt_cold_restore_verification_profile",
        "frontier_attempt_full_fidelity_cold_restore_verification_profile",
        "restore_frontier_attempts_from_full_fidelity_cold_export",
        "frontier_attempt_cold_restore_plan",
    ],
)
def test_frontier_attempt_cold_export_removed_ledger_helpers_reject_invalid_limit(method_name: str) -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(ValueError, match="limit must be >= 1"):
        getattr(runner, method_name)(db, limit=0)

    db.query.assert_not_called()


def test_frontier_checkpoint_recovery_readiness_profile_summarizes_hot_state_and_replay_tail() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 23, 12, 0, tzinfo=UTC)
    ready_rows = [
        FrontierReadyQueue(
            id=1,
            url_id=11,
            topic_frontier_state_id=111,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=7,
            ready_bucket=1_779_282_000,
            ready_at=now - timedelta(minutes=10),
            priority_desc=-90,
            priority_score=90,
            topic_score_bucket=75,
            branch_yield_score=8,
            crawl_status="claimed",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=False,
            canonical_hash_prefix="aaaabbbbccccdddd",
            host_hash_prefix="hosthash00000001",
            row_key_json={
                "profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1",
                "claim": {"status": "claimed", "claim_marker_id": 101, "frontier_attempt_id": 201},
            },
            updated_at=now - timedelta(minutes=2),
        ),
        FrontierReadyQueue(
            id=2,
            url_id=12,
            topic_frontier_state_id=112,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=7,
            ready_bucket=1_779_282_300,
            ready_at=now - timedelta(minutes=5),
            priority_desc=-80,
            priority_score=80,
            topic_score_bucket=50,
            branch_yield_score=4,
            crawl_status="queued",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=False,
            canonical_hash_prefix="bbbbccccddddeeee",
            host_hash_prefix="hosthash00000002",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
            updated_at=now - timedelta(minutes=1),
        ),
    ]
    attempts = [
        FrontierAttempt(
            id=201,
            crawl_job_id=301,
            url_id=11,
            topic_frontier_state_id=111,
            claim_marker_id=101,
            status="captured",
            selected_frontier_status="queued",
            selected_priority=90,
            selected_topic_score=87,
            result_json={"frontier_result_commit": {"ledger_status": "inserted"}},
            started_at=now - timedelta(minutes=8),
            finished_at=now - timedelta(minutes=7),
            updated_at=now - timedelta(minutes=6),
        ),
        FrontierAttempt(
            id=202,
            crawl_job_id=301,
            url_id=12,
            topic_frontier_state_id=112,
            claim_marker_id=102,
            status="failed",
            selected_frontier_status="retry",
            selected_priority=80,
            selected_topic_score=42,
            error_kind="TimeoutError https://private.example token=abc",
            result_json={"frontier_result_commit": {"ledger_status": "duplicate"}},
            started_at=now - timedelta(minutes=4),
            finished_at=now - timedelta(minutes=3),
            updated_at=now - timedelta(minutes=2),
        ),
    ]
    ready_query = _query_with_rows(ready_rows)
    attempt_query = _query_with_rows(attempts)

    def query(model):
        if model is FrontierReadyQueue:
            return ready_query
        if model is FrontierAttempt:
            return attempt_query
        raise AssertionError(f"unexpected query model {model!r}")

    db.query.side_effect = query

    result = runner.frontier_checkpoint_recovery_readiness_profile(
        db,
        limit=2,
        attempt_limit=2,
        shard_id=7,
        now=now,
    )

    assert result["profile"] == "flink-delta-inspired-frontier-checkpoint-recovery-readiness-profile-v1"
    assert result["source"] == "frontier_ready_queue_and_frontier_attempts"
    assert result["checkpoint_state_sample_count"] == 2
    assert result["checkpoint_state_sample_truncated"] is False
    assert result["replay_tail_sample_count"] == 2
    assert result["replay_tail_sample_truncated"] is False
    assert result["recovery_readiness"] == {
        "status": "checkpoint_recovery_profile_ready",
        "blockers": [],
        "checkpoint_row_key_evidence_rate": 1.0,
        "checkpoint_claim_payload_rate": 0.5,
        "replay_tail_event_time_rate": 1.0,
        "replay_tail_result_commit_evidence_rate": 1.0,
        "replay_tail_frontier_state_link_rate": 1.0,
        "replay_tail_claim_marker_link_rate": 1.0,
    }
    assert result["checkpoint_state_status_counts"] == {"claimed": 1, "queued": 1}
    assert result["replay_tail_status_counts"] == {"captured": 1, "failed": 1}
    assert result["checkpoint_state_profiles"][0] == {
        "ready_queue_id": 1,
        "url_id": 11,
        "topic_frontier_state_id": 111,
        "shard_id": 7,
        "ready_bucket": 1_779_282_000,
        "crawl_status": "claimed",
        "priority_score": 90,
        "topic_score_bucket": 75,
        "branch_yield_score": 8,
        "has_row_key_evidence": True,
        "has_claim_payload": True,
        "has_canonical_hash_prefix": True,
        "has_host_hash_prefix": True,
        "updated_at": (now - timedelta(minutes=2)).isoformat(),
    }
    assert result["replay_tail_profiles"][0]["frontier_attempt_id"] == 201
    assert result["replay_tail_profiles"][0]["event_lag_seconds"] == 420
    assert result["replay_tail_profiles"][0]["selected_topic_score_bucket"] == "75-100"
    assert result["replay_tail_profiles"][1]["selected_topic_score_bucket"] == "25-49"
    assert result["checkpoint_recovery_contract"] == {
        "reference_model": "flink_checkpoint_plus_delta_change_feed_replay_tail",
        "checkpoint_state_source": "frontier_ready_queue_latest_hot_state_sample",
        "replay_tail_source": "frontier_attempts_ordered_by_updated_at_desc",
        "event_time_field": "finished_at_or_started_at_or_created_at",
        "restore_path": ["load_latest_completed_checkpoint", "replay_attempt_tail_after_checkpoint"],
        "state_key": ["url_id"],
        "partition_key": "shard_id_plus_url_id_hash",
        "raw_urls_returned": False,
        "raw_error_text_returned": False,
        "raw_worker_identity_returned": False,
    }
    assert "not_runtime_checkpoint" in result["limitations"]
    assert "not_recovery_executor" in result["limitations"]
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "token=abc" not in dumped
    assert db.add.call_count == 0
    assert db.commit.call_count == 0
    ready_query.limit.assert_called_once_with(3)
    attempt_query.limit.assert_called_once_with(3)


def test_frontier_checkpoint_recovery_readiness_profile_reports_evidence_gaps() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 23, 12, 0, tzinfo=UTC)
    ready_row = FrontierReadyQueue(
        id=1,
        url_id=11,
        topic_frontier_state_id=111,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(minutes=10),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="aaaabbbbccccdddd",
        host_hash_prefix="hosthash00000001",
        row_key_json={},
        updated_at=now - timedelta(minutes=2),
    )
    attempt = FrontierAttempt(
        id=201,
        crawl_job_id=301,
        url_id=11,
        status="selected",
        result_json={},
        updated_at=now - timedelta(minutes=1),
    )
    db.query.side_effect = lambda model: _query_with_rows([ready_row] if model is FrontierReadyQueue else [attempt])

    result = runner.frontier_checkpoint_recovery_readiness_profile(db, limit=5, attempt_limit=5, now=now)

    assert result["recovery_readiness"]["status"] == "needs_checkpoint_recovery_evidence"
    assert result["recovery_readiness"]["blockers"] == [
        "replay_tail_event_time_gap",
        "checkpoint_row_key_evidence_gap",
        "result_commit_evidence_gap",
    ]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0},
        {"limit": 1001},
        {"limit": True},
        {"attempt_limit": 0},
        {"attempt_limit": 1001},
        {"attempt_limit": True},
        {"shard_id": -1},
        {"shard_id": True},
    ],
)
def test_frontier_checkpoint_recovery_readiness_profile_rejects_invalid_inputs(kwargs: dict[str, object]) -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(ValueError):
        runner.frontier_checkpoint_recovery_readiness_profile(db, **kwargs)

    db.query.assert_not_called()


def test_frontier_ready_queue_lag_profile_summarizes_bounded_ready_rows_without_raw_urls() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 0, tzinfo=UTC)
    rows = [
        FrontierReadyQueue(
            id=1,
            url_id=101,
            topic_frontier_state_id=201,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=8,
            ready_bucket=1_779_281_700,
            ready_at=now - timedelta(seconds=300),
            priority_desc=-70,
            priority_score=70,
            crawl_status="revisit",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=False,
            canonical_hash_prefix="aaaabbbbccccdddd",
            host_hash_prefix="hosthash00000001",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
        ),
        FrontierReadyQueue(
            id=2,
            url_id=102,
            topic_frontier_state_id=202,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=7,
            ready_bucket=1_779_282_000,
            ready_at=now - timedelta(seconds=120),
            priority_desc=-90,
            priority_score=90,
            crawl_status="queued",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=True,
            canonical_hash_prefix="bbbbccccddddeeee",
            host_hash_prefix="hosthash00000002",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
        ),
        FrontierReadyQueue(
            id=3,
            url_id=103,
            topic_frontier_state_id=203,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=7,
            ready_bucket=1_779_282_000,
            ready_at=now - timedelta(seconds=30),
            priority_desc=-80,
            priority_score=80,
            crawl_status="retry",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=False,
            canonical_hash_prefix="ccccddddeeeeffff",
            host_hash_prefix="hosthash00000002",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
        ),
    ]
    db.query.return_value = _query_with_rows(rows)

    result = runner.frontier_ready_queue_lag_profile(db, limit=10, now=now)

    assert result == {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-profile-v1",
        "source": "frontier_ready_queue",
        "limit": 10,
        "shard_id": None,
        "ready_at_lte": now.isoformat(),
        "ready_row_sample_limit": 10,
        "ready_row_sample_count": 3,
        "ready_row_sample_truncated": False,
        "oldest_ready_at": (now - timedelta(seconds=300)).isoformat(),
        "newest_ready_at": (now - timedelta(seconds=30)).isoformat(),
        "oldest_ready_lag_seconds": 300,
        "newest_ready_lag_seconds": 30,
        "status_counts": {"queued": 1, "retry": 1, "revisit": 1},
        "shard_profile_limit": 10,
        "shard_profile_count": 2,
        "shard_profiles_truncated": False,
        "shard_profiles": [
            {
                "shard_id": 8,
                "ready_row_count": 1,
                "oldest_ready_at": (now - timedelta(seconds=300)).isoformat(),
                "oldest_ready_lag_seconds": 300,
                "ready_bucket_count": 1,
                "status_counts": {"revisit": 1},
            },
            {
                "shard_id": 7,
                "ready_row_count": 2,
                "oldest_ready_at": (now - timedelta(seconds=120)).isoformat(),
                "oldest_ready_lag_seconds": 120,
                "ready_bucket_count": 1,
                "status_counts": {"queued": 1, "retry": 1},
            },
        ],
        "ready_bucket_profile_limit": 10,
        "ready_bucket_profile_count": 2,
        "ready_bucket_profiles_truncated": False,
        "ready_bucket_profiles": [
            {
                "shard_id": 8,
                "ready_bucket": 1_779_281_700,
                "ready_row_count": 1,
                "oldest_ready_at": (now - timedelta(seconds=300)).isoformat(),
                "oldest_ready_lag_seconds": 300,
                "max_priority_score": 70,
                "status_counts": {"revisit": 1},
            },
            {
                "shard_id": 7,
                "ready_bucket": 1_779_282_000,
                "ready_row_count": 2,
                "oldest_ready_at": (now - timedelta(seconds=120)).isoformat(),
                "oldest_ready_lag_seconds": 120,
                "max_priority_score": 90,
                "status_counts": {"queued": 1, "retry": 1},
            },
        ],
        "limitations": [
            "compact_profile_only",
            "bounded_ready_rows_only",
            "not_exact_queue_depth",
            "not_throughput_metric",
            "not_worker_lease",
            "raw_urls_not_returned",
        ],
    }
    assert "https://" not in json.dumps(result)
    assert "example.com" not in json.dumps(result)
    db.query.return_value.limit.assert_called_once_with(11)


def test_frontier_ready_queue_lag_alert_profile_summarizes_thresholds_without_raw_urls() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 0, tzinfo=UTC)
    rows = [
        FrontierReadyQueue(
            id=1,
            url_id=101,
            topic_frontier_state_id=201,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=8,
            ready_bucket=1_779_281_700,
            ready_at=now - timedelta(seconds=900),
            priority_desc=-70,
            priority_score=70,
            crawl_status="revisit",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=False,
            canonical_hash_prefix="aaaabbbbccccdddd",
            host_hash_prefix="hosthash00000001",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
        ),
        FrontierReadyQueue(
            id=2,
            url_id=102,
            topic_frontier_state_id=202,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=7,
            ready_bucket=1_779_282_000,
            ready_at=now - timedelta(seconds=120),
            priority_desc=-90,
            priority_score=90,
            crawl_status="queued",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=True,
            canonical_hash_prefix="bbbbccccddddeeee",
            host_hash_prefix="hosthash00000002",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
        ),
    ]
    db.query.return_value = _query_with_rows(rows)

    result = runner.frontier_ready_queue_lag_alert_profile(
        db,
        limit=1,
        ready_row_sample_count_warning_threshold=1,
        ready_row_sample_count_critical_threshold=2,
        oldest_ready_lag_warning_seconds=300,
        oldest_ready_lag_critical_seconds=600,
        ready_row_sample_truncated_warning_threshold=1,
        ready_row_sample_truncated_critical_threshold=1,
        now=now,
    )

    assert result["profile"] == "nats-jetstream-inspired-frontier-ready-queue-lag-alert-profile-v1"
    assert result["source"] == "frontier_ready_queue"
    assert result["alert_status"] == "critical"
    assert result["alert_counts"] == {"ok": 0, "warning": 1, "critical": 2}
    alerts = {alert["alert_name"]: alert for alert in result["alerts"]}
    assert alerts["sampled_ready_queue_rows"]["severity"] == "warning"
    assert alerts["oldest_ready_queue_lag_seconds"]["observed_value"] == 900
    assert alerts["oldest_ready_queue_lag_seconds"]["severity"] == "critical"
    assert alerts["ready_queue_lag_sample_truncated"]["severity"] == "critical"
    assert result["lag_summary"]["ready_row_sample_count"] == 1
    assert result["lag_summary"]["ready_row_sample_truncated"] is True
    assert result["execution_policy"]["derived_from_lag_profile"] is True
    assert result["execution_policy"]["raw_urls_returned"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "https://" not in dumped
    assert "example.com" not in dumped
    assert "raw_urls_not_returned" in result["limitations"]
    db.commit.assert_not_called()


def test_frontier_ready_queue_lag_alert_profile_rejects_invalid_threshold_order() -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(
        ValueError,
        match="oldest_ready_lag_warning_seconds must be <= oldest_ready_lag_critical_seconds",
    ):
        runner.frontier_ready_queue_lag_alert_profile(
            db,
            oldest_ready_lag_warning_seconds=600,
            oldest_ready_lag_critical_seconds=300,
        )

    db.query.assert_not_called()


def test_frontier_ready_queue_lag_runbook_profile_maps_alerts_to_operator_actions_without_raw_urls() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 0, tzinfo=UTC)
    rows = [
        FrontierReadyQueue(
            id=1,
            url_id=101,
            topic_frontier_state_id=201,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=8,
            ready_bucket=1_779_281_700,
            ready_at=now - timedelta(seconds=900),
            priority_desc=-70,
            priority_score=70,
            crawl_status="revisit",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=False,
            canonical_hash_prefix="aaaabbbbccccdddd",
            host_hash_prefix="hosthash00000001",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
        ),
        FrontierReadyQueue(
            id=2,
            url_id=102,
            topic_frontier_state_id=202,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=7,
            ready_bucket=1_779_282_000,
            ready_at=now - timedelta(seconds=120),
            priority_desc=-90,
            priority_score=90,
            crawl_status="queued",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=True,
            canonical_hash_prefix="bbbbccccddddeeee",
            host_hash_prefix="hosthash00000002",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
        ),
    ]
    db.query.return_value = _query_with_rows(rows)

    result = runner.frontier_ready_queue_lag_runbook_profile(
        db,
        limit=1,
        ready_row_sample_count_warning_threshold=1,
        ready_row_sample_count_critical_threshold=2,
        oldest_ready_lag_warning_seconds=300,
        oldest_ready_lag_critical_seconds=600,
        ready_row_sample_truncated_warning_threshold=1,
        ready_row_sample_truncated_critical_threshold=1,
        now=now,
    )

    assert result["profile"] == "nats-jetstream-inspired-frontier-ready-queue-lag-runbook-profile-v1"
    assert result["source"] == "frontier_ready_queue_lag_alert_profile"
    assert result["runbook_status"] == "critical"
    assert result["action_counts"] == {"warning": 1, "critical": 2, "unknown": 0}
    assert result["recommended_action_count"] == 3
    actions = {action["alert_name"]: action for action in result["recommended_actions"]}
    assert actions["sampled_ready_queue_rows"]["recommended_action"] == (
        "scale_or_unblock_frontier_ready_queue_consumers"
    )
    assert actions["oldest_ready_queue_lag_seconds"]["recommended_action"] == (
        "prioritize_oldest_ready_queue_backlog"
    )
    assert actions["ready_queue_lag_sample_truncated"]["recommended_action"] == (
        "narrow_or_increase_ready_queue_lag_sample_before_acting"
    )
    assert actions["oldest_ready_queue_lag_seconds"]["automation_policy"] == {
        "auto_remediation": False,
        "requires_operator_review": True,
    }
    assert result["execution_policy"]["auto_remediation"] is False
    assert result["execution_policy"]["raw_urls_returned"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "https://" not in dumped
    assert "example.com" not in dumped
    assert "raw_urls_not_returned" in result["limitations"]
    db.commit.assert_not_called()


def test_frontier_ready_queue_lag_prometheus_metrics_renders_low_cardinality_snapshot() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 0, tzinfo=UTC)
    rows = [
        FrontierReadyQueue(
            id=1,
            url_id=101,
            topic_frontier_state_id=201,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=8,
            ready_bucket=1_779_281_700,
            ready_at=now - timedelta(seconds=900),
            priority_desc=-70,
            priority_score=70,
            crawl_status="revisit",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=False,
            canonical_hash_prefix="aaaabbbbccccdddd",
            host_hash_prefix="hosthash00000001",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
        ),
        FrontierReadyQueue(
            id=2,
            url_id=102,
            topic_frontier_state_id=202,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=7,
            ready_bucket=1_779_282_000,
            ready_at=now - timedelta(seconds=120),
            priority_desc=-90,
            priority_score=90,
            crawl_status="queued",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=True,
            canonical_hash_prefix="bbbbccccddddeeee",
            host_hash_prefix="hosthash00000002",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
        ),
    ]
    db.query.return_value = _query_with_rows(rows)

    result = runner.frontier_ready_queue_lag_prometheus_metrics(
        db,
        limit=1,
        ready_row_sample_count_warning_threshold=1,
        ready_row_sample_count_critical_threshold=2,
        oldest_ready_lag_warning_seconds=300,
        oldest_ready_lag_critical_seconds=600,
        ready_row_sample_truncated_warning_threshold=1,
        ready_row_sample_truncated_critical_threshold=1,
        now=now,
    )

    assert result["profile"] == "nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-metrics-v1"
    assert result["content_type"] == "text/plain; version=0.0.4"
    assert result["runbook_status"] == "critical"
    assert result["execution_policy"]["low_cardinality_metrics_only"] is True
    assert result["execution_policy"]["raw_urls_returned"] is False
    text = result["text"]
    assert "webarchiver_frontier_ready_queue_lag_runbook_status 2" in text
    assert 'webarchiver_frontier_ready_queue_lag_runbook_actions_total{severity="critical"} 2' in text
    assert 'webarchiver_frontier_ready_queue_lag_runbook_actions_total{severity="warning"} 1' in text
    assert "webarchiver_frontier_ready_queue_lag_sampled_rows 1" in text
    assert "webarchiver_frontier_ready_queue_oldest_ready_lag_seconds 900" in text
    assert "webarchiver_frontier_ready_queue_lag_sample_truncated 1" in text
    assert "webarchiver_frontier_ready_queue_lag_sample_limit 1" in text
    assert "https://" not in text
    assert "example.com" not in text
    assert "shard_id" not in text
    assert "minimal_prometheus_text_snapshot" in result["limitations"]
    assert "low_cardinality_metrics_only" in result["limitations"]
    db.commit.assert_not_called()


def test_frontier_ready_queue_lag_prometheus_alert_rules_template_references_metrics_and_runbook() -> None:
    runner = FrontierRunner()

    result = runner.frontier_ready_queue_lag_prometheus_alert_rules()

    assert result["profile"] == "nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-alert-rules-v1"
    assert result["source"] == "frontier_ready_queue_lag_prometheus_metrics"
    assert result["rule_count"] == 3
    assert result["execution_policy"]["database_read"] is False
    assert result["execution_policy"]["prometheus_rule_execution"] is False
    assert result["execution_policy"]["queue_mutation"] is False
    text = result["text"]
    assert text.startswith("# profile: nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-alert-rules-v1")
    assert "webarchiver_frontier_ready_queue_lag_runbook_status >= 2" in text
    assert "webarchiver_frontier_ready_queue_lag_runbook_status == 1" in text
    assert "webarchiver_frontier_ready_queue_lag_sample_truncated > 0" in text
    assert "GET /api/frontier/ready-queue/lag-runbook-profile" in text
    assert "https://" not in text
    assert "shard_id" not in text
    assert "raw_urls_not_returned" in result["limitations"]
    assert "not_prometheus_rule_engine" in result["limitations"]


def test_frontier_ready_queue_lag_webhook_payload_profile_builds_low_cardinality_payload_without_delivery() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 0, tzinfo=UTC)
    rows = [
        FrontierReadyQueue(
            id=1,
            url_id=101,
            topic_frontier_state_id=201,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=8,
            ready_bucket=1_779_281_700,
            ready_at=now - timedelta(seconds=900),
            priority_desc=-70,
            priority_score=70,
            crawl_status="revisit",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=False,
            canonical_hash_prefix="aaaabbbbccccdddd",
            host_hash_prefix="hosthash00000001",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
        ),
        FrontierReadyQueue(
            id=2,
            url_id=102,
            topic_frontier_state_id=202,
            apex_domain_id=3,
            full_domain_id=4,
            shard_id=7,
            ready_bucket=1_779_282_000,
            ready_at=now - timedelta(seconds=120),
            priority_desc=-90,
            priority_score=90,
            crawl_status="queued",
            eligible_by_domain=True,
            suppression_hint=None,
            should_render=True,
            canonical_hash_prefix="bbbbccccddddeeee",
            host_hash_prefix="hosthash00000002",
            row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
        ),
    ]
    db.query.return_value = _query_with_rows(rows)

    result = runner.frontier_ready_queue_lag_webhook_payload_profile(
        db,
        limit=1,
        min_status="critical",
        ready_row_sample_count_warning_threshold=1,
        ready_row_sample_count_critical_threshold=2,
        oldest_ready_lag_warning_seconds=300,
        oldest_ready_lag_critical_seconds=600,
        ready_row_sample_truncated_warning_threshold=1,
        ready_row_sample_truncated_critical_threshold=1,
        now=now,
    )

    assert result["profile"] == "nats-jetstream-inspired-frontier-ready-queue-lag-webhook-payload-profile-v1"
    assert result["delivery_recommended"] is True
    assert result["execution_policy"]["webhook_url_accepted"] is False
    assert result["execution_policy"]["notification_delivery"] is False
    assert result["execution_policy"]["raw_urls_returned"] is False
    payload = result["payload"]
    assert payload["profile"] == "nats-jetstream-inspired-frontier-ready-queue-lag-webhook-payload-v1"
    assert payload["alert_status"] == "critical"
    assert payload["min_status"] == "critical"
    assert payload["delivery_recommended"] is True
    assert payload["delivery_boundaries"]["webhook_url_included"] is False
    assert payload["delivery_boundaries"]["raw_urls_included"] is False
    assert payload["delivery_boundaries"]["shard_dimension_included"] is False
    assert payload["delivery_boundaries"]["ready_bucket_dimension_included"] is False
    assert payload["delivery_boundaries"]["notification_delivery_performed"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "https://" not in dumped
    assert "example.com" not in dumped
    assert "raw_urls_not_returned" in result["limitations"]
    assert "low_cardinality_notification_payload" in result["limitations"]
    db.commit.assert_not_called()


def test_frontier_ready_queue_lag_webhook_payload_profile_rejects_invalid_min_status() -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(ValueError, match="min_status must be warning or critical"):
        runner.frontier_ready_queue_lag_webhook_payload_profile(db, min_status="ok")

    db.query.assert_not_called()


def test_claim_frontier_ready_queue_item_creates_lease_attempt_and_marks_row_claimed() -> None:
    runner = FrontierRunner()
    now = datetime(2026, 5, 20, 13, 10, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    url = _url(url_id=9, original_url="https://example.com/a", path="/a")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90, topic_score=60, uncertainty_score=20)
    host_budget = HostBudgetState(id=40, apex_domain_id=3, host_key="example.com", status="active", allowed_concurrency=2)
    crawl_job = CrawlJob(id=30, name="default-frontier", status="active")
    db = Mock()

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        query_mock.first.return_value = value
        return query_mock

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return one(ready)
        if model is CrawlJob:
            return one(crawl_job)
        if model is HostBudgetState:
            return one(host_budget)
        if model is Url:
            return one((url, full, apex, state))
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    with (
        patch("webarchiver.application.frontier.secrets.randbits", return_value=70),
        patch("webarchiver.application.frontier._issue_work_queue_claim_token", return_value=_fixed_claim_token("active-token")),
    ):
        result = runner.claim_frontier_ready_queue_item(db, ready_queue_id=5, now=now)

    attempt = _added_instance(db, FrontierAttempt)
    claim = _claim_from_ready_row(ready)
    assert result["profile"] == "cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1"
    assert result["status"] == "claimed"
    assert result["ready_queue_id"] == 5
    assert result["url_id"] == 9
    assert result["crawl_job_id"] == 30
    assert result["claim_marker_id"] == 70
    assert result["claim_token"] == "active-token"
    assert result["claim_expires_at"] == (now + timedelta(minutes=10)).isoformat()
    assert result["claim_token_returned_once"] is True
    assert result["frontier_attempt_id"] == attempt.id
    assert result["limitations"] == [
        "single_row_claim_only",
        "not_run_next_execution_path",
        "not_exactly_once_commit",
    ]
    assert ready.crawl_status == "claimed"
    assert claim["status"] == "claimed"
    assert claim["claimed_at"] == now.isoformat()
    assert claim["claim_marker_id"] == 70
    assert claim["claim_token"] == "active-token"
    assert claim["claim_token_hash"] == hashlib.sha256(b"active-token").hexdigest()
    assert claim["claim_token_hash_prefix"] == hashlib.sha256(b"active-token").hexdigest()[:16]
    assert not any(isinstance(call.args[0], FrontierClaimMarker) for call in db.add.call_args_list)
    assert attempt.crawl_job_id == 30
    assert attempt.url_id == 9
    assert attempt.topic_frontier_state_id == 12
    assert attempt.status == "selected"
    assert attempt.selected_priority == 90
    assert attempt.claim_marker_id == 70
    assert state.last_selected_at == now
    assert state.selected_count == 1
    assert url.last_attempted_at == now
    assert host_budget.in_flight_count == 1
    db.commit.assert_called_once()


def test_claim_frontier_ready_queue_item_records_matching_worker_lease_evidence() -> None:
    runner = FrontierRunner()
    now = datetime(2026, 5, 20, 13, 12, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    worker_lease = FrontierWorkerLease(
        id=77,
        worker_id="worker-a",
        shard_id=7,
        host_partition_id=7,
        lease_generation=4,
        status="active",
        acquired_at=now - timedelta(seconds=10),
        renewed_at=now - timedelta(seconds=5),
        expires_at=now + timedelta(seconds=25),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=1,
        worker_set_hash="workers-hash",
        lease_json={"profile": "kubernetes-inspired-frontier-worker-lease-v1"},
    )
    url = _url(url_id=9, original_url="https://example.com/a", path="/a")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90, topic_score=60, uncertainty_score=20)
    host_budget = HostBudgetState(id=40, apex_domain_id=3, host_key="example.com", status="active", allowed_concurrency=2)
    crawl_job = CrawlJob(id=30, name="default-frontier", status="active")
    db = Mock()

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        query_mock.first.return_value = value
        return query_mock

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return one(ready)
        if model is FrontierWorkerLease:
            return one(worker_lease)
        if model is CrawlJob:
            return one(crawl_job)
        if model is HostBudgetState:
            return one(host_budget)
        if model is Url:
            return one((url, full, apex, state))
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    result = runner.claim_frontier_ready_queue_item(
        db,
        ready_queue_id=5,
        worker_id="worker-a",
        worker_lease_generation=4,
        now=now,
    )

    expected_evidence = {
        "profile": "kubernetes-inspired-ready-queue-worker-claim-v1",
        "source": "frontier_worker_leases",
        "worker_lease_id": 77,
        "worker_id": "worker-a",
        "worker_lease_generation": 4,
        "shard_id": 7,
        "expires_at": worker_lease.expires_at.isoformat(),
    }
    assert result["worker_claim_evidence"] == expected_evidence
    assert result["limitations"] == [
        "single_row_claim_only",
        "not_run_next_execution_path",
        "not_exactly_once_commit",
    ]
    assert ready.row_key_json["claim"]["worker_claim_evidence"] == expected_evidence


def test_claim_frontier_ready_queue_item_requires_worker_lease_fields_when_policy_is_required() -> None:
    runner = FrontierRunner(require_ready_queue_worker_lease=True)
    db = Mock()

    with pytest.raises(ValueError, match="worker_id and worker_lease_generation are required"):
        runner.claim_frontier_ready_queue_item(db, ready_queue_id=5)

    db.query.assert_not_called()


def test_claim_next_frontier_ready_queue_item_requires_worker_lease_fields_when_policy_is_required() -> None:
    runner = FrontierRunner(require_ready_queue_worker_lease=True)
    db = Mock()

    with pytest.raises(ValueError, match="worker_id and worker_lease_generation are required"):
        runner.claim_next_frontier_ready_queue_item(db)

    db.query.assert_not_called()


def test_claim_frontier_ready_queue_item_rejects_stale_worker_lease_generation() -> None:
    runner = FrontierRunner()
    now = datetime(2026, 5, 20, 13, 14, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    db = Mock()

    def query(model, *extra):
        if model is FrontierReadyQueue:
            q = _query_with_rows([ready])
            q.one_or_none.return_value = ready
            return q
        if model is FrontierWorkerLease:
            q = _query_with_rows([])
            q.one_or_none.return_value = None
            return q
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    result = runner.claim_frontier_ready_queue_item(
        db,
        ready_queue_id=5,
        worker_id="worker-a",
        worker_lease_generation=3,
        now=now,
    )

    assert result is None
    assert ready.crawl_status == "queued"
    db.add.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize(
    ("worker_lease", "expected_name"),
    [
        (
            FrontierWorkerLease(
                id=78,
                worker_id="worker-a",
                shard_id=8,
                lease_generation=4,
                status="active",
                expires_at=datetime(2026, 5, 20, 13, 20, tzinfo=UTC),
            ),
            "wrong-shard",
        ),
        (
            FrontierWorkerLease(
                id=79,
                worker_id="worker-a",
                shard_id=7,
                lease_generation=4,
                status="active",
                expires_at=datetime(2026, 5, 20, 13, 13, tzinfo=UTC),
            ),
            "expired",
        ),
    ],
)
def test_claim_frontier_ready_queue_item_rejects_worker_lease_that_does_not_match_claim_boundary(
    worker_lease: FrontierWorkerLease,
    expected_name: str,
) -> None:
    runner = FrontierRunner()
    now = datetime(2026, 5, 20, 13, 14, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    db = Mock()

    def query(model, *extra):
        if model is FrontierReadyQueue:
            q = _query_with_rows([ready])
            q.one_or_none.return_value = ready
            return q
        if model is FrontierWorkerLease:
            q = _query_with_rows([])
            q.one_or_none.return_value = None
            return q
        raise AssertionError(f"unexpected query model {model!r} {extra!r} for {expected_name}")

    db.query.side_effect = query

    result = runner.claim_frontier_ready_queue_item(
        db,
        ready_queue_id=5,
        worker_id=worker_lease.worker_id,
        worker_lease_generation=worker_lease.lease_generation,
        now=now,
    )

    assert result is None
    assert ready.crawl_status == "queued"
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_claim_next_frontier_ready_queue_item_claims_first_ready_row_by_hot_key_order() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 20, tzinfo=UTC)
    first = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
    )
    second = FrontierReadyQueue(
        id=6,
        url_id=10,
        topic_frontier_state_id=13,
        apex_domain_id=4,
        full_domain_id=5,
        shard_id=8,
        ready_bucket=1_779_282_300,
        ready_at=now - timedelta(seconds=10),
        priority_desc=-80,
        priority_score=80,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=True,
        canonical_hash_prefix="bbb123bbb123bbbb",
        host_hash_prefix="ccc456ccc456cccc",
    )
    worker_lease = FrontierWorkerLease(
        id=77,
        worker_id="worker-a",
        shard_id=7,
        lease_generation=4,
        status="active",
        expires_at=now + timedelta(seconds=30),
    )
    ready_query = _query_with_rows([first, second])

    def query(model, *extra):
        if model is FrontierWorkerLease:
            return _query_with_rows([worker_lease])
        if model is FrontierReadyQueue:
            return ready_query
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query
    claimed = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1",
        "status": "claimed",
        "ready_queue_id": 5,
        "claim_marker_id": 70,
        "frontier_attempt_id": 80,
    }
    runner._claim_locked_frontier_ready_queue_row = Mock(return_value=claimed)  # type: ignore[attr-defined]

    result = runner.claim_next_frontier_ready_queue_item(
        db,
        limit=25,
        shard_id=7,
        worker_id="worker-a",
        worker_lease_generation=4,
        now=now,
        crawl_job_id=30,
    )

    assert result == {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-next-v1",
        "source": "frontier_ready_queue",
        "status": "claimed",
        "limit": 25,
        "shard_id": 7,
        "ready_at_lte": now.isoformat(),
        "scanned_count": 1,
        "ready_queue_id": 5,
        "claim": claimed,
        "claim_order_policy": {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1",
            "scope": "single_shard_hot_key_order",
            "ordering_fields": [
                "shard_id",
                "ready_bucket",
                "topic_score_bucket_desc",
                "branch_yield_score_desc",
                "ready_at",
                "priority_desc",
                "url_id",
            ],
            "fairness_policy": "caller_or_worker_owned_shard_scope",
        },
        "limitations": [
            "bounded_scan_only",
            "locked_candidate_claim",
            "not_single_sql_dequeue_update",
            "not_run_next_execution_path",
        ],
        "worker_shard_filter_evidence": {
            "profile": "kubernetes-inspired-ready-queue-worker-shard-filter-v1",
            "source": "frontier_worker_leases",
            "worker_id": "worker-a",
            "worker_lease_generation": 4,
            "explicit_shard_id": 7,
            "owned_shard_ids": [7],
        },
    }
    runner._claim_locked_frontier_ready_queue_row.assert_called_once_with(
        db,
        ready_row=first,
        crawl_job_id=30,
        worker_id="worker-a",
        worker_lease_generation=4,
        now=now,
    )
    ready_query.order_by.assert_called_once()
    ready_query.with_for_update.assert_called_once_with(skip_locked=True)
    ready_query.limit.assert_called_once_with(25)


def _seed_topic_aware_ready_rows(
    *,
    now: datetime,
    rows: list[dict[str, object]],
) -> list[FrontierReadyQueue]:
    seeded: list[FrontierReadyQueue] = []
    for entry in rows:
        seeded.append(
            FrontierReadyQueue(
                id=int(entry["url_id"]) + 1000,
                url_id=int(entry["url_id"]),
                topic_frontier_state_id=int(entry["url_id"]) + 2000,
                apex_domain_id=3,
                full_domain_id=4,
                shard_id=int(entry["shard_id"]),
                ready_bucket=int(entry["ready_bucket"]),
                ready_at=now - timedelta(seconds=int(entry["ready_at_seconds_ago"])),
                priority_desc=int(entry["priority_desc"]),
                priority_score=-int(entry["priority_desc"]),
                topic_score_bucket=int(entry["topic_score_bucket"]),
                branch_yield_score=int(entry["branch_yield_score"]),
                crawl_status="queued",
                eligible_by_domain=True,
                suppression_hint=None,
                should_render=False,
                canonical_hash_prefix=f"{int(entry['url_id']):016d}",
                host_hash_prefix="example_com_____",
                row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
            )
        )
    return seeded


def test_claim_next_frontier_ready_queue_item_prefers_higher_topic_score_bucket_within_ready_bucket() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 22, 13, 20, tzinfo=UTC)
    # Pre-sort by production ordering (shard_id ASC, ready_bucket ASC,
    # topic_score_bucket DESC, branch_yield_score DESC, ready_at ASC, ...)
    # so the mock returns rows in the order the SUT would scan after order_by.
    seeded = _seed_topic_aware_ready_rows(
        now=now,
        rows=[
            {
                "url_id": 102,
                "shard_id": 0,
                "ready_bucket": int(now.timestamp()) // 300 * 300,
                "topic_score_bucket": 8,
                "branch_yield_score": 0,
                "ready_at_seconds_ago": 10,
                "priority_desc": 0,
            },
            {
                "url_id": 103,
                "shard_id": 0,
                "ready_bucket": int(now.timestamp()) // 300 * 300,
                "topic_score_bucket": 5,
                "branch_yield_score": 30,
                "ready_at_seconds_ago": 60,
                "priority_desc": -200,
            },
            {
                "url_id": 101,
                "shard_id": 0,
                "ready_bucket": int(now.timestamp()) // 300 * 300,
                "topic_score_bucket": 2,
                "branch_yield_score": 50,
                "ready_at_seconds_ago": 30,
                "priority_desc": -100,
            },
        ],
    )
    ready_query = _query_with_rows(seeded)

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return ready_query
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query
    runner._claim_locked_frontier_ready_queue_row = Mock(  # type: ignore[attr-defined]
        side_effect=lambda db, *, ready_row, **kwargs: {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1",
            "status": "claimed",
            "ready_queue_id": ready_row.id,
            "url_id": ready_row.url_id,
        }
    )

    result = runner.claim_next_frontier_ready_queue_item(db, limit=10, now=now)

    assert result.get("status") == "claimed"
    assert result.get("ready_queue_id") is not None
    claimed_url_id = (result.get("claim") or {}).get("url_id")
    assert claimed_url_id == 102
    order_fragments = _compiled_order_by_fragments(ready_query)
    assert "frontier_ready_queue.topic_score_bucket desc" in order_fragments
    assert "frontier_ready_queue.branch_yield_score desc" in order_fragments


def test_claim_next_frontier_ready_queue_item_breaks_topic_bucket_ties_with_branch_yield_score() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 22, 13, 20, tzinfo=UTC)
    # All rows share topic_score_bucket=7, so branch_yield_score DESC decides;
    # pre-sort accordingly: 202 (branch=40), 203 (branch=20), 201 (branch=5).
    seeded = _seed_topic_aware_ready_rows(
        now=now,
        rows=[
            {
                "url_id": 202,
                "shard_id": 0,
                "ready_bucket": int(now.timestamp()) // 300 * 300,
                "topic_score_bucket": 7,
                "branch_yield_score": 40,
                "ready_at_seconds_ago": 90,
                "priority_desc": 0,
            },
            {
                "url_id": 203,
                "shard_id": 0,
                "ready_bucket": int(now.timestamp()) // 300 * 300,
                "topic_score_bucket": 7,
                "branch_yield_score": 20,
                "ready_at_seconds_ago": 30,
                "priority_desc": 0,
            },
            {
                "url_id": 201,
                "shard_id": 0,
                "ready_bucket": int(now.timestamp()) // 300 * 300,
                "topic_score_bucket": 7,
                "branch_yield_score": 5,
                "ready_at_seconds_ago": 5,
                "priority_desc": 0,
            },
        ],
    )
    ready_query = _query_with_rows(seeded)

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return ready_query
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query
    runner._claim_locked_frontier_ready_queue_row = Mock(  # type: ignore[attr-defined]
        side_effect=lambda db, *, ready_row, **kwargs: {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1",
            "status": "claimed",
            "ready_queue_id": ready_row.id,
            "url_id": ready_row.url_id,
        }
    )

    result = runner.claim_next_frontier_ready_queue_item(db, limit=10, now=now)

    claimed_url_id = (result.get("claim") or {}).get("url_id")
    assert claimed_url_id == 202


def test_claim_next_frontier_ready_queue_item_falls_back_to_ready_at_when_topic_and_yield_tie() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 22, 13, 20, tzinfo=UTC)
    # All rows share topic_score_bucket=5 and branch_yield_score=10, so
    # ready_at ASC decides; pre-sort: 303 (90s ago), 302 (60s ago), 301 (30s ago).
    seeded = _seed_topic_aware_ready_rows(
        now=now,
        rows=[
            {
                "url_id": 303,
                "shard_id": 0,
                "ready_bucket": int(now.timestamp()) // 300 * 300,
                "topic_score_bucket": 5,
                "branch_yield_score": 10,
                "ready_at_seconds_ago": 90,
                "priority_desc": 0,
            },
            {
                "url_id": 302,
                "shard_id": 0,
                "ready_bucket": int(now.timestamp()) // 300 * 300,
                "topic_score_bucket": 5,
                "branch_yield_score": 10,
                "ready_at_seconds_ago": 60,
                "priority_desc": 0,
            },
            {
                "url_id": 301,
                "shard_id": 0,
                "ready_bucket": int(now.timestamp()) // 300 * 300,
                "topic_score_bucket": 5,
                "branch_yield_score": 10,
                "ready_at_seconds_ago": 30,
                "priority_desc": 0,
            },
        ],
    )
    ready_query = _query_with_rows(seeded)

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return ready_query
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query
    runner._claim_locked_frontier_ready_queue_row = Mock(  # type: ignore[attr-defined]
        side_effect=lambda db, *, ready_row, **kwargs: {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1",
            "status": "claimed",
            "ready_queue_id": ready_row.id,
            "url_id": ready_row.url_id,
        }
    )

    result = runner.claim_next_frontier_ready_queue_item(db, limit=10, now=now)

    claimed_url_id = (result.get("claim") or {}).get("url_id")
    assert claimed_url_id == 303


def test_claim_next_frontier_ready_queue_item_uses_shard_hot_key_order_when_shard_scoped() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 20, tzinfo=UTC)
    ready_query = _query_with_rows([])

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return ready_query
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    result = runner.claim_next_frontier_ready_queue_item(
        db,
        limit=25,
        shard_id=7,
        now=now,
    )

    assert result["status"] == "no_claimable_ready_queue_item"
    order_fragments = _compiled_order_by_fragments(ready_query)
    assert order_fragments == [
        "frontier_ready_queue.shard_id asc",
        "frontier_ready_queue.ready_bucket asc",
        "frontier_ready_queue.topic_score_bucket desc",
        "frontier_ready_queue.branch_yield_score desc",
        "frontier_ready_queue.ready_at asc",
        "frontier_ready_queue.priority_desc asc",
        "frontier_ready_queue.url_id asc",
    ]
    assert result["claim_order_policy"]["scope"] == "single_shard_hot_key_order"


def test_claim_next_frontier_ready_queue_item_uses_global_topic_order_without_shard_bias() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 20, tzinfo=UTC)
    ready_query = _query_with_rows([])

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return ready_query
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    result = runner.claim_next_frontier_ready_queue_item(
        db,
        limit=25,
        now=now,
    )

    assert result["status"] == "no_claimable_ready_queue_item"
    order_fragments = _compiled_order_by_fragments(ready_query)
    assert order_fragments == [
        "frontier_ready_queue.ready_bucket asc",
        "frontier_ready_queue.topic_score_bucket desc",
        "frontier_ready_queue.branch_yield_score desc",
        "frontier_ready_queue.ready_at asc",
        "frontier_ready_queue.priority_desc asc",
        "frontier_ready_queue.shard_id asc",
        "frontier_ready_queue.url_id asc",
    ]
    assert result["claim_order_policy"] == {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1",
        "scope": "global_ready_bucket_topic_order",
        "ordering_fields": [
            "ready_bucket",
            "topic_score_bucket_desc",
            "branch_yield_score_desc",
            "ready_at",
            "priority_desc",
            "shard_id",
            "url_id",
        ],
        "fairness_policy": "shard_id_tie_breaker_only_to_avoid_low_shard_bias",
    }


def test_claim_next_frontier_ready_queue_item_claims_locked_candidate_without_public_requery() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 22, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    url = _url(url_id=9, original_url="https://example.com/a", path="/a")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90, topic_score=60, uncertainty_score=20)
    host_budget = HostBudgetState(
        id=40,
        apex_domain_id=3,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=2,
    )
    crawl_job = CrawlJob(id=30, name="default-frontier", status="active")
    ready_query = _query_with_rows([ready])

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        query_mock.first.return_value = value
        return query_mock

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return ready_query
        if model is CrawlJob:
            return one(crawl_job)
        if model is HostBudgetState:
            return one(host_budget)
        if model is Url:
            return one((url, full, apex, state))
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    def assign_ids_on_flush():
        for call in db.add.call_args_list:
            value = call.args[0]
            if isinstance(value, FrontierClaimMarker) and value.id is None:
                value.id = 70
            if isinstance(value, FrontierAttempt) and value.id is None:
                value.id = 80

    runner.claim_frontier_ready_queue_item = Mock(side_effect=AssertionError("claim-next should use locked candidate row"))  # type: ignore[method-assign]

    with (
        patch("webarchiver.application.frontier.secrets.randbits", return_value=70),
        patch("webarchiver.application.frontier._issue_work_queue_claim_token", return_value=_fixed_claim_token("active-token")),
    ):
        result = runner.claim_next_frontier_ready_queue_item(
            db,
            limit=25,
            shard_id=7,
            now=now,
            crawl_job_id=30,
        )

    attempt = _added_instance(db, FrontierAttempt)
    claim = _claim_from_ready_row(ready)
    assert result["status"] == "claimed"
    assert result["ready_queue_id"] == 5
    assert result["scanned_count"] == 1
    assert result["claim"]["claim_marker_id"] == 70
    assert result["claim"]["frontier_attempt_id"] == attempt.id
    assert result["claim"]["claim_locking_evidence"]["scope"] == "ready_queue_claim"
    assert "delegates_single_row_claim" not in result["limitations"]
    assert "locked_candidate_claim" in result["limitations"]
    assert ready.crawl_status == "claimed"
    assert claim["claim_marker_id"] == 70
    assert claim["claim_token"] == "active-token"
    assert attempt.claim_marker_id == 70
    assert not any(isinstance(call.args[0], FrontierClaimMarker) for call in db.add.call_args_list)
    runner.claim_frontier_ready_queue_item.assert_not_called()
    ready_query.with_for_update.assert_called_once_with(skip_locked=True)


def test_claim_next_frontier_ready_queue_item_filters_worker_bound_scan_to_owned_shards() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 24, tzinfo=UTC)
    owned_lease = FrontierWorkerLease(
        id=77,
        worker_id="worker-a",
        shard_id=7,
        lease_generation=4,
        status="active",
        expires_at=now + timedelta(seconds=30),
    )
    wrong_shard = FrontierReadyQueue(
        id=6,
        url_id=10,
        topic_frontier_state_id=13,
        apex_domain_id=4,
        full_domain_id=5,
        shard_id=8,
        ready_bucket=1_779_282_000,
        ready_at=now - timedelta(seconds=40),
        priority_desc=-95,
        priority_score=95,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="bbb123bbb123bbbb",
        host_hash_prefix="ccc456ccc456cccc",
    )
    owned_row = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_282_300,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
    )
    worker_lease_query = _query_with_rows([owned_lease])
    ready_query = _query_with_rows([wrong_shard, owned_row])

    def ready_filter(*criteria):
        filter_text = "\n".join(str(criterion) for criterion in criteria)
        if "frontier_ready_queue.shard_id IN" in filter_text:
            ready_query.all.return_value = [owned_row]
        return ready_query

    ready_query.filter.side_effect = ready_filter

    def query(model, *extra):
        if model is FrontierWorkerLease:
            return worker_lease_query
        if model is FrontierReadyQueue:
            return ready_query
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query
    claimed = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1",
        "status": "claimed",
        "ready_queue_id": 5,
        "claim_marker_id": 70,
        "frontier_attempt_id": 80,
    }

    def claim_only_owned(*args, **kwargs):
        assert kwargs["ready_row"] is owned_row
        return claimed

    runner._claim_locked_frontier_ready_queue_row = Mock(side_effect=claim_only_owned)  # type: ignore[attr-defined]

    result = runner.claim_next_frontier_ready_queue_item(
        db,
        limit=1,
        worker_id="worker-a",
        worker_lease_generation=4,
        now=now,
        crawl_job_id=30,
    )

    assert result["status"] == "claimed"
    assert result["ready_queue_id"] == 5
    assert result["scanned_count"] == 1
    assert result["worker_shard_filter_evidence"] == {
        "profile": "kubernetes-inspired-ready-queue-worker-shard-filter-v1",
        "source": "frontier_worker_leases",
        "worker_id": "worker-a",
        "worker_lease_generation": 4,
        "explicit_shard_id": None,
        "owned_shard_ids": [7],
    }
    assert _compiled_order_by_fragments(ready_query) == [
        "frontier_ready_queue.shard_id asc",
        "frontier_ready_queue.ready_bucket asc",
        "frontier_ready_queue.topic_score_bucket desc",
        "frontier_ready_queue.branch_yield_score desc",
        "frontier_ready_queue.ready_at asc",
        "frontier_ready_queue.priority_desc asc",
        "frontier_ready_queue.url_id asc",
    ]
    assert result["claim_order_policy"]["scope"] == "single_shard_hot_key_order"
    assert result["claim_order_policy"]["fairness_policy"] == "caller_or_worker_owned_shard_scope"
    runner._claim_locked_frontier_ready_queue_row.assert_called_once_with(
        db,
        ready_row=owned_row,
        crawl_job_id=30,
        worker_id="worker-a",
        worker_lease_generation=4,
        now=now,
    )


def test_run_next_from_frontier_ready_queue_forwards_shard_id_to_claim_next() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 13, 28, tzinfo=UTC)
    claim_wrapper = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-next-v1",
        "source": "frontier_ready_queue",
        "status": "no_claimable_ready_queue_item",
        "ready_queue_id": None,
        "claim": None,
    }
    runner.claim_next_frontier_ready_queue_item = Mock(return_value=claim_wrapper)  # type: ignore[method-assign]

    result = runner.run_next_from_frontier_ready_queue(
        db,
        shard_id=7,
        crawl_job_id=30,
        worker_id="worker-a",
        worker_lease_generation=4,
        now=now,
    )

    assert result is None
    runner.claim_next_frontier_ready_queue_item.assert_called_once_with(
        db,
        crawl_job_id=30,
        shard_id=7,
        worker_id="worker-a",
        worker_lease_generation=4,
        now=now,
    )


def test_run_next_from_frontier_ready_queue_rejects_ready_queue_id_with_shard_id() -> None:
    runner = FrontierRunner()
    db = Mock()

    with pytest.raises(ValueError, match="shard_id cannot be combined with ready_queue_id"):
        runner.run_next_from_frontier_ready_queue(
            db,
            ready_queue_id=5,
            shard_id=7,
            worker_id="worker-a",
            worker_lease_generation=4,
        )


def test_claim_frontier_ready_queue_item_locks_ready_row_with_skip_locked_for_multi_worker_safety() -> None:
    """Atomic claim must use ``SELECT ... FOR UPDATE SKIP LOCKED`` so concurrent
    workers cannot race on the same ``frontier_ready_queue`` row. SQLAlchemy's
    ``with_for_update(skip_locked=True)`` is the portable primitive."""

    runner = FrontierRunner()
    now = datetime(2026, 5, 20, 13, 30, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_283_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    url = _url(url_id=9, original_url="https://example.com/a", path="/a")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90, topic_score=60, uncertainty_score=20)
    host_budget = HostBudgetState(id=40, apex_domain_id=3, host_key="example.com", status="active", allowed_concurrency=2)
    crawl_job = CrawlJob(id=30, name="default-frontier", status="active")
    db = Mock()
    ready_query = _query_with_rows([ready])
    ready_query.one_or_none.return_value = ready

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return ready_query
        if model is CrawlJob:
            q = _query_with_rows([crawl_job])
            q.one_or_none.return_value = crawl_job
            return q
        if model is HostBudgetState:
            q = _query_with_rows([host_budget])
            q.one_or_none.return_value = host_budget
            return q
        if model is Url:
            q = _query_with_rows([(url, full, apex, state)])
            q.one_or_none.return_value = (url, full, apex, state)
            return q
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    result = runner.claim_frontier_ready_queue_item(db, ready_queue_id=5, now=now)

    assert result is not None
    ready_query.with_for_update.assert_called_once_with(skip_locked=True)


def test_claim_frontier_ready_queue_item_returns_none_when_skip_locked_returns_no_row() -> None:
    """When another worker holds the row lock, SKIP LOCKED returns no row;
    the claim helper must surface this as ``None`` instead of fabricating a claim."""

    runner = FrontierRunner()
    now = datetime(2026, 5, 20, 13, 35, tzinfo=UTC)
    db = Mock()
    ready_query = _query_with_rows([])
    ready_query.one_or_none.return_value = None

    db.query.return_value = ready_query

    result = runner.claim_frontier_ready_queue_item(db, ready_queue_id=5, now=now)
    assert result is None
    ready_query.with_for_update.assert_called_once_with(skip_locked=True)


def test_claim_frontier_ready_queue_item_rejects_stale_domain_policy_before_creating_lease() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 14, 45, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_286_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    url = _url(url_id=9, original_url="https://example.com/a", path="/a")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(
        id=3,
        apex_hostname="example.com",
        status="paused",
        success_count=0,
        failure_count=0,
        crawl_count=0,
    )
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90)

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        return query_mock

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return one(ready)
        if model is Url:
            return one((url, full, apex, state))
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    result = runner.claim_frontier_ready_queue_item(db, ready_queue_id=5, now=now)

    assert result is None
    assert ready.crawl_status == "suppressed"
    assert ready.eligible_by_domain is False
    assert ready.suppression_hint == "domain-paused"
    assert ready.row_key_json["claim_rejected"] == {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-rejected-v1",
        "status": "rejected",
        "reason": "domain-paused",
        "rejected_at": now.isoformat(),
    }
    db.add.assert_not_called()
    db.commit.assert_called_once_with()


def test_claim_frontier_ready_queue_item_refreshes_future_frontier_eligibility_before_creating_lease() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 20, 14, 50, tzinfo=UTC)
    next_ready_at = now + timedelta(minutes=30)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_286_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    url = _url(url_id=9, original_url="https://example.com/a", path="/a")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(
        id=12,
        url_id=9,
        crawl_status="queued",
        priority_score=90,
        next_eligible_at=next_ready_at,
    )

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        return query_mock

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return one(ready)
        if model is Url:
            return one((url, full, apex, state))
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    result = runner.claim_frontier_ready_queue_item(db, ready_queue_id=5, now=now)

    assert result is None
    assert ready.crawl_status == "blocked"
    assert ready.ready_at == next_ready_at
    assert ready.ready_bucket == int(next_ready_at.timestamp()) // 300 * 300
    assert ready.row_key_json["claim_rejected"] == {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-rejected-v1",
        "status": "rejected",
        "reason": "frontier-next-eligible-at",
        "rejected_at": now.isoformat(),
    }
    db.add.assert_not_called()
    db.commit.assert_called_once_with()


def test_run_next_from_frontier_ready_queue_executes_claimed_row_and_finishes_success() -> None:
    runner = FrontierRunner()
    runner.script_execution = Mock()
    db = Mock()
    now = datetime(2026, 5, 20, 15, 0, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_286_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    url = _url(url_id=9, original_url="https://example.com/a", path="/a")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90, topic_score=60, uncertainty_score=20)
    host_budget = HostBudgetState(
        id=40,
        apex_domain_id=3,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=2,
    )
    crawl_job = CrawlJob(id=30, name="default-frontier", status="active")
    worker_lease = FrontierWorkerLease(
        id=77,
        worker_id="worker-a",
        shard_id=7,
        lease_generation=4,
        status="active",
        expires_at=now + timedelta(seconds=30),
    )

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        query_mock.first.return_value = value
        return query_mock

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return one(ready)
        if model is FrontierWorkerLease:
            return one(worker_lease)
        if model is CrawlJob:
            return one(crawl_job)
        if model is HostBudgetState:
            return one(host_budget)
        if model is Url:
            return one((url, full, apex, state))
        if model is FrontierClaimMarker:
            return one(_added_instance(db, FrontierClaimMarker))
        if model is FrontierAttempt:
            return one(_added_instance(db, FrontierAttempt))
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query
    def assign_ids_on_flush():
        for call in db.add.call_args_list:
            value = call.args[0]
            if isinstance(value, FrontierClaimMarker) and value.id is None:
                value.id = 70
            if isinstance(value, FrontierAttempt) and value.id is None:
                value.id = 80

    db.flush.side_effect = assign_ids_on_flush
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py",
        capture_id=42,
        capture_kind="get",
        script_id=1,
    )

    result = runner.run_next_from_frontier_ready_queue(
        db,
        ready_queue_id=5,
        crawl_job_id=30,
        worker_id="worker-a",
        worker_lease_generation=4,
        now=now,
    )

    attempt = _added_instance(db, FrontierAttempt)
    claim = _claim_from_ready_row(ready)
    run_next = _run_next_from_ready_row(ready)
    expected_worker_evidence = {
        "profile": "kubernetes-inspired-ready-queue-worker-claim-v1",
        "source": "frontier_worker_leases",
        "worker_lease_id": 77,
        "worker_id": "worker-a",
        "worker_lease_generation": 4,
        "shard_id": 7,
        "expires_at": worker_lease.expires_at.isoformat(),
    }
    assert result["profile"] == "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1"
    assert result["status"] == "captured"
    assert result["default_run_next_source"] == "frontier_ready_queue"
    assert result["worker_claim_evidence"] == expected_worker_evidence
    assert result["capture_id"] == 42
    assert result["ready_queue_id"] == 5
    assert result["claim_marker_id"] == claim["claim_marker_id"]
    assert result["frontier_attempt_id"] == attempt.id
    assert result["claim_locking_evidence"] == {
        "profile": "postgres-skip-locked-ready-queue-claim-locking-v1",
        "source": "claim_frontier_ready_queue_item",
        "row_lock": "FOR UPDATE SKIP LOCKED",
        "scope": "ready_queue_claim",
        "limitations": [
            "execution_after_claim_is_synchronous",
            "not_single_sql_dequeue_update",
            "not_exactly_once_commit",
        ],
    }
    assert "not_default_run_next_path" not in result["limitations"]
    assert "not_skip_locked" not in result["limitations"]
    runner.script_execution.execute_url.assert_called_once_with(db, url="https://example.com/a", url_id=9)
    assert not any(isinstance(call.args[0], FrontierClaimMarker) for call in db.add.call_args_list)
    assert attempt.status == "captured"
    assert attempt.result_json["capture_id"] == 42
    assert attempt.result_json["frontier_claim_update"]["claim_marker_status"] == "completed"
    assert host_budget.in_flight_count == 0
    assert state.crawl_status == "revisit"
    assert ready.crawl_status == "revisit"
    assert ready.ready_at == state.next_eligible_at
    assert claim["worker_claim_evidence"] == expected_worker_evidence
    assert run_next["status"] == "captured"
    assert run_next["frontier_attempt_id"] == attempt.id
    assert db.commit.call_count >= 2


def test_run_next_from_frontier_ready_queue_marks_failure_and_requeues_ready_row() -> None:
    runner = FrontierRunner()
    runner.script_execution = Mock()
    db = Mock()
    now = datetime(2026, 5, 20, 15, 30, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_286_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    url = _url(url_id=9, original_url="https://example.com/a", path="/a")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90, topic_score=60, uncertainty_score=20)
    host_budget = HostBudgetState(
        id=40,
        apex_domain_id=3,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=2,
    )
    crawl_job = CrawlJob(id=30, name="default-frontier", status="active")

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        query_mock.first.return_value = value
        return query_mock

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return one(ready)
        if model is CrawlJob:
            return one(crawl_job)
        if model is HostBudgetState:
            return one(host_budget)
        if model is Url:
            return one((url, full, apex, state))
        if model is FrontierClaimMarker:
            return one(_added_instance(db, FrontierClaimMarker))
        if model is FrontierAttempt:
            return one(_added_instance(db, FrontierAttempt))
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    def assign_ids_on_flush():
        for call in db.add.call_args_list:
            value = call.args[0]
            if isinstance(value, FrontierClaimMarker) and value.id is None:
                value.id = 70
            if isinstance(value, FrontierAttempt) and value.id is None:
                value.id = 80

    db.flush.side_effect = assign_ids_on_flush
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner.run_next_from_frontier_ready_queue(db, ready_queue_id=5, crawl_job_id=30, now=now)

    attempt = _added_instance(db, FrontierAttempt)
    run_next = _run_next_from_ready_row(ready)
    assert not any(isinstance(call.args[0], FrontierClaimMarker) for call in db.add.call_args_list)
    assert attempt.status == "failed"
    assert attempt.result_json["status"] == "failed"
    assert attempt.result_json["error_kind"] == "RuntimeError"
    assert attempt.result_json["frontier_claim_update"]["claim_marker_status"] == "failed"
    assert attempt.result_json["frontier_result_commit"]["attempt_status"] == "failed"
    assert host_budget.in_flight_count == 0
    assert state.crawl_status == "retry"
    assert ready.crawl_status == "retry"
    assert ready.ready_at == state.next_eligible_at
    assert run_next["status"] == "failed"
    assert run_next["frontier_attempt_id"] == attempt.id


def test_run_next_from_frontier_ready_queue_requeues_unknown_execution_result() -> None:
    runner = FrontierRunner()
    runner.script_execution = Mock()
    db = Mock()
    now = datetime(2026, 5, 20, 15, 35, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_286_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    url = _url(url_id=9, original_url="https://example.com/a", path="/a")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90, topic_score=60, uncertainty_score=20)
    host_budget = HostBudgetState(
        id=40,
        apex_domain_id=3,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=2,
    )
    crawl_job = CrawlJob(id=30, name="default-frontier", status="active")

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        query_mock.first.return_value = value
        return query_mock

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return one(ready)
        if model is CrawlJob:
            return one(crawl_job)
        if model is HostBudgetState:
            return one(host_budget)
        if model is Url:
            return one((url, full, apex, state))
        if model is FrontierClaimMarker:
            return one(_added_instance(db, FrontierClaimMarker))
        if model is FrontierAttempt:
            return one(_added_instance(db, FrontierAttempt))
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    def assign_ids_on_flush():
        for call in db.add.call_args_list:
            value = call.args[0]
            if isinstance(value, FrontierClaimMarker) and value.id is None:
                value.id = 70
            if isinstance(value, FrontierAttempt) and value.id is None:
                value.id = 80

    db.flush.side_effect = assign_ids_on_flush
    runner.script_execution.execute_url.return_value = {"unexpected": "result"}

    with pytest.raises(RuntimeError, match="unsupported execution result type"):
        runner.run_next_from_frontier_ready_queue(db, ready_queue_id=5, crawl_job_id=30, now=now)

    attempt = _added_instance(db, FrontierAttempt)
    run_next = _run_next_from_ready_row(ready)
    assert not any(isinstance(call.args[0], FrontierClaimMarker) for call in db.add.call_args_list)
    assert attempt.status == "failed"
    assert attempt.result_json["error_kind"] == "RuntimeError"
    assert attempt.result_json["frontier_claim_update"]["claim_marker_status"] == "failed"
    assert attempt.result_json["frontier_result_commit"]["attempt_status"] == "failed"
    assert host_budget.in_flight_count == 0
    assert state.crawl_status == "retry"
    assert ready.crawl_status == "retry"
    assert run_next["status"] == "failed"


def test_run_next_from_frontier_ready_queue_marks_trial_execution_error_without_public_failure() -> None:
    runner = FrontierRunner()
    runner.script_execution = Mock()
    db = Mock()
    now = datetime(2026, 5, 20, 15, 40, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_286_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    url = _url(
        url_id=9,
        original_url="https://example.com/a",
        path="/a",
        consecutive_failures=2,
        last_error_kind="TimeoutError",
    )
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90, topic_score=60, uncertainty_score=20)
    host_budget = HostBudgetState(
        id=40,
        apex_domain_id=3,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=2,
    )
    crawl_job = CrawlJob(id=30, name="default-frontier", status="active")
    raw_error_kind = "https://secret.example/private RuntimeError stack must-not-copy"

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        query_mock.first.return_value = value
        return query_mock

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return one(ready)
        if model is CrawlJob:
            return one(crawl_job)
        if model is HostBudgetState:
            return one(host_budget)
        if model is Url:
            return one((url, full, apex, state))
        if model is FrontierClaimMarker:
            return one(_added_instance(db, FrontierClaimMarker))
        if model is FrontierAttempt:
            return one(_added_instance(db, FrontierAttempt))
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    def assign_ids_on_flush():
        for call in db.add.call_args_list:
            value = call.args[0]
            if isinstance(value, FrontierClaimMarker) and value.id is None:
                value.id = 70
            if isinstance(value, FrontierAttempt) and value.id is None:
                value.id = 80

    db.flush.side_effect = assign_ids_on_flush
    runner.script_execution.execute_url.side_effect = TrialExecutionError(
        package_id=5,
        trial_run_id=9,
        url="https://example.com/a",
        error_kind=raw_error_kind,
    )

    result = runner.run_next_from_frontier_ready_queue(db, ready_queue_id=5, crawl_job_id=30, now=now)

    attempt = _added_instance(db, FrontierAttempt)
    run_next = _run_next_from_ready_row(ready)
    assert result["status"] == "trial_failed"
    assert result["error_kind"] == "runtime_error"
    assert not any(isinstance(call.args[0], FrontierClaimMarker) for call in db.add.call_args_list)
    assert attempt.status == "trial_failed"
    assert attempt.error_kind == "runtime_error"
    assert attempt.result_json["error_kind"] == "runtime_error"
    assert attempt.result_json["frontier_claim_update"]["claim_marker_status"] == "failed"
    assert host_budget.in_flight_count == 0
    assert url.consecutive_failures == 2
    assert url.last_error_kind == "TimeoutError"
    assert apex.failure_count == 0
    assert state.crawl_status == "queued"
    assert ready.crawl_status == "blocked"
    assert run_next["status"] == "trial_failed"
    dumped = json.dumps({"result": result, "attempt": attempt.result_json, "ready": ready.row_key_json})
    assert "https://secret.example" not in dumped
    assert "must-not-copy" not in dumped


def test_run_next_from_frontier_ready_queue_marks_trial_quota_blocked_terminal() -> None:
    runner = FrontierRunner()
    runner.script_execution = Mock()
    db = Mock()
    now = datetime(2026, 5, 20, 15, 45, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_286_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    url = _url(url_id=9, original_url="https://example.com/a", path="/a")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90, topic_score=60, uncertainty_score=20)
    host_budget = HostBudgetState(
        id=40,
        apex_domain_id=3,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=2,
    )
    crawl_job = CrawlJob(id=30, name="default-frontier", status="active")

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        query_mock.first.return_value = value
        return query_mock

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return one(ready)
        if model is CrawlJob:
            return one(crawl_job)
        if model is HostBudgetState:
            return one(host_budget)
        if model is Url:
            return one((url, full, apex, state))
        if model is FrontierClaimMarker:
            return one(_added_instance(db, FrontierClaimMarker))
        if model is FrontierAttempt:
            return one(_added_instance(db, FrontierAttempt))
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    def assign_ids_on_flush():
        for call in db.add.call_args_list:
            value = call.args[0]
            if isinstance(value, FrontierClaimMarker) and value.id is None:
                value.id = 70
            if isinstance(value, FrontierAttempt) and value.id is None:
                value.id = 80

    db.flush.side_effect = assign_ids_on_flush
    runner.script_execution.execute_url.return_value = TrialBlockedResult(
        package_id=5,
        trial_run_id=9,
        blocked_url_id=11,
        url="https://example.com/a",
    )

    result = runner.run_next_from_frontier_ready_queue(db, ready_queue_id=5, crawl_job_id=30, now=now)

    attempt = _added_instance(db, FrontierAttempt)
    run_next = _run_next_from_ready_row(ready)
    assert result["status"] == "blocked_trial_quota"
    assert result["package_id"] == 5
    assert result["ready_queue_id"] == 5
    assert not any(isinstance(call.args[0], FrontierClaimMarker) for call in db.add.call_args_list)
    assert attempt.status == "blocked_trial_quota"
    assert attempt.result_json["frontier_claim_update"]["claim_marker_status"] == "blocked"
    assert host_budget.in_flight_count == 0
    assert ready.crawl_status == "blocked"
    assert run_next["status"] == "blocked_trial_quota"
    assert run_next["frontier_attempt_id"] == attempt.id


def test_run_next_from_frontier_ready_queue_marks_trial_captured_terminal() -> None:
    runner = FrontierRunner()
    runner.script_execution = Mock()
    db = Mock()
    now = datetime(2026, 5, 20, 16, 0, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_286_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    url = _url(url_id=9, original_url="https://example.com/a", path="/a")
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90, topic_score=60, uncertainty_score=20)
    host_budget = HostBudgetState(
        id=40,
        apex_domain_id=3,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=2,
    )
    crawl_job = CrawlJob(id=30, name="default-frontier", status="active")

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        query_mock.first.return_value = value
        return query_mock

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return one(ready)
        if model is CrawlJob:
            return one(crawl_job)
        if model is HostBudgetState:
            return one(host_budget)
        if model is Url:
            return one((url, full, apex, state))
        if model is FrontierClaimMarker:
            return one(_added_instance(db, FrontierClaimMarker))
        if model is FrontierAttempt:
            return one(_added_instance(db, FrontierAttempt))
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    def assign_ids_on_flush():
        for call in db.add.call_args_list:
            value = call.args[0]
            if isinstance(value, FrontierClaimMarker) and value.id is None:
                value.id = 70
            if isinstance(value, FrontierAttempt) and value.id is None:
                value.id = 80

    db.flush.side_effect = assign_ids_on_flush
    runner.script_execution.execute_url.return_value = TrialCapturedResult(
        package_id=5,
        trial_run_id=9,
    )

    result = runner.run_next_from_frontier_ready_queue(db, ready_queue_id=5, crawl_job_id=30, now=now)

    attempt = _added_instance(db, FrontierAttempt)
    run_next = _run_next_from_ready_row(ready)
    assert result["status"] == "trial_captured"
    assert result["package_id"] == 5
    assert result["ready_queue_id"] == 5
    assert not any(isinstance(call.args[0], FrontierClaimMarker) for call in db.add.call_args_list)
    assert attempt.status == "trial_captured"
    assert attempt.result_json["frontier_claim_update"]["claim_marker_status"] == "completed"
    assert host_budget.in_flight_count == 0
    assert ready.crawl_status == "revisit"
    assert run_next["status"] == "trial_captured"
    assert run_next["frontier_attempt_id"] == attempt.id


def test_run_next_from_frontier_ready_queue_marks_trial_script_result_terminal() -> None:
    runner = FrontierRunner()
    runner.script_execution = Mock()
    db = Mock()
    now = datetime(2026, 5, 20, 16, 15, tzinfo=UTC)
    ready = FrontierReadyQueue(
        id=5,
        url_id=9,
        topic_frontier_state_id=12,
        apex_domain_id=3,
        full_domain_id=4,
        shard_id=7,
        ready_bucket=1_779_286_000,
        ready_at=now - timedelta(seconds=30),
        priority_desc=-90,
        priority_score=90,
        crawl_status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=False,
        canonical_hash_prefix="abc123abc123abcd",
        host_hash_prefix="def456def456def0",
        row_key_json={"profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"},
    )
    url = _url(
        url_id=9,
        original_url="https://example.com/a",
        path="/a",
        consecutive_failures=2,
        last_http_status=503,
        last_error_kind="TimeoutError",
    )
    full = FullDomain(id=4, apex_domain_id=3, subdomain=None)
    apex = ApexDomain(id=3, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0)
    state = TopicFrontierState(id=12, url_id=9, crawl_status="queued", priority_score=90, topic_score=60, uncertainty_score=20)
    host_budget = HostBudgetState(
        id=40,
        apex_domain_id=3,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=2,
    )
    crawl_job = CrawlJob(id=30, name="default-frontier", status="active")

    def one(value):
        query_mock = _query_with_rows([value])
        query_mock.one_or_none.return_value = value
        query_mock.first.return_value = value
        return query_mock

    def query(model, *extra):
        if model is FrontierReadyQueue:
            return one(ready)
        if model is CrawlJob:
            return one(crawl_job)
        if model is HostBudgetState:
            return one(host_budget)
        if model is Url:
            return one((url, full, apex, state))
        if model is FrontierClaimMarker:
            return one(_added_instance(db, FrontierClaimMarker))
        if model is FrontierAttempt:
            return one(_added_instance(db, FrontierAttempt))
        raise AssertionError(f"unexpected query model {model!r} {extra!r}")

    db.query.side_effect = query

    def assign_ids_on_flush():
        for call in db.add.call_args_list:
            value = call.args[0]
            if isinstance(value, FrontierClaimMarker) and value.id is None:
                value.id = 70
            if isinstance(value, FrontierAttempt) and value.id is None:
                value.id = 80

    db.flush.side_effect = assign_ids_on_flush
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py",
        capture_id=150,
        capture_kind="get",
        script_id=1,
        is_trial=True,
        trial_run_id=9,
    )

    result = runner.run_next_from_frontier_ready_queue(db, ready_queue_id=5, crawl_job_id=30, now=now)

    attempt = _added_instance(db, FrontierAttempt)
    run_next = _run_next_from_ready_row(ready)
    assert result["status"] == "trial_captured"
    assert result["capture_id"] == 150
    assert result["capture_kind"] == "get"
    assert result["trial_run_id"] == 9
    assert result["ready_queue_id"] == 5
    assert not any(isinstance(call.args[0], FrontierClaimMarker) for call in db.add.call_args_list)
    assert attempt.status == "trial_captured"
    assert attempt.result_json["frontier_claim_update"]["claim_marker_status"] == "completed"
    assert host_budget.in_flight_count == 0
    assert url.last_success_at is None
    assert url.last_capture_id is None
    assert url.last_http_status == 503
    assert url.last_error_kind == "TimeoutError"
    assert url.consecutive_failures == 2
    assert apex.success_count == 0
    assert state.crawl_status == "queued"
    assert ready.crawl_status == "revisit"
    assert run_next["status"] == "trial_captured"
    assert run_next["capture_id"] == 150
    assert run_next["frontier_attempt_id"] == attempt.id


def test_project_frontier_passes_diagnostic_mode_to_candidate_query() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    runner._candidate_rows = Mock(return_value=[])  # type: ignore[method-assign]

    runner.project_frontier(db, include_suppressed=True, _batch_size=123)

    runner._candidate_rows.assert_called_once_with(db, batch_size=123, include_suppressed=True)


def test_project_frontier_passes_execution_mode_to_candidate_query() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    runner._candidate_rows = Mock(return_value=[])  # type: ignore[method-assign]

    runner.project_frontier(db, include_suppressed=False, _batch_size=123)

    runner._candidate_rows.assert_called_once_with(db, batch_size=123, include_suppressed=False)


def test_project_frontier_page_returns_keyset_diagnostic_page_without_priority_reordering() -> None:
    def hints_for(url: str, latest_state=None):
        _ = latest_state
        priority = 95 if url.endswith("/high-priority") else 5
        return _hints(priority=priority, should_render=False, reason_tags=("content",))

    runner = FrontierRunner(evaluate_path_heuristics_fn=hints_for)
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    first = _url(url_id=4, original_url="https://example.com/low-priority", path="/low-priority")
    second = _url(url_id=7, original_url="https://example.com/high-priority", path="/high-priority")
    extra = _url(url_id=11, original_url="https://example.com/extra", path="/extra")
    db.query.return_value = _query_with_rows([(first, full, apex), (second, full, apex), (extra, full, apex)])

    page = runner.project_frontier_page(
        db,
        after_url_id=3,
        limit=2,
        include_suppressed=True,
        partition_count=128,
        include_locality_key=True,
        include_ready_key=True,
        ready_bucket_seconds=300,
        worker_ids=["worker-b", "worker-a"],
        ring_version="workers-2026-05-19",
        replica_count=3,
    )

    assert page["profile"] == "frontera-inspired-keyset-frontier-page-v1"
    assert page["source"] == "runtime_frontier_projection"
    assert page["ordering"] == "url_id_keyset"
    assert page["after_url_id"] == 3
    assert page["limit"] == 2
    assert page["include_suppressed"] is True
    assert page["partition_count"] == 128
    assert page["include_locality_key"] is True
    assert page["include_ready_key"] is True
    assert page["ready_bucket_seconds"] == 300
    assert page["worker_assignment"] == {
        "profile": "ubicrawler-inspired-frontier-worker-assignment-page-v1",
        "algorithm": "highest-random-weight",
        "ring_version": "workers-2026-05-19",
        "replica_count": 3,
        "worker_count": 2,
        "limitations": [
            "diagnostic_assignment_only",
            "not_live_selection_order",
            "not_worker_lease",
            "not_frontier_claim",
        ],
    }
    assert page["truncated"] is True
    assert page["has_more"] is True
    assert page["next_cursor"] == 7
    assert page["limitations"] == [
        "url_id_order_not_priority_order",
        "bounded_page_only",
        "not_live_selection_order",
    ]
    assert [item["url_id"] for item in page["items"]] == [4, 7]
    assert page["items"][0]["suggested_priority"] == 5
    assert page["items"][1]["suggested_priority"] == 95
    assert page["items"][0]["frontier_partition"]["profile"] == "ubicrawler-inspired-frontier-host-partition-v1"
    assert page["items"][0]["frontier_partition"]["partition_count"] == 128
    assert page["items"][0]["frontier_partition"] == page["items"][1]["frontier_partition"]
    assert page["items"][0]["frontier_worker_assignment"]["profile"] == (
        "ubicrawler-inspired-frontier-worker-assignment-v1"
    )
    assert page["items"][0]["frontier_worker_assignment"]["assigned_worker_id"] in {"worker-a", "worker-b"}
    assert page["items"][0]["frontier_worker_assignment"] == page["items"][1]["frontier_worker_assignment"]
    assert page["items"][0]["frontier_locality_key"]["profile"] == "mercator-inspired-host-locality-url-key-v1"
    assert page["items"][0]["frontier_locality_key"]["host_hash_prefix"] == page["items"][1]["frontier_locality_key"][
        "host_hash_prefix"
    ]
    assert page["items"][0]["frontier_locality_key"]["locality_key"] != page["items"][1]["frontier_locality_key"][
        "locality_key"
    ]
    assert page["items"][0]["frontier_ready_row_key"]["profile"] == (
        "cassandra-rocksdb-inspired-frontier-ready-row-key-v1"
    )
    assert page["items"][0]["frontier_ready_row_key"]["storage_model"] == "compact_hot_queue_ready_row"
    assert page["items"][0]["frontier_ready_row_key"]["partition_key"]["shard_id"] == page["items"][0][
        "frontier_partition"
    ]["partition_id"]
    assert page["items"][0]["frontier_ready_row_key"]["partition_key"] == page["items"][1][
        "frontier_ready_row_key"
    ]["partition_key"]
    assert page["items"][0]["frontier_ready_row_key"]["clustering_key"]["url_id"] == 4
    assert page["items"][1]["frontier_ready_row_key"]["clustering_key"]["url_id"] == 7
    assert page["items"][0]["frontier_ready_row_key"]["value_shape"]["url_digest64"] != page["items"][1][
        "frontier_ready_row_key"
    ]["value_shape"]["url_digest64"]
    assert page["items"][0]["url"] not in json.dumps(page["items"][0]["frontier_ready_row_key"])
    assert page["items"][0]["decision_rule_evidence"]["profile"] == "heritrix-inspired-frontier-decision-rule-evidence-v1"


def test_frontier_worker_rebalance_plan_uses_bounded_projection_without_raw_urls() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False, reason_tags=("content",)))
    db = Mock()
    example_apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=None,
    )
    other_apex = ApexDomain(
        id=2,
        apex_hostname="other.example",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=None,
    )
    example_full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    other_full = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    first = _url(url_id=4, original_url="https://example.com/a", path="/a")
    second = _url(url_id=7, original_url="https://example.com/b", path="/b")
    third = _url(url_id=11, original_url="https://other.example/c", path="/c")
    db.query.return_value = _query_with_rows(
        [(first, example_full, example_apex), (second, example_full, example_apex), (third, other_full, other_apex)]
    )

    result = runner.frontier_worker_rebalance_plan(
        db,
        limit=100,
        current_worker_ids=["worker-a", "worker-b"],
        next_worker_ids=["worker-a", "worker-b", "worker-c"],
        current_ring_version="workers-2026-05-19",
        next_ring_version="workers-2026-05-20",
        replica_count=3,
    )

    assert result["profile"] == "rendezvous-ubicrawler-inspired-frontier-worker-rebalance-plan-v1"
    assert result["source"] == "runtime_frontier_projection"
    assert result["planner_source"] == "scheduler.url_identity.frontier_worker_rebalance_plan"
    assert result["sampled_url_count"] == 3
    assert result["observed_host_count"] == 2
    assert result["sample_coverage"] == {
        "limit": 100,
        "sampled_projection_fraction": 1.0,
        "truncated": False,
    }
    assert result["raw_urls_persisted"] is False
    assert "https://example.com/a" not in str(result)


def test_frontier_worker_rebalance_plan_does_not_mark_exact_limit_truncated() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False, reason_tags=("content",)))
    db = Mock()
    apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=None,
    )
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    first = _url(url_id=4, original_url="https://example.com/a", path="/a")
    second = _url(url_id=7, original_url="https://example.com/b", path="/b")
    db.query.return_value = _query_with_rows([(first, full, apex), (second, full, apex)])

    result = runner.frontier_worker_rebalance_plan(
        db,
        limit=2,
        current_worker_ids=["worker-a"],
        next_worker_ids=["worker-a", "worker-b"],
    )

    assert result["sampled_url_count"] == 2
    assert result["sample_coverage"] == {
        "limit": 2,
        "sampled_projection_fraction": 1.0,
        "truncated": False,
    }


def test_next_decision_selects_from_execution_filtered_projection() -> None:
    runner = FrontierRunner()
    db = Mock()
    diagnostic_item = RuntimeFrontierItem(
        frontier_id=1,
        url=_url(url_id=1, original_url="https://example.com/suppressed", path="/suppressed"),
        full_domain=FullDomain(id=1, apex_domain_id=1, subdomain=None),
        apex_domain=ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None),
        hints=_hints(priority=1, should_render=False, suppression="calendar-trap"),
        status="suppressed",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
    )
    executable_item = RuntimeFrontierItem(
        frontier_id=2,
        url=_url(url_id=2, original_url="https://example.com/eligible", path="/eligible"),
        full_domain=FullDomain(id=1, apex_domain_id=1, subdomain=None),
        apex_domain=ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None),
        hints=_hints(priority=90, should_render=False),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
    )
    runner.project_frontier = Mock(  # type: ignore[method-assign]
        side_effect=[
            [executable_item],
            [diagnostic_item],
        ]
    )

    decision = runner.next_decision(db)

    assert decision["status"] == "selected"
    assert decision["selected"]["url"] == "https://example.com/eligible"
    assert decision["counts"]["suppressed"] == 1
    assert runner.project_frontier.call_args_list[0].kwargs == {"limit": 100, "include_suppressed": False}
    assert runner.project_frontier.call_args_list[1].kwargs == {"limit": 100, "include_suppressed": True}


def test_candidate_rows_prefilters_persisted_suppression_for_execution_batches() -> None:
    runner = FrontierRunner()
    db = Mock()
    query_mock = _query_with_rows([])
    db.query.return_value = query_mock

    runner._candidate_rows(db, include_suppressed=False)

    filter_text = "\n".join(str(arg) for call in query_mock.filter.call_args_list for arg in call.args)
    assert "apex_domains.status IS NULL" in filter_text
    assert "topic_frontier_states.suppression_reason IS NULL" in filter_text
    assert "topic_frontier_states.crawl_status IN" in filter_text
    assert "__[POSTCOMPILE_crawl_status_1]" in filter_text


def test_candidate_rows_prefilters_future_apex_cooldown_for_execution_batches() -> None:
    runner = FrontierRunner()
    db = Mock()
    query_mock = _query_with_rows([])
    db.query.return_value = query_mock

    runner._candidate_rows(db, include_suppressed=False)

    filter_text = "\n".join(str(arg) for call in query_mock.filter.call_args_list for arg in call.args)
    assert "apex_domains.cooldown_until IS NULL" in filter_text
    assert "apex_domains.cooldown_until <=" in filter_text


def test_candidate_rows_prefilters_next_eligible_at_for_execution_batches() -> None:
    runner = FrontierRunner()
    db = Mock()
    query_mock = _query_with_rows([])
    db.query.return_value = query_mock

    runner._candidate_rows(db, include_suppressed=False)

    filter_text = "\n".join(str(arg) for call in query_mock.filter.call_args_list for arg in call.args)
    assert "topic_frontier_states.next_eligible_at IS NULL" in filter_text
    assert "topic_frontier_states.next_eligible_at <=" in filter_text
    assert "topic_frontier_states.retry_after <=" not in filter_text
    assert "topic_frontier_states.revisit_after <=" not in filter_text


def test_candidate_rows_keeps_persisted_suppression_for_diagnostic_batches() -> None:
    runner = FrontierRunner()
    db = Mock()
    query_mock = _query_with_rows([])
    db.query.return_value = query_mock

    runner._candidate_rows(db, include_suppressed=True)

    filter_text = "\n".join(str(arg) for call in query_mock.filter.call_args_list for arg in call.args)
    assert "topic_frontier_states.suppression_reason IS NULL" not in filter_text
    assert "topic_frontier_states.crawl_status IN" not in filter_text


def test_candidate_rows_keeps_future_apex_cooldown_for_diagnostic_batches() -> None:
    runner = FrontierRunner()
    db = Mock()
    query_mock = _query_with_rows([])
    db.query.return_value = query_mock

    runner._candidate_rows(db, include_suppressed=True)

    filter_text = "\n".join(str(arg) for call in query_mock.filter.call_args_list for arg in call.args)
    assert "apex_domains.cooldown_until" not in filter_text
    assert "topic_frontier_states.next_eligible_at" not in filter_text


def test_candidate_rows_paginated_keeps_execution_prefilters_aligned() -> None:
    runner = FrontierRunner()
    db = Mock()
    query_mock = _query_with_rows([])
    db.query.return_value = query_mock

    runner._candidate_rows_paginated(db, after_url_id=10, include_suppressed=False)

    filter_text = "\n".join(str(arg) for call in query_mock.filter.call_args_list for arg in call.args)
    assert "apex_domains.status IS NULL" in filter_text
    assert "topic_frontier_states.suppression_reason IS NULL" in filter_text
    assert "topic_frontier_states.crawl_status IN" in filter_text
    assert "urls.id > :id_1" in filter_text


def test_candidate_rows_paginated_prefilters_future_apex_cooldown_for_execution_batches() -> None:
    runner = FrontierRunner()
    db = Mock()
    query_mock = _query_with_rows([])
    db.query.return_value = query_mock

    runner._candidate_rows_paginated(db, after_url_id=10, include_suppressed=False)

    filter_text = "\n".join(str(arg) for call in query_mock.filter.call_args_list for arg in call.args)
    assert "apex_domains.cooldown_until IS NULL" in filter_text
    assert "apex_domains.cooldown_until <=" in filter_text


def test_candidate_rows_paginated_prefilters_next_eligible_at_for_execution_batches() -> None:
    runner = FrontierRunner()
    db = Mock()
    query_mock = _query_with_rows([])
    db.query.return_value = query_mock

    runner._candidate_rows_paginated(db, after_url_id=10, include_suppressed=False)

    filter_text = "\n".join(str(arg) for call in query_mock.filter.call_args_list for arg in call.args)
    assert "topic_frontier_states.next_eligible_at IS NULL" in filter_text
    assert "topic_frontier_states.next_eligible_at <=" in filter_text
    assert "topic_frontier_states.retry_after <=" not in filter_text
    assert "topic_frontier_states.revisit_after <=" not in filter_text



def test_run_next_success_resets_error_fields() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=130,
        original_url="https://example.com/retry-success",
        path="/retry-success",
        consecutive_failures=2,
        last_attempted_at=datetime.now(UTC),
        last_http_status=503,
        last_error_kind="TimeoutError",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=150, capture_kind="get", script_id=1
    )

    runner._run_next_from_projection_fallback(db)

    assert url.last_success_at is not None
    assert url.last_capture_id == 150
    assert url.last_http_status is None
    assert url.last_error_kind is None
    assert url.consecutive_failures == 0


def test_project_frontier_marks_blocked_items_after_projection() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    blocked_until = datetime.now(UTC) + timedelta(minutes=5)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=blocked_until)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=90, original_url="https://example.com/thread/block-me", path="/thread/block-me")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    projected = runner.project_frontier(db, include_suppressed=True)

    assert len(projected) == 1
    assert projected[0].status == "blocked"
    assert projected[0].next_eligible_at == blocked_until


def test_run_next_uses_first_eligible_projected_item() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    blocked_until = datetime.now(UTC) + timedelta(minutes=3)
    blocked_apex = ApexDomain(id=1, apex_hostname="blocked.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=blocked_until)
    allowed_apex = ApexDomain(id=2, apex_hostname="allowed.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    blocked_full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    allowed_full = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    blocked_url = _url(url_id=70, original_url="https://blocked.example/thread/blocked", path="/thread/blocked")
    allowed_url = _url(url_id=71, original_url="https://allowed.example/thread/ok", path="/thread/ok")
    db.query.return_value = _query_with_rows([(blocked_url, blocked_full, blocked_apex), (allowed_url, allowed_full, allowed_apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=77, capture_kind="get", script_id=1
    )

    result = runner._run_next_from_projection_fallback(db)

    assert result["capture_id"] == 77
    assert runner.script_execution.execute_url.call_args.kwargs["url"] == "https://allowed.example/thread/ok"


def test_next_decision_summarizes_selected_candidate_and_blockers() -> None:
    db = Mock()
    blocked_until = datetime.now(UTC) + timedelta(minutes=3)
    blocked_apex = ApexDomain(id=1, apex_hostname="blocked.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=blocked_until)
    allowed_apex = ApexDomain(id=2, apex_hostname="allowed.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    suppressed_apex = ApexDomain(id=3, apex_hostname="assets.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    blocked_full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    allowed_full = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    suppressed_full = FullDomain(id=3, apex_domain_id=3, subdomain=None)
    blocked_url = _url(url_id=70, original_url="https://blocked.example/thread/blocked", path="/thread/blocked")
    allowed_url = _url(url_id=71, original_url="https://allowed.example/thread/ok", path="/thread/ok")
    suppressed_url = _url(url_id=72, original_url="https://assets.example/static/logo.png", path="/static/logo.png")
    db.query.return_value = _query_with_rows(
        [
            (blocked_url, blocked_full, blocked_apex),
            (allowed_url, allowed_full, allowed_apex),
            (suppressed_url, suppressed_full, suppressed_apex),
        ]
    )

    def hints_for(url: str, latest_state=None):
        if url.endswith(".png"):
            return _hints(priority=-40, should_render=False, suppression="non-html-asset", reason_tags=("asset",))
        return _hints(priority=50, should_render=False)

    runner = FrontierRunner(evaluate_path_heuristics_fn=hints_for)

    decision = runner.next_decision(db)

    assert decision == {
        "status": "selected",
        "reason": "selected",
        "selected": {
            "frontier_id": 71,
            "url_id": 71,
            "url": "https://allowed.example/thread/ok",
            "status": "queued",
            "suggested_priority": 50,
            "reason": "content",
            "should_render": False,
            "suppression_hint": None,
            "next_eligible_at": None,
            "attempt_count": 0,
            "topic_hit_score": 0,
            "topic_uncertainty_score": 100,
            "topic_breakdown": {},
            "decision_rule_evidence": _decision_rule_evidence(
                final_decision="scheduler_selectable",
                status="queued",
                status_decision="selectable_status",
                reason_tags=["content"],
            ),
            "canonical_key": "https://allowed.example/thread/ok",
        },
        "counts": {
            "total": 3,
            "eligible": 1,
            "blocked": 1,
            "suppressed": 1,
        },
        "status_flow_summary": {
            "profile": "stormcrawler-inspired-url-status-v1",
            "source": "runtime_frontier_projection",
            "status_counts": {
                "blocked": 1,
                "queued": 1,
                "suppressed": 1,
            },
            "stage_counts": {
                "scheduler_selectable": 1,
                "waiting": 1,
                "suppressed": 1,
                "terminal": 0,
                "unknown": 0,
            },
        },
        "frontier_queue_summary": {
            "profile": "heritrix-inspired-frontier-queue-summary-v1",
            "source": "runtime_frontier_projection",
            "queue_count": 3,
            "limit": 10,
            "truncated": False,
            "queue_limit": 10,
            "returned_queue_count": 3,
            "queue_truncated": False,
            "queues": [
                {
                    "queue_key": "allowed.example",
                    "total": 1,
                    "eligible": 1,
                    "blocked": 0,
                    "suppressed": 0,
                    "terminal": 0,
                    "unknown": 0,
                    "next_eligible_at": None,
                    "max_priority": 50,
                },
                {
                    "queue_key": "assets.example",
                    "total": 1,
                    "eligible": 0,
                    "blocked": 0,
                    "suppressed": 1,
                    "terminal": 0,
                    "unknown": 0,
                    "next_eligible_at": None,
                    "max_priority": -40,
                },
                {
                    "queue_key": "blocked.example",
                    "total": 1,
                    "eligible": 0,
                    "blocked": 1,
                    "suppressed": 0,
                    "terminal": 0,
                    "unknown": 0,
                    "next_eligible_at": blocked_until.isoformat(),
                    "max_priority": 50,
                },
            ],
        },
        "strategy": {
            "name": "single-topic-best-first",
            "version": "single-topic-best-first-v1",
            "ranking_factors": [
                "domain_eligibility",
                "suppression",
                "topic_score",
                "branch_yield_adjustment",
                "uncertainty",
                "path_priority",
                "render_hint",
            ],
            "pacing_policy": {
                "low_yield_single_concurrency_threshold": -50,
                "high_latency_single_concurrency_ms": 5000,
                "low_yield_cooldown_threshold": -80,
                "low_yield_cooldown_seconds": 600,
                "slow_success_cooldown_latency_ms": 10000,
                "slow_success_cooldown_seconds": 300,
                "autothrottle_enabled": 1,
                "autothrottle_target_latency_ms": 3000,
                "autothrottle_max_concurrency": 4,
                "autothrottle_min_delay_ms": 500,
                "autothrottle_max_delay_ms": 30000,
            },
            "focus_policy": {
                "mode": "soft-focus",
                "irrelevant_page_outlink_policy": "score",
            },
            "refetch_policy": {
                "source": "path_heuristics.revisit_hint",
                "rapid_revisit_seconds": 3600,
                "normal_revisit_seconds": 604800,
                "slow_revisit_seconds": 2592000,
                "rare_revisit_seconds": 7776000,
            },
            "robots_policy": {
                "source": "robots_policy",
                "respect_allow_disallow": True,
                "respect_crawl_delay": True,
                "respect_request_rate": True,
            },
            "rendering_policy": {
                "source": "path_heuristics.should_render",
                "browser_capture_mode": "conditional",
                "browser_engine": "playwright",
                "archive_proxy": "not_configured",
            },
            "queue_policy": {
                "source": "runtime_projection",
                "queue_model": "projection",
                "ordering": "priority",
                "dedupe_scope": "canonical_url",
                "max_retries": 3,
                "session_pool": "not_configured",
            },
            "evaluation_policy": {
                "source": "historical_frontier_attempts",
                "comparison_mode": "shadow-replay",
                "baseline_strategy_version": "single-topic-best-first-v1",
                "lookback_attempts": 500,
                "minimum_labeled_outcomes": 25,
                "metrics": [
                    "topic_hit_rate",
                    "capture_success_rate",
                    "mean_selected_priority",
                    "host_budget_block_rate",
                    "duplicate_suppression_rate",
                    "discovery_hit_rate",
                    "mean_discovered_url_count",
                "saved_information_hit_rate",
                "mean_saved_record_count",
                "mean_structured_field_count",
                "saved_identity_evidence_hit_rate",
                "mean_saved_identity_digest_count",
                "search_index_hit_rate",
                    "mean_search_index_document_count",
                    "readable_search_index_hit_rate",
                    "mean_readable_search_index_document_count",
                    "low_noise_search_index_hit_rate",
                    "mean_low_noise_search_index_document_count",
                ],
                "auto_activation": False,
            },
            "audit_policy": {
                "source": "frontier_attempts.result_json.frontier_decision_audit",
                "candidate_snapshot_profile": "compact-frontier-candidate-snapshot-v1",
                "candidate_snapshot_limit": 25,
                "candidate_snapshot_max_limit": 100,
                "decision_audit_retention_days": 30,
            },
        },
        "next_eligible_at": blocked_until.isoformat(),
    }


def test_next_decision_exposes_invalid_active_strategy_fallback_evidence() -> None:
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=71, original_url="https://example.com/thread/ok", path="/thread/ok")
    active_strategy = FrontierStrategyVersion(
        id=9,
        name="single-topic-best-first",
        version="single-topic-best-first-invalid-active",
        status="active",
        descriptor_json={"ranking_factors": ["unknown_factor"]},
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    strategy_query = Mock()
    strategy_query.filter.return_value = strategy_query
    strategy_query.order_by.return_value = strategy_query
    strategy_query.first.return_value = active_strategy

    def query_for(*args):
        if args == (FrontierStrategyVersion,):
            return strategy_query
        return candidate_query

    db.query.side_effect = query_for
    runner = _runner_with_hints(_hints(priority=50, should_render=False))

    decision = runner.next_decision(db)

    assert decision["strategy"]["version"] == "single-topic-best-first-v1"
    assert decision["strategy"]["runtime_resolution"] == {
        "status": "fallback_to_default",
        "reason": "invalid_active_descriptor",
        "configured_strategy_version_id": 9,
        "configured_strategy_version": "single-topic-best-first-invalid-active",
        "fallback_strategy_version": "single-topic-best-first-v1",
        "validation_error": "invalid frontier strategy descriptor: unknown ranking factor unknown_factor",
    }


def test_next_decision_invalid_active_strategy_clears_stale_runtime_strategy() -> None:
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=71, original_url="https://example.com/thread/ok", path="/thread/ok")
    active_strategy = FrontierStrategyVersion(
        id=9,
        name="single-topic-best-first",
        version="single-topic-best-first-invalid-active",
        status="active",
        descriptor_json={"ranking_factors": ["unknown_factor"]},
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    strategy_query = Mock()
    strategy_query.filter.return_value = strategy_query
    strategy_query.order_by.return_value = strategy_query
    strategy_query.first.return_value = active_strategy

    def query_for(*args):
        if args == (FrontierStrategyVersion,):
            return strategy_query
        return candidate_query

    db.query.side_effect = query_for
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner._runtime_frontier_strategy = frontier_strategy_descriptor_from_json(
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        descriptor_json={"ranking_factors": ["domain_eligibility", "topic_score"]},
    )

    decision = runner.next_decision(db)

    assert decision["strategy"]["version"] == "single-topic-best-first-v1"
    assert decision["strategy"]["runtime_resolution"]["reason"] == "invalid_active_descriptor"


def test_next_decision_missing_active_strategy_clears_previous_database_strategy() -> None:
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=71, original_url="https://example.com/thread/ok", path="/thread/ok")
    active_strategy = FrontierStrategyVersion(
        id=8,
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        status="active",
        descriptor_json={"ranking_factors": ["domain_eligibility", "topic_score"]},
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    strategy_query = Mock()
    strategy_query.filter.return_value = strategy_query
    strategy_query.order_by.return_value = strategy_query
    strategy_query.first.return_value = active_strategy

    def query_for(*args):
        if args == (FrontierStrategyVersion,):
            return strategy_query
        return candidate_query

    db.query.side_effect = query_for
    runner = _runner_with_hints(_hints(priority=50, should_render=False))

    first_decision = runner.next_decision(db)
    strategy_query.first.return_value = None
    second_decision = runner.next_decision(db)

    assert first_decision["strategy"]["version"] == "single-topic-best-first-v2"
    assert second_decision["strategy"]["version"] == "single-topic-best-first-v1"
    assert "runtime_resolution" not in second_decision["strategy"]


def test_run_next_failure_records_current_exception_kind() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=150, original_url="https://example.com/explode", path="/explode", consecutive_failures=1)
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = ValueError("boom")

    with pytest.raises(ValueError):
        runner._run_next_from_projection_fallback(db)

    assert url.last_error_kind == "ValueError"
    assert url.consecutive_failures == 2



def test_project_frontier_limit_none_returns_all_projected_items() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    urls = [_url(url_id=i, original_url=f"https://example.com/thread/{i}", path=f"/thread/{i}") for i in range(1, 4)]
    db.query.return_value = _query_with_rows([(url, full, apex) for url in urls])

    projected = runner.project_frontier(db, limit=None, include_suppressed=False)

    assert len(projected) == 3
    assert [item.url.id for item in projected] == [1, 2, 3]



def test_project_frontier_keeps_domain_below_quota_eligible() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    apex = ApexDomain(id=3, apex_hostname="below-quota.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=3, apex_domain_id=3, subdomain=None)
    recent_url = _url(
        url_id=210,
        original_url="https://below-quota.example/thread/recent",
        path="/thread/recent",
        last_attempted_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    db.query.return_value = _query_with_rows([(recent_url, full, apex)])

    projected = runner.project_frontier(db, include_suppressed=True)

    assert len(projected) == 1
    assert projected[0].status == "queued"
    assert projected[0].eligible_by_domain is True
    assert "domain-quota-window" not in projected[0].hints.reason_tags


def test_project_frontier_blocks_domain_at_quota_with_recent_attempts() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    apex = ApexDomain(id=4, apex_hostname="at-quota.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=4, apex_domain_id=4, subdomain=None)
    recent_one = _url(
        url_id=220,
        original_url="https://at-quota.example/thread/one",
        path="/thread/one",
        last_attempted_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    recent_two = _url(
        url_id=221,
        original_url="https://at-quota.example/thread/two",
        path="/thread/two",
        last_attempted_at=datetime.now(UTC) - timedelta(minutes=2),
    )
    db.query.return_value = _query_with_rows([(recent_one, full, apex), (recent_two, full, apex)])

    projected = runner.project_frontier(db, include_suppressed=True)

    assert len(projected) == 2
    assert all(item.status == "blocked" for item in projected)
    assert all(item.eligible_by_domain is False for item in projected)
    assert all(item.hints.suppression_hint == "domain-quota-window" for item in projected)
    assert all("domain-quota-window" in item.hints.reason_tags for item in projected)


def test_project_frontier_quota_blocked_item_has_next_eligible_at_set_to_earliest_window_release() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    now = datetime.now(UTC)
    apex = ApexDomain(id=10, apex_hostname="quota.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=10, apex_domain_id=10, subdomain=None)
    recent_one = _url(
        url_id=300,
        original_url="https://quota.example/page/one",
        path="/page/one",
        last_attempted_at=now - timedelta(minutes=1),
    )
    recent_two = _url(
        url_id=301,
        original_url="https://quota.example/page/two",
        path="/page/two",
        last_attempted_at=now - timedelta(minutes=2),
    )
    db.query.return_value = _query_with_rows([(recent_one, full, apex), (recent_two, full, apex)])

    projected = runner.project_frontier(db, include_suppressed=True)

    assert len(projected) == 2
    for item in projected:
        assert item.status == "blocked"
        assert item.next_eligible_at is not None
        assert item.next_eligible_at > now - timedelta(minutes=3)
        assert item.next_eligible_at == recent_two.last_attempted_at + _DOMAIN_QUOTA_WINDOW


def test_domain_next_eligible_at_returns_none_when_eligible() -> None:
    now = datetime.now(UTC)
    result = frontier_projection_policy.domain_next_eligible_at(
        cooldown_until=None,
        over_quota=False,
        oldest_attempt_in_window=None,
        now=now,
        domain_quota_window=_DOMAIN_QUOTA_WINDOW,
    )
    assert result is None


def test_domain_next_eligible_at_returns_cooldown_when_only_cooldown_applies() -> None:
    now = datetime.now(UTC)
    cooldown = now + timedelta(minutes=10)
    result = frontier_projection_policy.domain_next_eligible_at(
        cooldown_until=cooldown,
        over_quota=False,
        oldest_attempt_in_window=None,
        now=now,
        domain_quota_window=_DOMAIN_QUOTA_WINDOW,
    )
    assert result == cooldown


def test_domain_next_eligible_at_returns_quota_release_when_only_quota_applies() -> None:
    now = datetime.now(UTC)
    oldest_attempt = now - timedelta(minutes=2)
    result = frontier_projection_policy.domain_next_eligible_at(
        cooldown_until=None,
        over_quota=True,
        oldest_attempt_in_window=oldest_attempt,
        now=now,
        domain_quota_window=_DOMAIN_QUOTA_WINDOW,
    )
    assert result == oldest_attempt + _DOMAIN_QUOTA_WINDOW


def test_domain_next_eligible_at_returns_later_of_cooldown_and_quota_when_both_apply() -> None:
    now = datetime.now(UTC)
    cooldown = now + timedelta(minutes=10)
    oldest_attempt = now - timedelta(minutes=1)
    quota_release = oldest_attempt + _DOMAIN_QUOTA_WINDOW
    result = frontier_projection_policy.domain_next_eligible_at(
        cooldown_until=cooldown,
        over_quota=True,
        oldest_attempt_in_window=oldest_attempt,
        now=now,
        domain_quota_window=_DOMAIN_QUOTA_WINDOW,
    )
    assert result == max(cooldown, quota_release)


def test_domain_next_eligible_at_picks_cooldown_when_cooldown_is_later() -> None:
    now = datetime.now(UTC)
    cooldown = now + timedelta(minutes=10)
    oldest_attempt = now - timedelta(minutes=4)
    result = frontier_projection_policy.domain_next_eligible_at(
        cooldown_until=cooldown,
        over_quota=True,
        oldest_attempt_in_window=oldest_attempt,
        now=now,
        domain_quota_window=_DOMAIN_QUOTA_WINDOW,
    )
    assert result == cooldown


def test_project_frontier_combined_cooldown_and_quota_picks_later_release_time() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    now = datetime.now(UTC)
    cooldown_time = now + timedelta(minutes=10)
    apex = ApexDomain(id=20, apex_hostname="both.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=cooldown_time)
    full = FullDomain(id=20, apex_domain_id=20, subdomain=None)
    recent_one = _url(
        url_id=400,
        original_url="https://both.example/page/one",
        path="/page/one",
        last_attempted_at=now - timedelta(minutes=1),
    )
    recent_two = _url(
        url_id=401,
        original_url="https://both.example/page/two",
        path="/page/two",
        last_attempted_at=now - timedelta(minutes=2),
    )
    db.query.return_value = _query_with_rows([(recent_one, full, apex), (recent_two, full, apex)])

    projected = runner.project_frontier(db, include_suppressed=True)

    assert len(projected) == 2
    for item in projected:
        assert item.status == "blocked"
        assert item.next_eligible_at is not None
        quota_release = recent_two.last_attempted_at + _DOMAIN_QUOTA_WINDOW
        assert item.next_eligible_at == max(cooldown_time, quota_release)


def test_frontier_ready_queue_model_exposes_topic_aware_claim_columns() -> None:
    columns = {c.name for c in FrontierReadyQueue.__table__.columns}
    assert "topic_score_bucket" in columns
    assert "branch_yield_score" in columns

    topic_col = FrontierReadyQueue.__table__.columns["topic_score_bucket"]
    yield_col = FrontierReadyQueue.__table__.columns["branch_yield_score"]
    assert topic_col.nullable is False
    assert yield_col.nullable is False

    index_names = {ix.name for ix in FrontierReadyQueue.__table__.indexes}
    assert "ix_frontier_ready_queue_topic_claim_ordering" in index_names

    topic_index = next(
        ix
        for ix in FrontierReadyQueue.__table__.indexes
        if ix.name == "ix_frontier_ready_queue_topic_claim_ordering"
    )
    column_names = [
        getattr(expr, "name", None) or str(expr).split()[0].strip('"')
        for expr in topic_index.expressions
    ]
    assert column_names == [
        "shard_id",
        "ready_bucket",
        "topic_score_bucket",
        "branch_yield_score",
        "ready_at",
        "priority_desc",
        "url_id",
    ]


def test_ready_queue_topic_score_bucket_clamps_score_to_zero_through_ten() -> None:
    assert frontier_ready_queue_ordering.topic_score_bucket(0) == 0
    assert frontier_ready_queue_ordering.topic_score_bucket(9) == 0
    assert frontier_ready_queue_ordering.topic_score_bucket(10) == 1
    assert frontier_ready_queue_ordering.topic_score_bucket(55) == 5
    assert frontier_ready_queue_ordering.topic_score_bucket(99) == 9
    assert frontier_ready_queue_ordering.topic_score_bucket(100) == 10
    assert frontier_ready_queue_ordering.topic_score_bucket(150) == 10
    assert frontier_ready_queue_ordering.topic_score_bucket(-5) == 0


def test_ready_queue_topic_score_bucket_treats_invalid_inputs_as_zero() -> None:
    assert frontier_ready_queue_ordering.topic_score_bucket(None) == 0
    assert frontier_ready_queue_ordering.topic_score_bucket(True) == 0
    assert frontier_ready_queue_ordering.topic_score_bucket(False) == 0
    assert frontier_ready_queue_ordering.topic_score_bucket("75") == 0
    assert frontier_ready_queue_ordering.topic_score_bucket(float("nan")) == 0


def test_ready_queue_branch_yield_score_rounds_and_clamps_to_postgres_int_range() -> None:
    assert frontier_ready_queue_ordering.branch_yield_score(0) == 0
    assert frontier_ready_queue_ordering.branch_yield_score(12) == 12
    assert frontier_ready_queue_ordering.branch_yield_score(-7) == -7
    assert frontier_ready_queue_ordering.branch_yield_score(12.4) == 12
    assert frontier_ready_queue_ordering.branch_yield_score(12.6) == 13
    assert frontier_ready_queue_ordering.branch_yield_score(2_147_483_648) == 2_147_483_647
    assert frontier_ready_queue_ordering.branch_yield_score(-2_147_483_649) == -2_147_483_648


def test_ready_queue_branch_yield_score_treats_invalid_inputs_as_zero() -> None:
    assert frontier_ready_queue_ordering.branch_yield_score(None) == 0
    assert frontier_ready_queue_ordering.branch_yield_score(True) == 0
    assert frontier_ready_queue_ordering.branch_yield_score(False) == 0
    assert frontier_ready_queue_ordering.branch_yield_score("12") == 0
    assert frontier_ready_queue_ordering.branch_yield_score(float("nan")) == 0
    assert frontier_ready_queue_ordering.branch_yield_score(float("inf")) == 0
