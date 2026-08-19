"""Host-owned completion payloads and aggregate generation metrics."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

import aichiver.site_ai.authoring.tools.broker as authoring_broker
from aichiver.site_ai.authoring.agents.failures import (
    generation_failure_projection_payload,
)
from aichiver.site_ai.authoring.agents.run import AgentRun
from aichiver.site_ai.authoring.agents.supervisor import SiteAiAgentSupervisor
from aichiver.site_ai.authoring.audit import project_sealed_authoring_audit
from aichiver.site_ai.authoring.generation.prompts import PROMPT_PROFILE
from aichiver.site_ai.authoring.visibility.aggregate import (
    merge_model_visibility_audits,
)

from .constraints import PackageOperation
from .errors import AgentWorkflowAdapterError


class GenerationMetricsRecorder:
    """Own workflow-level metrics snapshots and opaque failure evidence."""

    def __init__(self, *, run_root: Path, repo_root: Path) -> None:
        self._run_root = run_root
        self._repo_root = repo_root
        self.last: dict[str, object] | None = None
        self.history: list[dict[str, object]] = []
        self.__failure_history: list[object | None] = []

    def begin_invocation(self) -> None:
        self.last = None

    def failure_projection(self, invocation_index: int) -> dict[str, str] | None:
        if (
            type(invocation_index) is not int
            or invocation_index <= 0
            or invocation_index > len(self.__failure_history)
        ):
            return None
        return generation_failure_projection_payload(
            self.__failure_history[invocation_index - 1]
        )

    def record(
        self,
        raw_metrics: object,
        *,
        broker: authoring_broker.AuthoringToolBroker,
        run_id: str,
        expected_limit: int,
        preserve_error: bool,
        usage_binding: str | None = None,
        invocation_index: int = 1,
        generation_failure: Mapping[str, str] | None = None,
        generation_failure_seal: object | None = None,
    ) -> None:
        if usage_binding is None:
            usage_binding = run_id
        try:
            metrics = dict(raw_metrics) if isinstance(raw_metrics, Mapping) else {}
        except BaseException:
            metrics = {}
        try:
            usage = broker.usage_snapshot()
        except BaseException:
            usage = {
                "profile": "unavailable",
                "usage_binding": usage_binding,
                "state": "unavailable",
                "limit": expected_limit,
            }
        try:
            audit = broker.audit_snapshot()
        except BaseException:
            audit = {
                "profile": "unavailable",
                "usage_binding": usage_binding,
                "state": "unavailable",
                "events": [],
            }
        projection = project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=usage_binding,
            expected_limit=expected_limit,
        )
        if projection is None:
            projected_usage: dict[str, object] = {
                "profile": "unavailable",
                "usage_binding": usage_binding,
                "state": "unavailable",
                "limit": expected_limit,
            }
            projected_audit: dict[str, object] = {
                "profile": "unavailable",
                "usage_binding": usage_binding,
                "state": "unavailable",
                "events": [],
            }
        else:
            raw_projected_usage = projection.get("usage")
            raw_projected_audit = projection.get("audit")
            if (
                type(raw_projected_usage) is not dict
                or type(raw_projected_audit) is not dict
            ):
                raise AgentWorkflowAdapterError(
                    "authoring audit projector returned an invalid projection"
                )
            projected_usage = raw_projected_usage
            projected_audit = raw_projected_audit
        raw_codex_turns = metrics.get("turn_count")
        codex_turns = (
            raw_codex_turns
            if type(raw_codex_turns) is int and raw_codex_turns >= 0
            else 0
        )
        metrics.update(
            {
                "run_id": run_id,
                "conversation_id": run_id,
                "generation_invocation_id": usage_binding,
                "generation_invocation_index": invocation_index,
                "generation_invocations": 1,
                "codex_turns": codex_turns,
                "authoring_tool_usage": projected_usage,
                "authoring_tool_audit": projected_audit,
            }
        )
        if generation_failure is None:
            metrics.pop("generation_failure", None)
        else:
            metrics["generation_failure"] = dict(generation_failure)

        while len(self.__failure_history) < invocation_index - 1:
            self.__failure_history.append(None)
        if len(self.__failure_history) == invocation_index - 1:
            self.__failure_history.append(generation_failure_seal)
        else:
            self.__failure_history[invocation_index - 1] = None

        self.last = deepcopy(metrics)
        self.history.append(deepcopy(metrics))
        audit_persisted = False
        if projection is not None:
            try:
                AgentRun(
                    self._run_root,
                    run_id,
                    repo_root=self._repo_root,
                ).append_supervisor_event(
                    {"event": "authoring_tool_audit", **projected_audit}
                )
                audit_persisted = True
            except BaseException:
                audit_persisted = False
        if (projection is None or not audit_persisted) and not preserve_error:
            raise AgentWorkflowAdapterError(
                "generation authoring tool audit is unavailable"
            )


def complete_agent_generation_result(
    *,
    supervisor: SiteAiAgentSupervisor,
    outcome: Any,
    provider_name: str,
    operation: PackageOperation,
    reference_snapshot: Mapping[str, object],
) -> dict[str, object]:
    lease = outcome.lease
    if outcome.envelope.action == "refuse":
        result: dict[str, object] = {
            "status": "refused",
            "target_package_id": lease.target_package_id,
            "operation": operation,
            "reason": outcome.envelope.reason,
            "candidate_discarded": not Path(lease.draft_root).exists(),
            "agent": agent_metrics(provider_name, supervisor),
        }
    else:
        result = {
            "status": "candidate_ready",
            "target_package_id": lease.target_package_id,
            "operation": operation,
            "candidate_dir": lease.draft_root,
            "validation": outcome.validation_report,
            "agent": agent_metrics(provider_name, supervisor),
        }
    if reference_snapshot:
        result["reference_snapshot"] = dict(reference_snapshot)
    return result


def reference_snapshot_summary(
    validation: object,
) -> dict[str, object]:
    if not isinstance(validation, Mapping):
        return {}
    return {
        key: validation[key]
        for key in (
            "status",
            "profile",
            "file_count",
            "content_file_count",
            "sha256",
            "manifest_sha256",
        )
        if key in validation
    }


def agent_metrics(
    provider: str,
    supervisor: SiteAiAgentSupervisor,
) -> dict[str, object]:
    normalized = [dict(turn) for turn in supervisor.turn_metrics]
    usage: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    tool_errors: Counter[str] = Counter()
    events: Counter[str] = Counter()
    visibility: list[dict[str, object]] = []
    stream_budgets: list[dict[str, object]] = []
    for turn in normalized:
        for source, counter in (
            (turn.get("usage"), usage),
            (turn.get("tool_name_counts"), tools),
            (turn.get("tool_error_name_counts"), tool_errors),
            (turn.get("event_type_counts"), events),
        ):
            if isinstance(source, Mapping):
                for key, value in source.items():
                    if isinstance(value, int) and not isinstance(value, bool):
                        counter[str(key)] += value
        if isinstance(turn.get("model_visible_leakage_audit"), dict):
            visibility.append(turn["model_visible_leakage_audit"])
        if isinstance(turn.get("stream_budget"), dict):
            stream_budgets.append(turn["stream_budget"])
    budget_exhausted = any(
        item.get("exhausted") is True for item in stream_budgets
    ) or any(turn.get("budget_exhausted") is True for turn in normalized)
    raw_session_budget = getattr(
        supervisor,
        "autonomous_session_budget",
        {},
    )
    session_budget = (
        dict(raw_session_budget) if isinstance(raw_session_budget, Mapping) else {}
    )
    deadline_exceeded = session_budget.get("deadline_exceeded") is True
    inconclusive = (
        deadline_exceeded
        or budget_exhausted
        or any(turn.get("inconclusive") is True for turn in normalized)
    )
    quality_failure = any(turn.get("quality_failure") is True for turn in normalized)
    provider_stall = any(turn.get("provider_stall") is True for turn in normalized)
    timed_out = deadline_exceeded or any(
        turn.get("timed_out") is True for turn in normalized
    )
    return {
        "profile": "aichiver-site-ai-agent-metrics-v3",
        "prompt_profile": PROMPT_PROFILE,
        "run_id": supervisor.run.run_id,
        "provider": provider,
        "budget_exhausted": budget_exhausted,
        "inconclusive": inconclusive,
        "quality_failure": quality_failure,
        "provider_stall": provider_stall,
        "timed_out": timed_out,
        "deadline_exceeded": deadline_exceeded,
        "autonomous_session_budget": session_budget,
        "stop_reason": session_budget.get("stop_reason"),
        "stage": session_budget.get("stage"),
        "timeout_seconds": session_budget.get("timeout_seconds"),
        "model_invoked": any(_turn_shows_model_invocation(turn) for turn in normalized),
        "usage_accounting_complete": all(
            turn.get("usage_accounting_complete") is not False for turn in normalized
        ),
        "turn_count": len(normalized),
        "prompt_chars": sum(int(turn.get("prompt_chars") or 0) for turn in normalized),
        "elapsed_seconds": sum(
            float(turn.get("elapsed_seconds") or 0.0) for turn in normalized
        ),
        "event_type_counts": dict(sorted(events.items())),
        "tool_call_count": sum(
            int(turn.get("tool_call_count") or 0) for turn in normalized
        ),
        "tool_name_counts": dict(sorted(tools.items())),
        "tool_error_name_counts": dict(sorted(tool_errors.items())),
        "model_visible_leakage_audit": merge_model_visibility_audits(*visibility),
        "usage": {
            **{key: int(usage[key]) for key in sorted(usage) if key != "total_tokens"},
            "total_tokens": int(usage["input_tokens"] + usage["output_tokens"]),
        },
        "turns": normalized,
    }


def _turn_shows_model_invocation(turn: Mapping[str, object]) -> bool:
    if (
        turn.get("model_invoked") is True
        or int(turn.get("final_message_bytes") or 0) > 0
    ):
        return True
    usage = turn.get("usage")
    if isinstance(usage, Mapping) and (
        int(usage.get("input_tokens") or 0) > 0
        or int(usage.get("output_tokens") or 0) > 0
    ):
        return True
    event_types = turn.get("event_type_counts")
    return isinstance(event_types, Mapping) and (
        int(event_types.get("turn.started") or 0) > 0
        or int(event_types.get("turn.completed") or 0) > 0
    )


__all__ = [
    "GenerationMetricsRecorder",
    "agent_metrics",
    "complete_agent_generation_result",
    "reference_snapshot_summary",
]
