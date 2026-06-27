from __future__ import annotations

from typing import Any

from webarchiver.application import frontier_capture_result_evidence
from webarchiver.application import frontier_decision_audit
from webarchiver.application.failure_payloads import exception_error_kind, failure_payload, normalize_token
from webarchiver.application import frontier_run_policy_evidence
from webarchiver.application.frontier_types import RuntimeFrontierItem
from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.db.models import FrontierAttempt

RUN_NEXT_PROFILE = "runtime-frontier-queue-run-next-v1"
RUN_NEXT_SOURCE = "runtime_frontier_queue"
RUN_NEXT_DECISION_KIND = "runtime_queue_run_next"
RUN_NEXT_LIMITATIONS = ["process_local_frontier_queue"]


def trial_execution_error_payload(
    exc: TrialExecutionError,
    *,
    item: RuntimeFrontierItem,
    attempt: FrontierAttempt,
    strategy: Any,
) -> dict[str, object]:
    payload = failure_payload(
        status="trial_failed",
        error_kind=exc.error_kind,
        reason=exc.reason,
        next_action="review_package",
        extras={
            "profile": RUN_NEXT_PROFILE,
            "source": RUN_NEXT_SOURCE,
            "package_id": exc.package_id,
            "trial_run_id": exc.trial_run_id,
            "frontier_attempt_id": attempt.id,
            "limitations": list(RUN_NEXT_LIMITATIONS),
        },
    )
    return enrich_run_next_payload(
        payload,
        item=item,
        strategy=strategy,
    )


def runtime_failure_payload(
    exc: Exception,
    *,
    item: RuntimeFrontierItem,
    attempt: FrontierAttempt,
    strategy: Any,
) -> dict[str, object]:
    payload = failure_payload(
        status="failed",
        error_kind=exception_error_kind(exc),
        reason="runtime_execution_failed",
        next_action="inspect_logs",
        extras={
            "profile": RUN_NEXT_PROFILE,
            "source": RUN_NEXT_SOURCE,
            "frontier_attempt_id": attempt.id,
            "limitations": list(RUN_NEXT_LIMITATIONS),
        },
    )
    return enrich_run_next_payload(
        payload,
        item=item,
        strategy=strategy,
    )


def trial_blocked_payload(
    result: TrialBlockedResult,
    *,
    item: RuntimeFrontierItem,
    attempt: FrontierAttempt,
    queue_report: dict[str, object],
    strategy: Any,
) -> dict[str, object]:
    payload = failure_payload(
        status="blocked_trial_quota",
        error_kind="quota_exhausted",
        reason=result.reason,
        next_action="retry_later",
        extras={
            "profile": RUN_NEXT_PROFILE,
            "source": RUN_NEXT_SOURCE,
            "package_id": result.package_id,
            "trial_run_id": result.trial_run_id,
            "frontier_attempt_id": attempt.id,
            "runtime_frontier_queue": queue_report,
            "limitations": list(RUN_NEXT_LIMITATIONS),
        },
    )
    return enrich_run_next_payload(
        payload,
        item=item,
        strategy=strategy,
    )


def trial_captured_payload(
    result: TrialCapturedResult,
    *,
    item: RuntimeFrontierItem,
    attempt: FrontierAttempt,
    queue_report: dict[str, object],
    strategy: Any,
) -> dict[str, object]:
    return enrich_run_next_payload(
        {
            "profile": RUN_NEXT_PROFILE,
            "source": RUN_NEXT_SOURCE,
            "status": result.status,
            "package_id": result.package_id,
            "trial_run_id": result.trial_run_id,
            "frontier_attempt_id": attempt.id,
            "runtime_frontier_queue": queue_report,
            "limitations": list(RUN_NEXT_LIMITATIONS),
        },
        item=item,
        strategy=strategy,
    )


def script_execution_payload(
    result: ScriptExecutionResult,
    *,
    item: RuntimeFrontierItem,
    attempt: FrontierAttempt,
    queue_report: dict[str, object],
    execution_latency_ms: int,
    strategy: Any,
) -> dict[str, object]:
    status = "trial_captured" if result.is_trial else "captured"
    payload: dict[str, object] = {
        "profile": RUN_NEXT_PROFILE,
        "source": RUN_NEXT_SOURCE,
        "status": status,
        "capture_id": result.capture_id,
        "capture_kind": result.capture_kind,
        "script_id": result.script_id,
        "script_path": result.script_path,
        "frontier_attempt_id": attempt.id,
        "execution_latency_ms": execution_latency_ms,
        "runtime_frontier_queue": queue_report,
        "limitations": list(RUN_NEXT_LIMITATIONS),
    }
    if result.trial_run_id is not None:
        payload["trial_run_id"] = result.trial_run_id
    payload.update(frontier_capture_result_evidence.capture_result_evidence(result.result))
    return enrich_run_next_payload(payload, item=item, strategy=strategy)


def enrich_run_next_payload(
    payload: dict[str, object],
    *,
    item: RuntimeFrontierItem,
    strategy: Any,
) -> dict[str, object]:
    with_source = frontier_run_policy_evidence.with_default_run_next_source(
        payload=payload,
        source=RUN_NEXT_SOURCE,
    )
    return frontier_run_policy_evidence.with_run_policy_evidence(
        payload=with_source,
        item=item,
        strategy=strategy,
    )


def attach_decision_audit(
    payload: dict[str, object],
    *,
    projected: list[RuntimeFrontierItem],
    selected: RuntimeFrontierItem | None,
    status: str,
    reason: str | None,
    strategy: Any,
    strategy_audit_json: dict[str, object],
) -> None:
    audit_reason = normalize_token(reason, default="operation_failed") if status in {"failed", "trial_failed", "blocked"} else reason
    payload["frontier_decision_audit"] = frontier_decision_audit.decision_audit_payload(
        decision_kind=RUN_NEXT_DECISION_KIND,
        projected=projected,
        selected=selected,
        status=status,
        reason=audit_reason,
        result=payload,
        strategy=strategy,
        strategy_audit_json=strategy_audit_json,
    )


def strategy_audit_json(strategy: Any, *, source: str, durable: bool = False) -> dict[str, object]:
    payload = strategy.to_audit_json()
    payload["runtime_resolution"] = {"source": source, "durable": durable}
    return payload


def execution_latency_ms(*, started_at: float, finished_at: float) -> int:
    return max(0, round((finished_at - started_at) * 1000))


__all__ = [
    "RUN_NEXT_DECISION_KIND",
    "RUN_NEXT_LIMITATIONS",
    "RUN_NEXT_PROFILE",
    "RUN_NEXT_SOURCE",
    "attach_decision_audit",
    "enrich_run_next_payload",
    "execution_latency_ms",
    "runtime_failure_payload",
    "script_execution_payload",
    "strategy_audit_json",
    "trial_blocked_payload",
    "trial_captured_payload",
    "trial_execution_error_payload",
]
