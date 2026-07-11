from __future__ import annotations

from webarchiver.application import frontier_run_payloads
from webarchiver.application.frontier_types import RuntimeFrontierItem
from webarchiver.application.script_execution_types import ScriptExecutionResult
from webarchiver.db.models import ApexDomain, FullDomain, Url
from webarchiver.scheduler.frontier_strategy import DEFAULT_FRONTIER_STRATEGY
from webarchiver.scheduler.path_heuristics import PathHeuristicHints


def test_script_execution_payload_preserves_run_next_evidence_fields() -> None:
    item = _runtime_item()
    result = ScriptExecutionResult(
        script_path="/tmp/script.py",
        capture_id=55,
        capture_kind="get",
        script_id=6,
        result={
            "discovered_preview": ["https://example.com/next"],
            "structured_fields": {"title": "Example"},
            "page_topic_score": 85,
        },
    )

    payload = frontier_run_payloads.script_execution_payload(
        result,
        item=item,
        queue_report={"profile": "runtime-frontier-queue-selection-v1"},
        execution_latency_ms=12,
        strategy=DEFAULT_FRONTIER_STRATEGY,
    )

    assert payload["profile"] == frontier_run_payloads.RUN_NEXT_PROFILE
    assert payload["source"] == frontier_run_payloads.RUN_NEXT_SOURCE
    assert payload["default_run_next_source"] == frontier_run_payloads.RUN_NEXT_SOURCE
    assert payload["status"] == "captured"
    assert payload["discovered_count"] == 1
    assert payload["saved_information_summary"]["structured_field_count"] == 1
    assert payload["page_topic_score"] == 85
    assert payload["rendering_policy_evidence"]["should_render"] is False


def test_trial_script_execution_payload_namespaces_capture_id() -> None:
    result = ScriptExecutionResult(
        script_path="/tmp/script.py",
        capture_id=55,
        capture_kind="get",
        script_id=6,
        result={},
        is_trial=True,
        trial_run_id=9,
    )

    payload = frontier_run_payloads.script_execution_payload(
        result,
        item=_runtime_item(),
        queue_report={"profile": "runtime-frontier-queue-selection-v1"},
        execution_latency_ms=12,
        strategy=DEFAULT_FRONTIER_STRATEGY,
    )

    assert payload["status"] == "trial_captured"
    assert payload["trial_capture_id"] == 55
    assert payload["trial_run_id"] == 9
    assert "capture_id" not in payload


def test_execution_latency_ms_is_never_negative() -> None:
    assert frontier_run_payloads.execution_latency_ms(started_at=10.0, finished_at=10.1234) == 123
    assert frontier_run_payloads.execution_latency_ms(started_at=10.0, finished_at=9.0) == 0


def test_runtime_failure_payload_uses_low_cardinality_failure_fields() -> None:
    item = _runtime_item()
    payload = frontier_run_payloads.runtime_failure_payload(
        RuntimeError("database refused https://example.com/private"),
        item=item,
        strategy=DEFAULT_FRONTIER_STRATEGY,
    )

    assert payload["status"] == "failed"
    assert payload["error_kind"] == "runtime_error"
    assert payload["reason"] == "runtime_execution_failed"
    assert payload["next_action"] == "inspect_logs"
    assert "error" not in payload


def _runtime_item() -> RuntimeFrontierItem:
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
        topic_hit_score=70,
        topic_uncertainty_score=20,
    )
