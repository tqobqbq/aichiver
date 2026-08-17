"""Host boundary for one autonomous site-package build conversation."""

from __future__ import annotations

import inspect
import json
import math
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable
from uuid import uuid4

from webarchiver.integer_limits import (
    SIGNED_INT32_MAX,
    validate_nonzero_signed_int32,
)
from webarchiver.site_ai.agent_lease import (
    ControlEnvelope,
    FolderRequest,
    Lease,
    LeaseState,
    control_envelope_schema,
)
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.authoring_tool_contract import (
    site_ai_generation_time_only_enabled,
)
from webarchiver.site_ai.mcp_runtime import (
    BROKER_SOCKET_ENV,
    BROKER_TOKEN_ENV,
)
from webarchiver.site_ai.package_asset_lock import AuthoringProcessHandoff
from webarchiver.site_ai.path_safety import path_is_under
from webarchiver.site_ai.tool_catalog import (
    VALIDATION_REVISION_POLICY,
    autonomous_tool_prompt_hint,
)


class TargetValidationError(RuntimeError):
    """The host refused the requested isolated target."""


class SupervisorStateError(RuntimeError):
    pass


_SESSION_IDENTITY_UNSET = object()
_GENERATION_FAILURE_SEAL = object()

GENERATION_FAILURE_PROFILE = "webarchiver-site-ai-generation-failure-v1"
GENERATION_FAILURE_METRICS_KEY = "generation_failure"
_GENERATION_FAILURE_PHASES = frozenset(
    {"provider_turn", "finish_validation", "post_generation", "unknown"}
)
_GENERATION_FAILURE_ACTIONS = frozenset(
    {
        "model_visible_leakage",
        "budget_exhausted",
        "provider_stall",
        "timeout",
        "transport_error",
        "invalid_control_envelope",
        "invalid_session_identity",
        "host_integrity_error",
        "unknown",
    }
)
_GENERATION_FAILURE_VISIBILITY_PHASES = frozenset(
    {"prelaunch", "attempt", "terminal_rollout", "unknown"}
)


@dataclass(frozen=True, slots=True)
class _GenerationFailureProjection:
    """Low-cardinality failure evidence sealed at a host control point."""

    phase: str
    action: str
    visibility_phase: str | None
    _seal: object

    def __post_init__(self) -> None:
        if (
            type(self.phase) is not str
            or self.phase not in _GENERATION_FAILURE_PHASES
            or type(self.action) is not str
            or self.action not in _GENERATION_FAILURE_ACTIONS
            or (
                self.visibility_phase is not None
                and (
                    type(self.visibility_phase) is not str
                    or self.visibility_phase
                    not in _GENERATION_FAILURE_VISIBILITY_PHASES
                    or self.action != "model_visible_leakage"
                )
            )
            or self._seal is not _GENERATION_FAILURE_SEAL
        ):
            raise ValueError("generation failure projection is invalid")


def _seal_generation_failure(
    *,
    phase: str,
    action: str,
    visibility_phase: str | None = None,
) -> _GenerationFailureProjection:
    """Create evidence only from a host-owned, fixed-enum control point."""

    return _GenerationFailureProjection(
        phase=phase,
        action=action,
        visibility_phase=visibility_phase,
        _seal=_GENERATION_FAILURE_SEAL,
    )


def _trusted_generation_failure_projection(
    value: object,
) -> _GenerationFailureProjection | None:
    """Reject mappings, subclasses, and objects without the private seal."""

    if type(value) is not _GenerationFailureProjection:
        return None
    try:
        phase = object.__getattribute__(value, "phase")
        action = object.__getattribute__(value, "action")
        visibility_phase = object.__getattribute__(value, "visibility_phase")
        seal = object.__getattribute__(value, "_seal")
    except (AttributeError, TypeError):
        return None
    if (
        seal is not _GENERATION_FAILURE_SEAL
        or type(phase) is not str
        or phase not in _GENERATION_FAILURE_PHASES
        or type(action) is not str
        or action not in _GENERATION_FAILURE_ACTIONS
        or (
            visibility_phase is not None
            and (
                type(visibility_phase) is not str
                or visibility_phase not in _GENERATION_FAILURE_VISIBILITY_PHASES
                or action != "model_visible_leakage"
            )
        )
    ):
        return None
    return value


def generation_failure_projection_payload(value: object) -> dict[str, str] | None:
    """Render a fresh value-free payload only for genuinely sealed evidence."""

    projection = _trusted_generation_failure_projection(value)
    if projection is None:
        return None
    payload = {
        "profile": GENERATION_FAILURE_PROFILE,
        "phase": projection.phase,
        "action": projection.action,
    }
    if projection.visibility_phase is not None:
        payload["visibility_phase"] = projection.visibility_phase
    return payload


def _supervisor_generation_failure_projection(supervisor: object) -> object | None:
    """Read the exact supervisor's private seal without invoking hooks."""

    if type(supervisor) is not SiteAiAgentSupervisor:
        return None
    try:
        projection = object.__getattribute__(
            supervisor,
            "_SiteAiAgentSupervisor__generation_failure_projection",
        )
    except (AttributeError, TypeError):
        return None
    return _trusted_generation_failure_projection(projection)


class AutonomousSessionDeadlineExceeded(SupervisorStateError):
    """The active model-call wall deadline was exhausted."""

    def __init__(self, metrics: Mapping[str, object]) -> None:
        self.metrics = dict(metrics)
        super().__init__(
            "autonomous model-call wall deadline exceeded "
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


def _nondefault_package_id(value: object, *, name: str) -> int:
    try:
        return validate_nonzero_signed_int32(value, label=name)
    except ValueError as exc:
        raise SupervisorStateError(
            f"{name} must be a nonzero PostgreSQL INTEGER"
        ) from exc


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


def _host_only_forbidden_inventory(
    values: Mapping[str, object] | None,
) -> dict[str, object]:
    """Copy a leakage denylist without rendering any of its values."""

    if values is None:
        return {}
    if not isinstance(values, Mapping):
        raise SupervisorStateError(
            "host-only model-boundary inventory must be a mapping"
        )
    inventory: dict[str, object] = {}
    for key, value in values.items():
        if type(key) is not str or not key:
            raise SupervisorStateError(
                "host-only model-boundary inventory is malformed"
            )
        inventory[key] = value
    return inventory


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
        authoring_cgroup_root: str | Path,
        agent_turn: AgentTurn,
        validate_target: TargetValidator,
        provider: str = "codex",
        model_workspace: str | Path | None = None,
        max_draft_bytes: int | None = None,
        mcp_runtime_sha256: str | None = None,
        host_only_forbidden_values: Mapping[str, object] | None = None,
        expected_session_id: str | None | object = _SESSION_IDENTITY_UNSET,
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
                "site-ai run root must be outside repository root"
            )
        if (
            type(apex_domain_id) is not int
            or not -(1 << 31) <= apex_domain_id <= SIGNED_INT32_MAX
        ):
            raise SupervisorStateError(
                "apex_domain_id must be an integer in "
                f"{-(1 << 31)}..{SIGNED_INT32_MAX}"
            )
        self.apex_domain_id = apex_domain_id
        self.apex_hostname = str(apex_hostname)
        self._authoring_mcp_env = _authoring_capability_env(authoring_mcp_env)
        if not isinstance(authoring_handoff, AuthoringProcessHandoff):
            raise SupervisorStateError("authoring process handoff is required")
        self._authoring_handoff = authoring_handoff
        raw_authoring_cgroup_root = Path(authoring_cgroup_root).expanduser()
        if not raw_authoring_cgroup_root.is_absolute():
            raise SupervisorStateError("authoring cgroup root must be absolute")
        self._authoring_cgroup_root = raw_authoring_cgroup_root
        self.provider = str(provider)
        self.model_workspace = (
            Path(model_workspace).expanduser().resolve(strict=True)
            if model_workspace is not None
            else None
        )
        if self.model_workspace is not None and not self.model_workspace.is_dir():
            raise SupervisorStateError("model workspace is not a directory")
        self.max_draft_bytes = max_draft_bytes
        runtime_sha256 = str(mcp_runtime_sha256 or "").strip()
        if runtime_sha256 and re.fullmatch(r"[0-9a-f]{64}", runtime_sha256) is None:
            raise SupervisorStateError("MCP runtime source digest is invalid")
        if runtime_sha256 and self.reference_root is None:
            raise SupervisorStateError(
                "MCP runtime source digest requires a reference snapshot"
            )
        self._mcp_runtime_sha256 = runtime_sha256 or None
        self._host_only_forbidden_values = _host_only_forbidden_inventory(
            host_only_forbidden_values
        )
        self._agent_turn = agent_turn
        self._validate_target = validate_target
        self._lease = self._restore_lease()
        loaded_session_id = self.run.load_session(self.provider)
        self._session_identity_enforced = (
            expected_session_id is not _SESSION_IDENTITY_UNSET
        )
        if self._session_identity_enforced and self._lease is not None:
            if self._lease.state is LeaseState.FINISHED:
                # Each outer revision receives a fresh Supervisor/lease while
                # retaining only the bound CLI thread and stable AgentRun.
                self._lease = None
            else:
                raise SupervisorStateError(
                    "previous generation invocation lease is still active"
                )
        if self._session_identity_enforced:
            if expected_session_id is not None and (
                type(expected_session_id) is not str or not expected_session_id
            ):
                raise SupervisorStateError(
                    "expected agent session identity is malformed"
                )
            if loaded_session_id != expected_session_id:
                raise SupervisorStateError(
                    "persisted agent session differs from the expected conversation"
                )
            self._expected_session_id = expected_session_id
        else:
            self._expected_session_id = loaded_session_id
        self._session_id = loaded_session_id
        self._turn_metrics: list[dict[str, object]] = []
        self.__generation_failure_projection: _GenerationFailureProjection | None = None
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
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def autonomous_session_budget(self) -> dict[str, object]:
        return dict(self._autonomous_session_budget)

    def _generation_failure_projection(self) -> object | None:
        """Return the opaque supervisor seal, never a caller-provided mapping."""

        return self.__generation_failure_projection

    def _record_generation_failure(
        self,
        *,
        phase: str,
        action: str,
        visibility_phase: str | None = None,
    ) -> None:
        # The first host failure is the causal boundary. Later cleanup or
        # settlement failures must not relabel it.
        if self.__generation_failure_projection is None:
            self.__generation_failure_projection = _seal_generation_failure(
                phase=phase,
                action=action,
                visibility_phase=visibility_phase,
            )

    def _clear_finish_validation_failure(self) -> None:
        """Forget a repairable validation marker before the next model turn."""

        projection = self.__generation_failure_projection
        if (
            projection is not None
            and projection.phase == "finish_validation"
            and projection.action == "host_integrity_error"
        ):
            self.__generation_failure_projection = None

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
        has_validation_feedback = bool(
            isinstance(context, Mapping) and "validation_summary" in context
        )
        if resume and not self._session_id:
            raise SupervisorStateError(
                "autonomous continuation requires a persisted agent session"
            )
        if resume:
            handoff = (
                (
                    "AUTONOMOUS VALIDATION CONTINUATION: preserve proven work and follow only the current bounded validation report. "
                    "Use the host-owned stage to choose the initial area, then read one controlling Python symbol, apply the smallest justified patch_draft_files CAS, then validate_candidate({}). "
                    "Do not reopen apex/routes, notes/knowledge, guides/reference, or Web Search. If current code cannot prove a required parse/type/cardinality/identity shape, use only focused existing-route evidence. "
                    "Trace candidate-owned state and provenance locally; do not early-return past required work. "
                    + autonomous_tool_prompt_hint(
                        self.provider,
                        revision=True,
                        validation_revision=True,
                    )
                )
                if has_validation_feedback
                else (
                    "AUTONOMOUS CONTINUATION: continue this session with its existing evidence and isolated draft. "
                    "The complete webarchiver tool surface remains available."
                )
            )
        else:
            draft_has_files = any(
                path.is_file() for path in Path(lease.draft_root).rglob("*")
            )
            has_revision_feedback = bool(
                has_validation_feedback
                or (context and context.get("review_instruction"))
            )
            strict_validation = has_validation_feedback
            workspace = (
                "AUTONOMOUS VALIDATION REVISION: the CLI working directory is an isolated non-draft root. Access the existing candidate only "
                "through draft-relative MCP tools; do not seek absolute paths or use reference, guides, notes/knowledge or Web Search. "
                if strict_validation
                else (
                    "AUTONOMOUS WORKSPACE: the CLI working directory is an isolated, non-draft root. A verified read-only clean-room "
                    "production-source snapshot is available through the reference search/list/read MCP tools. Access the isolated draft only "
                    "through draft-relative MCP tools and do not seek either absolute path. "
                )
            )
            handoff = (
                workspace
                + f"Author the complete candidate for package {lease.target_package_id}; the host has already selected and isolated its starting tree. "
                + autonomous_tool_prompt_hint(
                    self.provider,
                    revision=draft_has_files and has_revision_feedback,
                    validation_revision=strict_validation,
                )
            )
        result = self._turn(
            cwd=self.model_workspace or Path(lease.draft_root),
            prompt=f"{handoff}\n\n{prompt}",
            resume=resume,
            validation_revision=has_validation_feedback,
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

    def _revoke_active_lease(
        self,
        event: str,
        *,
        extra: Mapping[str, object] | None = None,
    ) -> Lease | None:
        """Terminally close a run-local lease without discarding its draft."""

        lease = self._lease
        if lease is None or lease.state is not LeaseState.ACTIVE:
            return None
        lease.transition(LeaseState.REVOKED)
        self._audit(event, lease, extra=extra)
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
        validation_revision: bool,
        timeout_seconds: float | None,
        deadline_monotonic: float | None,
    ) -> AgentTurnResult:
        runtime_kwargs: dict[str, object] = {}
        if self.reference_root is not None and self._mcp_runtime_sha256 is not None:
            runtime_keywords = (
                "mcp_runtime_root",
                "mcp_runtime_sha256",
            )
            missing_runtime_keywords = tuple(
                name
                for name in runtime_keywords
                if not _accepts_keyword(self._agent_turn, name)
            )
            if self.provider == "codex" and missing_runtime_keywords:
                raise SupervisorStateError(
                    "Codex agent transport is missing required pinned MCP runtime "
                    "keyword(s): " + ", ".join(missing_runtime_keywords)
                )
            if not missing_runtime_keywords:
                runtime_kwargs = {
                    "mcp_runtime_root": self.reference_root,
                    "mcp_runtime_sha256": self._mcp_runtime_sha256,
                }
        turn_number = self.run.supervisor_turn_count() + 1
        resume_session = self._session_id if resume else None
        if self._session_identity_enforced:
            persisted_session = self.run.load_session(self.provider)
            if (
                persisted_session != self._expected_session_id
                or self._session_id != self._expected_session_id
            ):
                raise SupervisorStateError(
                    "agent session identity changed before the model turn"
                )
            if resume != (self._expected_session_id is not None):
                raise SupervisorStateError(
                    "model turn resume mode differs from the bound conversation"
                )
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
            **runtime_kwargs,
        }
        if _accepts_keyword(self._agent_turn, "authoring_cgroup_root"):
            kwargs["authoring_cgroup_root"] = self._authoring_cgroup_root
        elif self.provider == "codex":
            raise SupervisorStateError(
                "Codex agent transport is missing the host-only authoring "
                "cgroup capability"
            )
        if timeout_seconds is not None and _accepts_keyword(
            self._agent_turn, "timeout"
        ):
            kwargs["timeout"] = timeout_seconds
        if deadline_monotonic is not None and _accepts_keyword(
            self._agent_turn, "deadline_monotonic"
        ):
            kwargs["deadline_monotonic"] = deadline_monotonic
        if _accepts_keyword(self._agent_turn, "allow_incomplete_resume"):
            kwargs["allow_incomplete_resume"] = True
        if _accepts_keyword(self._agent_turn, "validation_revision"):
            kwargs["validation_revision"] = validation_revision
        elif self.provider == "codex":
            raise SupervisorStateError(
                "Codex agent transport is missing required validation-revision capability keyword"
            )
        if self._host_only_forbidden_values:
            if _accepts_keyword(
                self._agent_turn,
                "host_only_forbidden_values",
            ):
                kwargs["host_only_forbidden_values"] = self._host_only_forbidden_values
            elif self.provider == "codex":
                raise SupervisorStateError(
                    "Codex agent transport is missing the host-only "
                    "model-boundary inventory capability"
                )
        try:
            result = self._agent_turn(**kwargs)
        except Exception as exc:
            raw_metrics = getattr(exc, "metrics", None)
            provider_metrics = (
                dict(raw_metrics) if isinstance(raw_metrics, Mapping) else {}
            )
            exhausted = provider_metrics.get("budget_exhausted") is True
            provider_stall = provider_metrics.get("provider_stall") is True
            inconclusive = exhausted or provider_metrics.get("inconclusive") is True
            quality_failure = provider_metrics.get("quality_failure") is True
            timed_out = provider_metrics.get("timed_out") is True or isinstance(
                exc, TimeoutError
            )
            leakage_failed = _model_visible_leakage_failed(provider_metrics)
            forced_failure = leakage_failed or quality_failure
            action = (
                "model_visible_leakage"
                if leakage_failed
                else (
                    "budget_exhausted"
                    if exhausted
                    else (
                        "provider_stall"
                        if provider_stall
                        else "timeout" if timed_out else "transport_error"
                    )
                )
            )
            self._record_generation_failure(
                phase="provider_turn",
                action=action,
            )
            metrics = {
                "model_invoked": False,
                **provider_metrics,
                "turn": turn_number,
                "phase": "build",
                "action": action,
                "status": (
                    "inconclusive" if inconclusive and not forced_failure else "failed"
                ),
                "error_kind": type(exc).__name__,
            }
            if forced_failure:
                metrics["evaluation_classification"] = "failed"
            elif inconclusive:
                metrics["evaluation_classification"] = "inconclusive"
            self._record_turn(metrics, resumed=resume_session is not None)
            self._revoke_active_lease(
                "turn_failed",
                extra={"action": action},
            )
            raise
        # Persist only a prompt accepted by the transport's complete
        # model-boundary preflight (including provider credentials that are
        # unavailable to the supervisor). A rejected prompt must not become a
        # durable run input before the leakage gate reports the failure.
        self.run.write_input(f"prompt-{turn_number:02d}-build.md", prompt)
        if result.envelope.action not in {"finish", "refuse"}:
            self._record_generation_failure(
                phase="provider_turn",
                action="invalid_control_envelope",
            )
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
            self._revoke_active_lease("invalid_control_envelope")
            raise SupervisorStateError("autonomous build must return finish or refuse")
        result_session_id = result.session_id
        if self._session_identity_enforced:
            session_valid = type(result_session_id) is str and bool(result_session_id)
            if session_valid and self._expected_session_id is not None:
                session_valid = result_session_id == self._expected_session_id
            if not session_valid:
                self._record_generation_failure(
                    phase="provider_turn",
                    action="invalid_session_identity",
                )
                metrics = {
                    "model_invoked": False,
                    **dict(result.metrics),
                    "turn": turn_number,
                    "phase": "build",
                    "action": "invalid_session_identity",
                    "status": "failed",
                    "error_kind": "SupervisorStateError",
                }
                self._record_turn(metrics, resumed=resume_session is not None)
                self._revoke_active_lease("invalid_session_identity")
                raise SupervisorStateError(
                    "model turn did not preserve the bound conversation session"
                )
        if result_session_id:
            self._session_id = result_session_id
            if self._session_identity_enforced:
                self._expected_session_id = result_session_id
            self.run.save_session(self.provider, result_session_id)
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
            target_package_id=_nondefault_package_id(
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
                "revoked_at": (
                    lease.revoked_at.isoformat() if lease.revoked_at else None
                ),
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
        "The host independently rejected the current candidate. Continue the same authoring session. "
        + VALIDATION_REVISION_POLICY
        + " Stop with action=refuse if the bounded repair is unreliable. Validation report: "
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
                "webarchiver-autonomous-turn-time-budget-v1"
                if time_only
                else "webarchiver-autonomous-session-budget-v2"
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
            "turn_timeout_uses_remaining_budget": (
                timeout is not None and not time_only
            ),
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
                    "finish_validation"
                    if stage == "finish_validation"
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
    lease = supervisor.grant(target)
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
                            {"validation_summary": {}} if validation_revision else None
                        )
                    ),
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
                    if not time_only and deadline is not None and _clock() >= deadline:
                        deadline_error(exc)
                    next_prompt = _validation_retry_prompt(exc)
                    validation_revision = True
                    resume = True
                    supervisor._clear_finish_validation_failure()
                    continue
                supervisor.run.write_output(
                    "validation.json",
                    json.dumps(report, ensure_ascii=False, indent=2),
                )
            stage = "finish"
            remaining_timeout()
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
        supervisor._revoke_active_lease("autonomous_session_deadline_exceeded")
        raise
    except Exception:
        if supervisor.autonomous_session_budget.get("deadline_exceeded") is not True:
            supervisor._set_autonomous_session_budget(budget("error"))
            if stage == "finish_validation":
                supervisor._record_generation_failure(
                    phase="finish_validation",
                    action="host_integrity_error",
                )
            elif stage in {"finish", "refuse"}:
                supervisor._record_generation_failure(
                    phase="post_generation",
                    action="host_integrity_error",
                )
        supervisor._revoke_active_lease("autonomous_session_failed")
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
