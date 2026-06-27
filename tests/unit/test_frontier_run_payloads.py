from __future__ import annotations

from datetime import UTC, datetime

from webarchiver.application import frontier_run_payloads
from webarchiver.application.frontier_types import RuntimeFrontierItem
from webarchiver.application.script_execution_types import ScriptExecutionResult
from webarchiver.db.models import ApexDomain, FrontierAttempt, FullDomain, TopicFrontierState, Url
from webarchiver.scheduler.frontier_strategy import DEFAULT_FRONTIER_STRATEGY
from webarchiver.scheduler.path_heuristics import PathHeuristicHints


def test_script_execution_payload_preserves_run_next_evidence_fields() -> None:
    item = _runtime_item()
    attempt = FrontierAttempt(id=5, url_id=item.url.id, status="selected")
    result = ScriptExecutionResult(
        script_path="/tmp/script.py",
        capture_id=55,
        capture_kind="get",
        script_id=6,
        result={
            "discovered_preview": ["https://example.com/next"],
            "structured_fields": {"title": "Example"},
        },
    )

    payload = frontier_run_payloads.script_execution_payload(
        result,
        item=item,
        attempt=attempt,
        queue_report={"profile": "runtime-frontier-queue-selection-v1"},
        execution_latency_ms=12,
        strategy=DEFAULT_FRONTIER_STRATEGY,
    )
    frontier_run_payloads.attach_decision_audit(
        payload,
        projected=[item],
        selected=item,
        status="captured",
        reason="selected",
        strategy=DEFAULT_FRONTIER_STRATEGY,
        strategy_audit_json=frontier_run_payloads.strategy_audit_json(
            DEFAULT_FRONTIER_STRATEGY,
            source="default",
        ),
    )

    assert payload["profile"] == frontier_run_payloads.RUN_NEXT_PROFILE
    assert payload["source"] == frontier_run_payloads.RUN_NEXT_SOURCE
    assert payload["default_run_next_source"] == frontier_run_payloads.RUN_NEXT_SOURCE
    assert payload["frontier_attempt_id"] == 5
    assert payload["discovered_count"] == 1
    assert payload["saved_information_summary"]["structured_field_count"] == 1
    assert payload["robots_policy_evidence"] == {"status": "allowed"}
    assert payload["rendering_policy_evidence"]["should_render"] is False
    assert payload["frontier_decision_audit"]["decision_kind"] == frontier_run_payloads.RUN_NEXT_DECISION_KIND
    assert payload["frontier_decision_audit"]["selected_url_id"] == item.url.id


def test_execution_latency_ms_is_never_negative() -> None:
    assert frontier_run_payloads.execution_latency_ms(started_at=10.0, finished_at=10.1234) == 123
    assert frontier_run_payloads.execution_latency_ms(started_at=10.0, finished_at=9.0) == 0


def test_runtime_failure_payload_uses_low_cardinality_failure_fields() -> None:
    item = _runtime_item()
    payload = frontier_run_payloads.runtime_failure_payload(
        RuntimeError("database refused https://example.com/private"),
        item=item,
        attempt=FrontierAttempt(id=8, url_id=item.url.id, status="selected"),
        strategy=DEFAULT_FRONTIER_STRATEGY,
    )

    assert payload["status"] == "failed"
    assert payload["error_kind"] == "runtime_error"
    assert payload["reason"] == "runtime_execution_failed"
    assert payload["next_action"] == "inspect_logs"
    assert "error" not in payload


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
    return RuntimeFrontierItem(
        frontier_id=1,
        url=url,
        full_domain=FullDomain(id=1, apex_domain_id=1, subdomain=None),
        apex_domain=ApexDomain(id=1, apex_hostname="example.com", status="active"),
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
        frontier_state=TopicFrontierState(id=3, url_id=1, crawl_status="queued", discovered_at=now),
        robots_policy_evidence={"status": "allowed"},
    )
