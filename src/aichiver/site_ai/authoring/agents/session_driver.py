"""Deterministic validation loop for one autonomous authoring session."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from aichiver.site_ai.authoring.agents.failures import (
    AutonomousSessionDeadlineExceeded,
)
from aichiver.site_ai.authoring.agents.budget import (
    site_ai_generation_time_only_enabled,
)
from aichiver.site_ai.authoring.agents.terminal import (
    ControlEnvelope,
)
from aichiver.site_ai.authoring.agents.supervisor import (
    AuthoringSessionState,
    SiteAiAgentSupervisor,
)

SubmitValidator = Callable[[Path, ControlEnvelope], dict[str, object]]


@dataclass(frozen=True, slots=True)
class SessionOutcome:
    envelope: ControlEnvelope
    state: AuthoringSessionState
    validation_report: dict[str, object] | None = None
    decision: str = "submitted"


def _positive_timeout(value: float | None, *, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number greater than zero")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number greater than zero") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise ValueError(f"{name} must be a finite number greater than zero")
    return parsed


def _state_summary(state: AuthoringSessionState) -> dict[str, object]:
    return {
        "target_package_id": state.target_package_id,
        "candidate_workspace": str(state.candidate_workspace),
        "status": state.status.value,
    }


def _finalize_session(
    supervisor: SiteAiAgentSupervisor,
    outcome: SessionOutcome,
) -> SessionOutcome:
    supervisor.run.write_output(
        "decision.json",
        json.dumps(
            outcome.envelope.model_dump(mode="json", exclude_none=True),
            ensure_ascii=False,
            indent=2,
        ),
    )
    supervisor.run.write_output(
        "final.json",
        json.dumps(
            {
                "decision": outcome.decision,
                "state": _state_summary(outcome.state),
                "validation_report": outcome.validation_report,
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    return outcome


def _bounded_validation_payload(exc: Exception) -> dict[str, object]:
    """Expose only one bounded, current validation result to the next turn."""

    report = getattr(exc, "report", None)
    raw_issues = (
        report.get("issues")
        if isinstance(report, Mapping)
        else getattr(exc, "issues", None)
    )
    issues: list[object]
    if isinstance(raw_issues, (list, tuple)):
        issues = list(raw_issues[:32])
    else:
        issues = [
            {
                "code": "candidate_validation_failed",
                "message": str(exc)[:500],
            }
        ]

    bounded: list[object] = []
    for issue in issues:
        if isinstance(issue, Mapping):
            bounded.append(
                {
                    str(key): (str(value)[:500] if isinstance(value, str) else value)
                    for key, value in issue.items()
                    if str(key) in {"code", "message", "path", "phase"}
                }
            )
        else:
            bounded.append(str(issue)[:500])
    return {
        "status": "failed",
        "error_kind": type(exc).__name__,
        "issues": bounded,
    }


def _validation_retry_prompt(exc: Exception) -> str:
    return (
        "The host independently rejected the current candidate. Continue the same authoring session in the writable candidate directory. "
        "Use ordinary file, shell, SQL, packfile, and network tools only as needed to repair the reported cause. "
        "Preserve proven work and never weaken validation, skip required work, or falsely mark partial work complete. "
        "Return action=submit only when the complete candidate is ready for another host validation; return action=refuse if a reliable repair is impossible. "
        "Current bounded validation report: "
        + json.dumps(
            _bounded_validation_payload(exc),
            ensure_ascii=False,
            separators=(",", ":"),
        )
    )


def _persist_validation_failure(
    supervisor: SiteAiAgentSupervisor,
    exc: Exception,
) -> None:
    payload = _bounded_validation_payload(exc)
    supervisor.run.write_output(
        "validation-failure.json",
        json.dumps(payload, ensure_ascii=False, indent=2),
    )
    supervisor.run.append_supervisor_event(
        {
            "event": "validation_failed",
            "ts": datetime.now(UTC).isoformat(),
            "error_kind": type(exc).__name__,
            "issue_count": len(payload.get("issues", [])),
        }
    )


def drive_autonomous_session(
    supervisor: SiteAiAgentSupervisor,
    *,
    prompt: str,
    context: Mapping[str, object] | None = None,
    validate_submit: SubmitValidator | None = None,
    session_timeout_seconds: float | None = None,
    initial_resume: bool = False,
    _clock: Callable[[], float] = time.monotonic,
) -> SessionOutcome:
    """Drive one resumable build conversation through deterministic validation."""

    if type(initial_resume) is not bool:
        raise TypeError("initial_resume must be a boolean")

    timeout = _positive_timeout(
        session_timeout_seconds,
        name="session_timeout_seconds",
    )
    try:
        time_only = site_ai_generation_time_only_enabled()
    except ValueError as exc:
        raise ValueError("unsupported site-AI generation budget profile") from exc
    started = _clock()
    deadline = None if time_only or timeout is None else started + timeout
    stage = "grant"
    deadline_event_written = False
    logical_turn_count = 0

    def budget(
        stop_reason: str,
        *,
        exceeded: bool = False,
    ) -> dict[str, object]:
        now = _clock()
        remaining = max(0.0, deadline - now) if deadline is not None else None
        return {
            "profile": (
                "aichiver-autonomous-turn-time-budget-v1"
                if time_only
                else "aichiver-autonomous-session-budget-v2"
            ),
            "configured": timeout is not None,
            "timeout_seconds": timeout,
            "elapsed_seconds": round(max(0.0, now - started), 6),
            "remaining_seconds": round(remaining, 6) if remaining is not None else None,
            "deadline_exceeded": exceeded,
            "stop_reason": stop_reason,
            "stage": stage,
            "logical_turn_count": logical_turn_count,
            "deadline_scope": (
                "codex_agent_turn" if time_only else "autonomous_session"
            ),
            "turn_timeout_uses_remaining_budget": timeout is not None and not time_only,
            "validation_revision_gets_fresh_deadline": time_only,
            "validation_uses_current_session": True,
        }

    def deadline_error(
        cause: Exception | None = None,
        *,
        preserve_cause: bool = False,
    ) -> None:
        nonlocal deadline_event_written
        metrics = budget("deadline_exceeded", exceeded=True)
        supervisor._set_autonomous_session_budget(metrics)
        supervisor._record_generation_failure(
            phase=(
                "provider_turn"
                if stage in {"build_initial", "build_resume"}
                else (
                    "submit_validation"
                    if stage == "submit_validation"
                    else "post_generation"
                )
            ),
            action="timeout",
        )
        if not deadline_event_written:
            supervisor.run.append_supervisor_event(
                {
                    "event": "autonomous_session_deadline_exceeded",
                    "ts": datetime.now(UTC).isoformat(),
                    **metrics,
                }
            )
            deadline_event_written = True
        if preserve_cause and cause is not None:
            raise cause
        error = AutonomousSessionDeadlineExceeded(metrics)
        if cause is None:
            raise error
        raise error from cause

    def remaining_timeout() -> float | None:
        metrics = budget("in_progress")
        supervisor._set_autonomous_session_budget(metrics)
        if time_only:
            return timeout
        remaining = metrics["remaining_seconds"]
        if deadline is not None and (
            not isinstance(remaining, (int, float)) or float(remaining) <= 0
        ):
            deadline_error()
        return float(remaining) if isinstance(remaining, (int, float)) else None

    supervisor._set_autonomous_session_budget(budget("in_progress"))
    supervisor.run.append_supervisor_event(
        {
            "event": "autonomous_session_budget_start",
            "ts": datetime.now(UTC).isoformat(),
            "configured": timeout is not None,
            "timeout_seconds": timeout,
        }
    )
    state = supervisor.state
    next_prompt = prompt
    resume = initial_resume
    validation_revision = bool(
        isinstance(context, Mapping) and "validation_summary" in context
    )
    try:
        while True:
            logical_turn_count += 1
            if time_only:
                deadline = _clock() + timeout if timeout is not None else None
            stage = "build_resume" if resume else "build_initial"
            try:
                envelope = supervisor.build(
                    prompt=next_prompt,
                    context=(
                        context
                        if not resume
                        else (
                            {"validation_summary": {}}
                            if validation_revision
                            else None
                        )
                    ),
                    resume=resume,
                    timeout_seconds=remaining_timeout(),
                    deadline_monotonic=deadline,
                )
            except Exception as exc:
                if deadline is not None and _clock() >= deadline:
                    deadline_error(exc)
                raise
            stage = "submit_validation"
            remaining_timeout()
            if envelope.action == "refuse":
                stage = "refuse"
                refused = supervisor.refuse(envelope.reason)
                outcome = _finalize_session(
                    supervisor,
                    SessionOutcome(
                        envelope=envelope,
                        state=refused,
                        decision="refused",
                    ),
                )
                supervisor._set_autonomous_session_budget(budget("refused"))
                return outcome
            report = None
            if validate_submit is not None:
                try:
                    report = validate_submit(state.candidate_workspace, envelope)
                except Exception as exc:
                    _persist_validation_failure(supervisor, exc)
                    if not time_only and deadline is not None and _clock() >= deadline:
                        deadline_error(exc)
                    next_prompt = _validation_retry_prompt(exc)
                    validation_revision = True
                    resume = True
                    supervisor._clear_submit_validation_failure()
                    continue
                supervisor.run.write_output(
                    "validation.json",
                    json.dumps(report, ensure_ascii=False, indent=2),
                )
            stage = "submit"
            remaining_timeout()
            submitted = supervisor.submit()
            outcome = _finalize_session(
                supervisor,
                SessionOutcome(
                    envelope=envelope,
                    state=submitted,
                    validation_report=report,
                ),
            )
            supervisor._set_autonomous_session_budget(budget("submitted"))
            return outcome
    except AutonomousSessionDeadlineExceeded:
        supervisor.fail("autonomous_session_deadline_exceeded")
        raise
    except Exception:
        if supervisor.autonomous_session_budget.get("deadline_exceeded") is not True:
            supervisor._set_autonomous_session_budget(budget("error"))
            if stage == "submit_validation":
                supervisor._record_generation_failure(
                    phase="submit_validation",
                    action="host_integrity_error",
                )
            elif stage in {"submit", "refuse"}:
                supervisor._record_generation_failure(
                    phase="post_generation",
                    action="host_integrity_error",
                )
        supervisor.fail("autonomous_session_failed")
        raise
