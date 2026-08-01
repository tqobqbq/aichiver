"""Host boundary for one autonomous site-package build conversation."""

from __future__ import annotations

import inspect
import json
import math
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable
from uuid import uuid4

from webarchiver.runtime_safety import sqlalchemy_cext_disabled_env
from webarchiver.site_ai.agent_lease import (
    ControlEnvelope,
    FolderRequest,
    Lease,
    LeaseState,
    control_envelope_schema,
)
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.induction_state import (
    INDUCTION_STATE_ENV,
    initialize_induction_state,
)
from webarchiver.site_ai.mcp_runtime import site_ai_mcp_pythonpath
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
    target_script_id: int | None = None


AgentTurn = Callable[..., AgentTurnResult]
TargetValidator = Callable[[FolderRequest], ResolvedTarget]
FinishValidator = Callable[[Lease, ControlEnvelope], dict[str, object]]

MCP_PASSTHROUGH_ENV_NAMES = (
    "WEBARCHIVER_SCRIPTS_ROOT",
    "WEBARCHIVER_SITE_AI_LIVE_EXPLORE",
    "WEBARCHIVER_SITE_AI_DRAFT_LIVE_MAX_CHECKS",
    "WEBARCHIVER_SITE_AI_DRAFT_LIVE_MAX_FETCHES_PER_CHECK",
    "WEBARCHIVER_SITE_AI_DRAFT_LIVE_CHECK_TIMEOUT_SECONDS",
    "WEBARCHIVER_SITE_AI_DRAFT_LIVE_TOTAL_TIMEOUT_SECONDS",
    "WEBARCHIVER_PROXY_POOL_ENABLED",
    "WEBARCHIVER_PROXY_COOLDOWN_SECONDS",
    "WEBARCHIVER_SITE_AI_SQLITE_EVALUATION",
    "WEBARCHIVER_SITE_AI_SQLITE_EVALUATION_CUSTOM_TABLES",
)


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


def _optional_non_negative_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _model_visible_leakage_failed(metrics: Mapping[str, object]) -> bool:
    audit = metrics.get("model_visible_leakage_audit")
    return isinstance(audit, Mapping) and audit.get("passed") is False


def _next_numbered_pair(root: Path) -> int:
    used = {
        int(path.name.split(".", 1)[0])
        for path in root.iterdir()
        if path.is_file()
        and path.name.split(".", 1)[0].isdigit()
        and (path.suffix == ".py" or path.name.endswith(".codec.html"))
    }
    number = 0
    while number in used:
        number += 1
    return number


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
        agent_turn: AgentTurn,
        validate_target: TargetValidator,
        provider: str = "codex",
        model_workspace: str | Path | None = None,
        max_draft_bytes: int | None = None,
        candidate_knowledge_baseline: Mapping[str, str] | None = None,
    ) -> None:
        self.run = run
        self.induction_state_path = self.run.root / "audit" / "induction_state.json"
        initialize_induction_state(self.induction_state_path)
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
        self.provider = str(provider)
        self.model_workspace = (
            Path(model_workspace).expanduser().resolve(strict=True)
            if model_workspace is not None
            else None
        )
        if self.model_workspace is not None and not self.model_workspace.is_dir():
            raise SupervisorStateError("model workspace is not a directory")
        self.max_draft_bytes = max_draft_bytes
        self.candidate_knowledge_baseline = (
            {str(path): str(digest) for path, digest in candidate_knowledge_baseline.items()}
            if candidate_knowledge_baseline is not None
            else None
        )
        self._agent_turn = agent_turn
        self._validate_target = validate_target
        self._lease = self._restore_lease()
        self._session_id = self.run.load_session(self.provider)
        self._pair_number: int | None = None
        self._turn_metrics: list[dict[str, object]] = []
        self._validation_revision_count = self.run.supervisor_event_count(
            "validation_revision"
        )
        self._autonomous_session_budget: dict[str, object] = {
            "profile": "webarchiver-autonomous-session-budget-v2",
            "configured": False,
            "timeout_seconds": None,
            "elapsed_seconds": 0.0,
            "remaining_seconds": None,
            "deadline_exceeded": False,
            "stop_reason": "not_started",
            "stage": "not_started",
            "finish_validation_has_independent_budget": True,
        }

    @property
    def lease(self) -> Lease | None:
        return self._lease

    @property
    def turn_metrics(self) -> tuple[dict[str, object], ...]:
        return tuple(self._turn_metrics)

    @property
    def validation_revision_count(self) -> int:
        return self._validation_revision_count

    @property
    def autonomous_session_budget(self) -> dict[str, object]:
        return dict(self._autonomous_session_budget)

    def _set_autonomous_session_budget(self, metrics: Mapping[str, object]) -> None:
        self._autonomous_session_budget = dict(metrics)

    def grant(self, request: FolderRequest) -> Lease:
        if self._lease is not None and not self._lease.is_terminal:
            raise SupervisorStateError("an active lease already exists")
        target = self._validate_target(request)
        lease_id = uuid4().hex
        self.run.acquire_folder_lock(target.folder_key, lease_id=lease_id)
        lease = Lease(
            lease_id=lease_id,
            run_id=self.run.run_id,
            apex_domain_id=self.apex_domain_id,
            apex_hostname=self.apex_hostname,
            folder_key=target.folder_key,
            draft_root="",
            target_script_id=target.target_script_id,
            agent_provider=self.provider,
        )
        try:
            draft = self.run.create_draft(
                target.folder_key,
                source_dir=target.source_dir,
            )
            self.run.assert_draft_within_limit(
                target.folder_key,
                self.max_draft_bytes,
            )
            lease.draft_root = str(draft)
            self._pair_number = _next_numbered_pair(draft)
        except Exception:
            self.run.release_folder_lock(target.folder_key, lease_id=lease_id)
            raise
        lease.transition(LeaseState.ACTIVE)
        self._lease = lease
        self._audit("grant", lease, extra={"write_pair_number": self._pair_number})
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
            pair = self._pair_number
            if pair is None:
                pair = _next_numbered_pair(Path(lease.draft_root))
            target_rule = (
                "Create a new package in the empty draft."
                if lease.target_script_id is None
                else "Preserve existing numbered files and add a new pair."
            )
            handoff = (
                "AUTONOMOUS WORKSPACE: the CLI working directory is an isolated, "
                "non-draft root. A verified read-only clean-room production-source "
                "snapshot is available through the reference search/list/read MCP tools. "
                "Access the isolated draft only through the draft-relative MCP tools and "
                "do not seek either absolute path. "
                f"The next pair is {pair}.py and {pair}.codec.html. {target_rule} "
                + autonomous_tool_prompt_hint(self.provider)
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

    def record_validation_revision(self) -> int:
        self._validation_revision_count += 1
        self.run.append_supervisor_event(
            {
                "event": "validation_revision",
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run.run_id,
                "validation_revision_count": self._validation_revision_count,
                "session_resumed": bool(self._session_id),
            }
        )
        return self._validation_revision_count

    def finish(self) -> Lease:
        lease = self._require_active("finish")
        lease.transition(LeaseState.FINISHED)
        self.run.release_folder_lock(lease.folder_key, lease_id=lease.lease_id)
        self._audit("finish", lease)
        return lease

    def refuse(self, reason: str) -> Lease:
        lease = self._require_active("refuse")
        normalized_reason = str(reason or "").strip()
        if not normalized_reason:
            raise SupervisorStateError("refuse requires a non-empty reason")
        self.run.discard_draft(lease.folder_key)
        lease.transition(LeaseState.REFUSED)
        self.run.release_folder_lock(lease.folder_key, lease_id=lease.lease_id)
        self._audit("refuse", lease, extra={"reason": normalized_reason[:1000]})
        return lease

    def fail_validation(self, reason: str) -> Lease:
        lease = self._require_active("fail_validation")
        lease.transition(LeaseState.REVOKED)
        self.run.release_folder_lock(lease.folder_key, lease_id=lease.lease_id)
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
        self.run.release_folder_lock(lease.folder_key, lease_id=lease.lease_id)
        self._audit("discard", lease)
        return lease

    def _mcp_env(self) -> dict[str, str]:
        from webarchiver.ai.cli_runtime import site_ai_agent_env

        scripts_root = os.environ.get("WEBARCHIVER_SCRIPTS_ROOT", "").strip()
        env = {
            "WEBARCHIVER_SITE_AI_MCP_APEX_ID": str(self.apex_domain_id),
            "WEBARCHIVER_SITE_AI_MCP_APEX_HOSTNAME": self.apex_hostname,
            "WEBARCHIVER_DATABASE_URL": site_ai_agent_env().get(
                "WEBARCHIVER_DATABASE_URL", ""
            ),
            "PYTHONPATH": site_ai_mcp_pythonpath(scripts_root=scripts_root or None),
        }
        if self.candidate_knowledge_baseline is not None:
            from webarchiver.site_ai.review_assets import (
                CANDIDATE_KNOWLEDGE_BASELINE_ENV,
            )

            env[CANDIDATE_KNOWLEDGE_BASELINE_ENV] = json.dumps(
                self.candidate_knowledge_baseline,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        artifact_root = os.environ.get("WEBARCHIVER_LOCAL_ARTIFACT_ROOT", "").strip()
        if artifact_root:
            env["WEBARCHIVER_LOCAL_ARTIFACT_ROOT"] = artifact_root
        for name in MCP_PASSTHROUGH_ENV_NAMES:
            value = os.environ.get(name, "").strip()
            if value:
                env[name] = value
        if self._lease is not None and self._lease.state is LeaseState.ACTIVE:
            env["WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH"] = self._lease.draft_root
        if self.reference_root is not None:
            env["WEBARCHIVER_SITE_AI_MCP_REFERENCE_ROOT"] = str(self.reference_root)
        env[INDUCTION_STATE_ENV] = str(self.induction_state_path)
        return sqlalchemy_cext_disabled_env(env)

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
        if result.envelope.phase != "build" or result.envelope.action not in {
            "finish",
            "refuse",
        }:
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
                "sandbox": "workspace-write",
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
            target_script_id=_optional_non_negative_int(event.get("target_script_id")),
            agent_provider=self.provider,
        )
        lease.state = LeaseState(state)
        self._pair_number = _optional_non_negative_int(event.get("write_pair_number"))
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
                "target_script_id": lease.target_script_id,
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
    validation_revisions: int = 0
    validation_report: dict[str, object] | None = None
    decision: str = "finished"


def _lease_summary(lease: Lease) -> dict[str, object]:
    return {
        "lease_id": lease.lease_id,
        "folder_key": lease.folder_key,
        "target_script_id": lease.target_script_id,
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
                "validation_revisions": outcome.validation_revisions,
                "validation_report": outcome.validation_report,
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    return outcome


_DRAFT_PLAN_ISSUE_CODES = frozenset(
    {
        "capability_policy_failed",
        "cursor_only_progress",
        "durable_cursor_not_read",
        "entrypoint_invalid",
        "entrypoint_missing",
        "execution_failed",
        "media_artifact_empty_or_unreadable",
        "media_artifact_is_html",
        "media_artifact_missing",
        "media_content_type_invalid",
        "no_effective_progress",
        "nested_record_capture_unsupported",
        "plan_count_exceeds_budget",
        "periodic_restart_failed",
        "rate_limited_without_progress",
        "sandbox_failed",
        "timed_out",
        "total_timeout",
        "unknown_entry",
        "url_only_progress",
    }
)


def _bounded_validation_payload(exc: Exception) -> dict[str, object]:
    report = getattr(exc, "report", None)
    plan_gate = (
        _bounded_draft_plan_gate(report.get("draft_plan_gate"))
        if isinstance(report, Mapping)
        else None
    )
    if plan_gate is not None:
        issues = _bounded_draft_plan_gate_issues(plan_gate)
    else:
        raw_issues = getattr(exc, "issues", ())
        issues = (
            [str(item)[:500] for item in raw_issues[:32]]
            if isinstance(raw_issues, (list, tuple))
            else [str(exc)[:1000]]
        )
    payload: dict[str, object] = {"issues": issues}
    if not isinstance(report, Mapping):
        return payload
    targets = report.get("repair_targets")
    if isinstance(targets, list):
        payload["repair_targets"] = [
            dict(item) for item in targets[:128] if isinstance(item, Mapping)
        ]
        for key in (
            "repair_target_page",
            "repair_targets_total",
            "repair_targets_omitted",
        ):
            if key in report:
                payload[key] = report[key]
    if plan_gate is not None:
        payload["draft_plan_gate"] = plan_gate
    return payload


def _bounded_draft_plan_gate(value: object) -> dict[str, object] | None:
    """Project only low-cardinality plan evidence into a model retry.

    The full host report may grow new diagnostic fields over time.  None of
    those fields implicitly cross the model boundary: URLs, routes, paths,
    record data, and raw exception messages are deliberately absent here.
    """

    if not isinstance(value, Mapping):
        return None
    allowed_gate_statuses = {"ok", "failed", "skipped"}
    allowed_plan_statuses = {
        "completed",
        "continued",
        "rate_limited",
        "failed",
        "timed_out",
        "no_effective_progress",
    }
    gate_status = str(value.get("status") or "failed")
    projected: dict[str, object] = {
        "profile": "webarchiver-draft-plan-gate-v1",
        "status": gate_status if gate_status in allowed_gate_statuses else "failed",
        "passed": value.get("passed") is True,
        "plans": [],
    }
    raw_gate_issues = value.get("issues")
    if isinstance(raw_gate_issues, (list, tuple)):
        projected["issues"] = [
            _bounded_plan_issue(item) for item in raw_gate_issues[:16]
        ]
    raw_plans = value.get("plans")
    rows: list[dict[str, object]] = []
    if isinstance(raw_plans, list):
        for raw in raw_plans[:16]:
            if not isinstance(raw, Mapping):
                continue
            entry = _bounded_plan_entry(raw.get("entry"))
            status = str(raw.get("status") or "failed")
            row: dict[str, object] = {
                "entry": entry,
                "status": status if status in allowed_plan_statuses else "failed",
                "passed": raw.get("passed") is True,
            }
            for key in (
                "fetches",
                "capture_count",
                "record_count",
                "custom_write_rows",
                "custom_mutation_rows",
                "url_count",
                "slice_count",
                "periodic_restart_fetches",
                "media_reference_count",
                "media_valid_count",
                "media_invalid_count",
            ):
                count = raw.get(key)
                if (
                    isinstance(count, int)
                    and not isinstance(count, bool)
                    and count >= 0
                ):
                    row[key] = min(count, 1_000_000)
            error_kind = raw.get("execution_error_kind")
            if error_kind in {
                "attribute_error",
                "decode_error",
                "entrypoint_error",
                "mapping_key_missing",
                "other_error",
                "runtime_error",
                "sequence_index_missing",
                "type_error",
                "value_error",
            }:
                row["execution_error_kind"] = error_kind
            failure_phase = raw.get("failure_phase")
            if failure_phase in {"initial", "periodic_restart"}:
                row["failure_phase"] = failure_phase
            for key in (
                "periodic_restart_required",
                "periodic_restart_checked",
                "periodic_restart_passed",
            ):
                state = raw.get(key)
                if isinstance(state, bool) or state is None and key in raw:
                    row[key] = state
            row["budget_exhausted"] = raw.get("budget_exhausted") is True
            raw_issues = raw.get("issues")
            if isinstance(raw_issues, (list, tuple)):
                row["issues"] = [
                    _bounded_plan_issue(item) for item in raw_issues[:8]
                ]
            rows.append(row)
    projected["plans"] = rows
    return projected


def _bounded_plan_entry(value: object) -> str:
    text = str(value or "").strip()
    try:
        from webarchiver.application.crawl_plans import parse_entrypoint

        module_file, _function = parse_entrypoint(text)
    except Exception:
        return "[invalid-entry]"
    return text[:160] if module_file == "plans.py" else "[invalid-entry]"


def _bounded_plan_issue(value: object) -> str:
    """Allow only host-owned low-cardinality issue codes."""

    text = str(value or "").strip()
    return text if text in _DRAFT_PLAN_ISSUE_CODES else "plan_check_failed"


def _bounded_draft_plan_gate_issues(
    gate: Mapping[str, object],
) -> list[str]:
    """Derive retry issues only from the projected gate and plan codes."""

    raw_gate_codes = gate.get("issues")
    issues: list[str] = (
        [
            f"active_plan_check:{_bounded_plan_issue(item)}"
            for item in raw_gate_codes[:16]
        ]
        if isinstance(raw_gate_codes, list)
        else []
    )
    plans = gate.get("plans")
    if isinstance(plans, list):
        for raw in plans[:16]:
            if not isinstance(raw, Mapping) or raw.get("passed") is True:
                continue
            entry = _bounded_plan_entry(raw.get("entry"))
            raw_codes = raw.get("issues")
            codes = (
                [_bounded_plan_issue(item) for item in raw_codes[:8]]
                if isinstance(raw_codes, list)
                else []
            )
            if not codes:
                status = str(raw.get("status") or "")
                codes = [
                    status
                    if status in _DRAFT_PLAN_ISSUE_CODES
                    else "plan_check_failed"
                ]
            issues.extend(
                f"active_plan_check:{entry}:{code}" for code in codes
            )
    return issues[:32] or ["active_plan_check:plan_check_failed"]


def _validation_retry_prompt(exc: Exception) -> str:
    payload = _bounded_validation_payload(exc)
    plan_retry = (
        " The host will rerun the active-plan check when you finish again."
        if "draft_plan_gate" in payload
        else ""
    )
    return (
        "The host's deterministic final validation rejected the current draft. "
        "Continue this same autonomous build with the complete tool surface. Inspect "
        "the validator evidence, fix every issue, and rerun validate_draft. After it succeeds, "
        "execute its complete live_check_request when checks cover listing discovery/pagination, "
        "runtime-enriched primary content, or expect_media=true. Return the identical "
        "complete artifact declaration from the latest successful validate_draft call."
        + plan_retry
        + " Validation report: "
        + json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    )


def _persist_validation_failure(
    supervisor: SiteAiAgentSupervisor,
    exc: Exception,
    *,
    attempt: int,
    maximum: int,
) -> None:
    payload = _bounded_validation_payload(exc)
    supervisor.run.write_output(
        f"validation-failure-{attempt:02d}.json",
        json.dumps(
            {
                "attempt": attempt,
                "maximum": maximum,
                "error_kind": type(exc).__name__,
                "error": str(exc)[:1000],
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
            "attempt": attempt,
            "maximum": maximum,
            "error_kind": type(exc).__name__,
            "issue_count": len(payload.get("issues", [])),
            "repair_target_count": len(payload.get("repair_targets", [])),
        }
    )


def drive_autonomous_session(
    supervisor: SiteAiAgentSupervisor,
    *,
    prompt: str,
    target: FolderRequest,
    context: Mapping[str, object] | None = None,
    validate_finish: FinishValidator | None = None,
    max_validation_revisions: int = 2,
    session_timeout_seconds: float | None = None,
    _clock: Callable[[], float] = time.monotonic,
) -> SessionOutcome:
    """Drive one resumable build conversation through deterministic validation."""

    if max_validation_revisions < 0:
        raise ValueError("max_validation_revisions must be non-negative")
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
            "validation_revisions": supervisor.validation_revision_count,
            "turn_timeout_uses_remaining_budget": timeout is not None,
            "finish_validation_has_independent_budget": True,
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
    revisions = supervisor.validation_revision_count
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
                        validation_revisions=revisions,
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
                    _persist_validation_failure(
                        supervisor,
                        exc,
                        attempt=revisions + 1,
                        maximum=max_validation_revisions + 1,
                    )
                    if deadline is not None and _clock() >= deadline:
                        deadline_error(exc)
                    if revisions >= max_validation_revisions:
                        supervisor.fail_validation(str(exc))
                        raise SupervisorStateError(
                            "autonomous build failed final validation after "
                            f"{revisions + 1} attempt(s): {str(exc)[:500]}"
                        ) from exc
                    revisions = supervisor.record_validation_revision()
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
                    validation_revisions=revisions,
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
