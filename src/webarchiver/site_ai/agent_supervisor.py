"""Host boundary for one autonomous site-package build conversation."""

from __future__ import annotations

import inspect
import json
import math
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable
from uuid import uuid4

from webarchiver.site_ai.agent_lease import (
    ControlEnvelope,
    FolderRequest,
    Lease,
    LeaseState,
    control_envelope_schema,
)
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.mcp_runtime import (
    BROKER_SOCKET_ENV,
    BROKER_TOKEN_ENV,
)
from webarchiver.site_ai.package_asset_lock import AuthoringProcessHandoff
from webarchiver.site_ai.path_safety import path_is_under
from webarchiver.site_ai.tool_catalog import autonomous_tool_prompt_hint


class TargetValidationError(RuntimeError):
    """The host refused the requested isolated target."""


class SupervisorStateError(RuntimeError):
    pass


class AutonomousSessionDeadlineExceeded(SupervisorStateError):
    """The shared model-session wall budget was exhausted."""

    def __init__(self, metrics: Mapping[str, object]) -> None:
        self.metrics = dict(metrics)
        super().__init__(
            "autonomous session wall deadline exceeded "
            f"after {float(metrics.get('timeout_seconds') or 0):g}s during "
            f"{metrics.get('stage') or 'unknown'}"
        )


@dataclass(frozen=True, slots=True)
class AgentTurnResult:
    envelope: ControlEnvelope
    session_id: str | None = None
    metrics: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    folder_key: str
    source_dir: Path | None
    target_package_id: int


AgentTurn = Callable[..., AgentTurnResult]
TargetValidator = Callable[[FolderRequest], ResolvedTarget]
FinishValidator = Callable[[Lease, ControlEnvelope], dict[str, object]]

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


def _accepts_keyword(callable_object: object, name: str) -> bool:
    try:
        parameters = inspect.signature(callable_object).parameters.values()
    except (TypeError, ValueError):
        return True
    return any(
        parameter.name == name or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )


def _positive_int(value: object, *, name: str) -> int:
    if isinstance(value, bool):
        raise SupervisorStateError(f"{name} must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise SupervisorStateError(f"{name} must be a positive integer") from exc
    if parsed <= 0:
        raise SupervisorStateError(f"{name} must be a positive integer")
    return parsed


def _authoring_capability_env(values: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(values, Mapping):
        raise SupervisorStateError("authoring MCP capability must be a mapping")
    expected = {BROKER_SOCKET_ENV, BROKER_TOKEN_ENV}
    if set(values) != expected:
        raise SupervisorStateError("authoring MCP capability is incomplete")
    normalized = {str(name): str(value).strip() for name, value in values.items()}
    if any(not value or "\x00" in value for value in normalized.values()):
        raise SupervisorStateError("authoring MCP capability is malformed")
    return normalized


def _model_visible_leakage_failed(metrics: Mapping[str, object]) -> bool:
    audit = metrics.get("model_visible_leakage_audit")
    return isinstance(audit, Mapping) and audit.get("passed") is False


class SiteAiAgentSupervisor:
    """Own one host-selected draft and one resumable autonomous agent session."""

    def __init__(
        self,
        *,
        run: AgentRun,
        repo_root: str | Path,
        reference_root: str | Path | None = None,
        apex_domain_id: int,
        apex_hostname: str,
        authoring_mcp_env: Mapping[str, str],
        authoring_handoff: AuthoringProcessHandoff,
        agent_turn: AgentTurn,
        validate_target: TargetValidator,
        provider: str = "codex",
        model_workspace: str | Path | None = None,
        max_draft_bytes: int | None = None,
    ) -> None:
        self.run = run
        self.repo_root = Path(repo_root).expanduser().resolve(strict=True)
        self.reference_root = (
            Path(reference_root).expanduser().resolve(strict=True)
            if reference_root is not None
            else None
        )
        if path_is_under(self.run.root, self.repo_root):
            raise SupervisorStateError(
                f"site-ai run root must be outside repository root: {self.run.root}"
            )
        self.apex_domain_id = int(apex_domain_id)
        self.apex_hostname = str(apex_hostname)
        self._authoring_mcp_env = _authoring_capability_env(authoring_mcp_env)
        if not isinstance(authoring_handoff, AuthoringProcessHandoff):
            raise SupervisorStateError("authoring process handoff is required")
        self._authoring_handoff = authoring_handoff
        self.provider = str(provider)
        self.model_workspace = (
            Path(model_workspace).expanduser().resolve(strict=True)
            if model_workspace is not None
            else None
        )
        if self.model_workspace is not None and not self.model_workspace.is_dir():
            raise SupervisorStateError("model workspace is not a directory")
        self.max_draft_bytes = max_draft_bytes
        self._agent_turn = agent_turn
        self._validate_target = validate_target
        self._lease = self._restore_lease()
        self._session_id = self.run.load_session(self.provider)
        self._turn_metrics: list[dict[str, object]] = []
        self._autonomous_session_budget: dict[str, object] = {
            "profile": "webarchiver-autonomous-session-budget-v2",
            "configured": False,
            "timeout_seconds": None,
            "elapsed_seconds": 0.0,
            "remaining_seconds": None,
            "deadline_exceeded": False,
            "stop_reason": "not_started",
            "stage": "not_started",
            "validation_uses_current_session": True,
        }

    @property
    def lease(self) -> Lease | None:
        return self._lease

    @property
    def turn_metrics(self) -> tuple[dict[str, object], ...]:
        return tuple(self._turn_metrics)

    @property
    def autonomous_session_budget(self) -> dict[str, object]:
        return dict(self._autonomous_session_budget)

    def _set_autonomous_session_budget(self, metrics: Mapping[str, object]) -> None:
        self._autonomous_session_budget = dict(metrics)

    def grant(self, request: FolderRequest) -> Lease:
        if self._lease is not None and not self._lease.is_terminal:
            raise SupervisorStateError("an active lease already exists")
        target = self._validate_target(request)
        if target.target_package_id != request.target_package_id:
            raise TargetValidationError(
                "resolved package target differs from the frozen request"
            )
        if target.target_package_id != self._authoring_handoff.package_id:
            raise TargetValidationError(
                "authoring handoff package differs from the frozen request"
            )
        lease_id = uuid4().hex
        lease = Lease(
            lease_id=lease_id,
            run_id=self.run.run_id,
            apex_domain_id=self.apex_domain_id,
            apex_hostname=self.apex_hostname,
            folder_key=target.folder_key,
            draft_root="",
            target_package_id=target.target_package_id,
            agent_provider=self.provider,
        )
        draft = self.run.create_draft(
            target.folder_key,
            source_dir=target.source_dir,
        )
        try:
            self.run.assert_draft_within_limit(
                target.folder_key,
                self.max_draft_bytes,
            )
        except Exception:
            self.run.discard_draft(target.folder_key)
            raise
        lease.draft_root = str(draft)
        lease.transition(LeaseState.ACTIVE)
        self._lease = lease
        self._audit("grant", lease)
        return lease

    def build(
        self,
        *,
        prompt: str,
        context: Mapping[str, object] | None = None,
        resume: bool = False,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ) -> ControlEnvelope:
        lease = self._require_active("build")
        if resume and not self._session_id:
            raise SupervisorStateError(
                "autonomous continuation requires a persisted agent session"
            )
        if resume:
            handoff = (
                "AUTONOMOUS CONTINUATION: continue this session with its existing "
                "evidence and isolated draft. The complete webarchiver tool surface "
                "remains available."
            )
        else:
            draft_has_files = any(
                path.is_file() for path in Path(lease.draft_root).rglob("*")
            )
            has_revision_feedback = bool(
                context
                and (
                    context.get("validation_summary")
                    or context.get("review_instruction")
                )
            )
            handoff = (
                "AUTONOMOUS WORKSPACE: the CLI working directory is an isolated, "
                "non-draft root. A verified read-only clean-room production-source "
                "snapshot is available through the reference search/list/read MCP tools. "
                "Access the isolated draft only through the draft-relative MCP tools and "
                "do not seek either absolute path. "
                f"Author the complete candidate for package {lease.target_package_id}; "
                "the host has already selected and isolated its starting tree. "
                + autonomous_tool_prompt_hint(
                    self.provider,
                    revision=draft_has_files and has_revision_feedback,
                )
            )
        result = self._turn(
            cwd=self.model_workspace or Path(lease.draft_root),
            prompt=f"{handoff}\n\n{prompt}",
            resume=resume,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )
        self.run.assert_draft_within_limit(lease.folder_key, self.max_draft_bytes)
        return result.envelope

    def finish(self) -> Lease:
        lease = self._require_active("finish")
        lease.transition(LeaseState.FINISHED)
        self._audit("finish", lease)
        return lease

    def refuse(self, reason: str) -> Lease:
        lease = self._require_active("refuse")
        normalized_reason = str(reason or "").strip()
        if not normalized_reason:
            raise SupervisorStateError("refuse requires a non-empty reason")
        self.run.discard_draft(lease.folder_key)
        lease.transition(LeaseState.REFUSED)
        self._audit("refuse", lease, extra={"reason": normalized_reason[:1000]})
        return lease

    def fail_validation(self, reason: str) -> Lease:
        lease = self._require_active("fail_validation")
        lease.transition(LeaseState.REVOKED)
        self._audit("validation_failed", lease, extra={"reason": reason[:500]})
        return lease

    def approve(self) -> Lease:
        lease = self._lease
        if lease is None or lease.state is not LeaseState.FINISHED:
            raise SupervisorStateError("approve requires a finished lease")
        lease.transition(LeaseState.APPROVED)
        self._audit("approve", lease)
        return lease

    def discard(self) -> Lease:
        lease = self._lease
        if lease is None or lease.is_terminal:
            raise SupervisorStateError("discard requires a non-terminal lease")
        self.run.discard_draft(lease.folder_key)
        lease.transition(LeaseState.DISCARDED)
        self._audit("discard", lease)
        return lease

    def _mcp_env(self) -> dict[str, str]:
        return dict(self._authoring_mcp_env)

    def _turn(
        self,
        *,
        cwd: Path,
        prompt: str,
        resume: bool,
        timeout_seconds: float | None,
        deadline_monotonic: float | None,
    ) -> AgentTurnResult:
        turn_number = self.run.supervisor_turn_count() + 1
        self.run.write_input(f"prompt-{turn_number:02d}-build.md", prompt)
        resume_session = self._session_id if resume else None
        if not resume:
            self._session_id = None
            self.run.discard_session(self.provider)
        kwargs: dict[str, object] = {
            "phase": "build",
            "sandbox": "read-only",
            "cwd": cwd,
            "resume_session": resume_session,
            "prompt": prompt,
            "output_schema": control_envelope_schema(),
            "add_dirs": None,
            "mcp_env": self._mcp_env(),
            "authoring_handoff": self._authoring_handoff,
        }
        if timeout_seconds is not None and _accepts_keyword(self._agent_turn, "timeout"):
            kwargs["timeout"] = timeout_seconds
        if deadline_monotonic is not None and _accepts_keyword(
            self._agent_turn, "deadline_monotonic"
        ):
            kwargs["deadline_monotonic"] = deadline_monotonic
        if _accepts_keyword(self._agent_turn, "allow_incomplete_resume"):
            kwargs["allow_incomplete_resume"] = True
        try:
            result = self._agent_turn(**kwargs)
        except Exception as exc:
            raw_metrics = getattr(exc, "metrics", None)
            provider_metrics = (
                dict(raw_metrics) if isinstance(raw_metrics, Mapping) else {}
            )
            exhausted = provider_metrics.get("budget_exhausted") is True
            timed_out = (
                provider_metrics.get("timed_out") is True
                or isinstance(exc, TimeoutError)
            )
            leakage_failed = _model_visible_leakage_failed(provider_metrics)
            action = (
                "model_visible_leakage"
                if leakage_failed
                else "budget_exhausted"
                if exhausted
                else "timeout"
                if timed_out
                else "transport_error"
            )
            metrics = {
                "model_invoked": False,
                **provider_metrics,
                "turn": turn_number,
                "phase": "build",
                "action": action,
                "status": (
                    "inconclusive"
                    if exhausted and not leakage_failed
                    else "failed"
                ),
                "error_kind": type(exc).__name__,
                "error_message": str(exc)[:500],
            }
            self._record_turn(metrics, resumed=resume_session is not None)
            raise
        if result.envelope.action not in {"finish", "refuse"}:
            metrics = {
                "model_invoked": False,
                **dict(result.metrics),
                "turn": turn_number,
                "phase": "build",
                "action": "invalid_control_envelope",
                "status": "failed",
                "error_kind": "SupervisorStateError",
            }
            self._record_turn(metrics, resumed=resume_session is not None)
            raise SupervisorStateError(
                "autonomous build must return finish or refuse"
            )
        if result.session_id:
            self._session_id = result.session_id
            self.run.save_session(self.provider, result.session_id)
        metrics = {
            "turn": turn_number,
            "phase": "build",
            **dict(result.metrics),
            "action": result.envelope.action,
            "status": "ok",
        }
        self._record_turn(metrics, resumed=resume_session is not None)
        return result

    def _record_turn(self, metrics: dict[str, object], *, resumed: bool) -> None:
        self._turn_metrics.append(metrics)
        self.run.append_supervisor_event(
            {
                "event": "turn",
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run.run_id,
                "phase": "build",
                "sandbox": "read-only",
                "action": metrics.get("action"),
                "resumed": resumed,
                "metrics": metrics,
            }
        )

    def _require_active(self, action: str) -> Lease:
        if self._lease is None or self._lease.state is not LeaseState.ACTIVE:
            raise SupervisorStateError(f"{action} requires an active lease")
        return self._lease

    def _restore_lease(self) -> Lease | None:
        event = self.run.latest_lease_event()
        if not isinstance(event, dict):
            return None
        state = event.get("state")
        if state not in {LeaseState.ACTIVE.value, LeaseState.FINISHED.value}:
            return None
        folder_key = event.get("folder_key")
        lease_id = event.get("lease_id")
        if not isinstance(folder_key, str) or not isinstance(lease_id, str):
            return None
        lease = Lease(
            lease_id=lease_id,
            run_id=self.run.run_id,
            apex_domain_id=self.apex_domain_id,
            apex_hostname=self.apex_hostname,
            folder_key=folder_key,
            draft_root=str(self.run.draft_root(folder_key)),
            target_package_id=_positive_int(
                event.get("target_package_id"),
                name="restored target_package_id",
            ),
            agent_provider=self.provider,
        )
        lease.state = LeaseState(state)
        return lease

    def _audit(
        self,
        event: str,
        lease: Lease,
        *,
        extra: Mapping[str, object] | None = None,
    ) -> None:
        self.run.append_audit(
            {
                "event": event,
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run.run_id,
                "lease_id": lease.lease_id,
                "folder_key": lease.folder_key,
                "target_package_id": lease.target_package_id,
                "state": lease.state.value,
                "apex_hostname": lease.apex_hostname,
                "created_at": lease.created_at.isoformat(),
                "revoked_at": lease.revoked_at.isoformat() if lease.revoked_at else None,
                **dict(extra or {}),
            }
        )


@dataclass(frozen=True, slots=True)
class SessionOutcome:
    envelope: ControlEnvelope
    lease: Lease
    validation_report: dict[str, object] | None = None
    decision: str = "finished"


def _lease_summary(lease: Lease) -> dict[str, object]:
    return {
        "lease_id": lease.lease_id,
        "folder_key": lease.folder_key,
        "target_package_id": lease.target_package_id,
        "draft_root": lease.draft_root,
        "state": lease.state.value,
        "apex_hostname": lease.apex_hostname,
        "created_at": lease.created_at.isoformat(),
        "revoked_at": lease.revoked_at.isoformat() if lease.revoked_at else None,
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
                "lease": _lease_summary(outcome.lease),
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
                    str(key): (
                        str(value)[:500]
                        if isinstance(value, str)
                        else value
                    )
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
        "The host independently rejected the current candidate. Continue the same "
        "authoring session, inspect the bounded issues, and decide whether to edit and "
        "run validate_candidate again or stop with action=refuse. There is no fixed "
        "attempt count and no artifacts manifest to return. Validation report: "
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
        json.dumps(
            {
                **payload,
            },
            ensure_ascii=False,
            indent=2,
        ),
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
    target: FolderRequest,
    context: Mapping[str, object] | None = None,
    validate_finish: FinishValidator | None = None,
    session_timeout_seconds: float | None = None,
    _clock: Callable[[], float] = time.monotonic,
) -> SessionOutcome:
    """Drive one resumable build conversation through deterministic validation."""

    timeout = _positive_timeout(
        session_timeout_seconds,
        name="session_timeout_seconds",
    )
    started = _clock()
    deadline = started + timeout if timeout is not None else None
    stage = "grant"
    deadline_event_written = False

    def budget(
        stop_reason: str,
        *,
        exceeded: bool = False,
    ) -> dict[str, object]:
        now = _clock()
        remaining = max(0.0, deadline - now) if deadline is not None else None
        return {
            "profile": "webarchiver-autonomous-session-budget-v2",
            "configured": timeout is not None,
            "timeout_seconds": timeout,
            "elapsed_seconds": round(max(0.0, now - started), 6),
            "remaining_seconds": round(remaining, 6) if remaining is not None else None,
            "deadline_exceeded": exceeded,
            "stop_reason": stop_reason,
            "stage": stage,
            "turn_timeout_uses_remaining_budget": timeout is not None,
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
    lease = supervisor.grant(target)
    next_prompt = prompt
    resume = False
    try:
        while True:
            stage = "build_resume" if resume else "build_initial"
            try:
                envelope = supervisor.build(
                    prompt=next_prompt,
                    context=context if not resume else None,
                    resume=resume,
                    timeout_seconds=remaining_timeout(),
                    deadline_monotonic=deadline,
                )
            except Exception as exc:
                if deadline is not None and _clock() >= deadline:
                    raw_metrics = getattr(exc, "metrics", None)
                    deadline_error(
                        exc,
                        preserve_cause=(
                            isinstance(raw_metrics, Mapping)
                            and _model_visible_leakage_failed(raw_metrics)
                        ),
                    )
                raise
            stage = "finish_validation"
            remaining_timeout()
            if envelope.action == "refuse":
                stage = "refuse"
                refused = supervisor.refuse(envelope.reason)
                outcome = _finalize_session(
                    supervisor,
                    SessionOutcome(
                        envelope=envelope,
                        lease=refused,
                        decision="refused",
                    ),
                )
                supervisor._set_autonomous_session_budget(budget("refused"))
                return outcome
            report = None
            if validate_finish is not None:
                try:
                    report = validate_finish(lease, envelope)
                except Exception as exc:
                    _persist_validation_failure(supervisor, exc)
                    if deadline is not None and _clock() >= deadline:
                        deadline_error(exc)
                    next_prompt = _validation_retry_prompt(exc)
                    resume = True
                    continue
                supervisor.run.write_output(
                    "validation.json",
                    json.dumps(report, ensure_ascii=False, indent=2),
                )
            stage = "finish"
            finished = supervisor.finish()
            outcome = _finalize_session(
                supervisor,
                SessionOutcome(
                    envelope=envelope,
                    lease=finished,
                    validation_report=report,
                ),
            )
            supervisor._set_autonomous_session_budget(budget("finished"))
            return outcome
    except AutonomousSessionDeadlineExceeded:
        raise
    except Exception:
        if supervisor.autonomous_session_budget.get("deadline_exceeded") is not True:
            supervisor._set_autonomous_session_budget(budget("error"))
        raise


__all__ = [
    "AgentTurn",
    "AgentTurnResult",
    "AutonomousSessionDeadlineExceeded",
    "ResolvedTarget",
    "SessionOutcome",
    "SiteAiAgentSupervisor",
    "SupervisorStateError",
    "TargetValidationError",
    "TargetValidator",
    "drive_autonomous_session",
]
