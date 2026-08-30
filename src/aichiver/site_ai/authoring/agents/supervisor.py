"""Typed supervisor for one workflow-owned candidate workspace."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Callable

from aichiver.integer_limits import SIGNED_INT32_MAX, validate_nonzero_signed_int32
from aichiver.site_ai.authoring.agents.failures import (
    SupervisorStateError,
    _GenerationFailureProjection,
    seal_generation_failure,
)
from aichiver.site_ai.authoring.agents.terminal import (
    ControlEnvelope,
    DiscoveryEnvelope,
    control_envelope_schema,
)
from aichiver.site_ai.authoring.agents.run import AgentRun
from aichiver.site_ai.authoring.generation.capabilities import DirectAuthoringAccess
from aichiver.site_ai.package.asset_lock import AuthoringProcessHandoff
from aichiver.site_ai.package.path_safety import (
    PathSafetyError,
    assert_no_symlinks,
    path_is_under,
    tree_size_bytes,
)


_SESSION_IDENTITY_UNSET = object()


@dataclass(frozen=True, slots=True)
class AgentTurnResult:
    envelope: ControlEnvelope | DiscoveryEnvelope
    session_id: str | None = None
    metrics: dict[str, object] = field(default_factory=dict)


AgentTurn = Callable[..., AgentTurnResult]


class AuthoringStatus(str, Enum):
    ACTIVE = "active"
    SUBMITTED = "submitted"
    REFUSED = "refused"
    FAILED = "failed"


@dataclass(slots=True)
class AuthoringSessionState:
    candidate_workspace: Path
    target_package_id: int
    status: AuthoringStatus = AuthoringStatus.ACTIVE
    reason: str | None = None

    def transition(self, status: AuthoringStatus, reason: str | None = None) -> None:
        if self.status is not AuthoringStatus.ACTIVE or status is AuthoringStatus.ACTIVE:
            raise SupervisorStateError("authoring state transition is invalid")
        self.status = status
        self.reason = reason


def _accepts_keyword(callable_object: object, name: str) -> bool:
    try:
        parameters = inspect.signature(callable_object).parameters.values()
    except (TypeError, ValueError):
        return True
    return any(
        parameter.name == name or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )


class SiteAiAgentSupervisor:
    """Own transport state while the workflow owns candidate durability."""

    def __init__(
        self,
        *,
        run: AgentRun,
        repo_root: str | Path,
        apex_domain_id: int,
        apex_hostname: str,
        candidate_workspace: str | Path,
        target_package_id: int,
        direct_access: DirectAuthoringAccess,
        authoring_handoff: AuthoringProcessHandoff,
        authoring_cgroup_root: str | Path,
        agent_turn: AgentTurn,
        provider: str = "codex",
        max_candidate_bytes: int | None = None,
        expected_session_id: str | None | object = _SESSION_IDENTITY_UNSET,
    ) -> None:
        self.run = run
        self.repo_root = Path(repo_root).expanduser().resolve(strict=True)
        if path_is_under(run.root, self.repo_root):
            raise SupervisorStateError("site-ai run root must be outside repository root")
        if (
            type(apex_domain_id) is not int
            or not -(1 << 31) <= apex_domain_id <= SIGNED_INT32_MAX
        ):
            raise SupervisorStateError("apex_domain_id is invalid")
        self.apex_domain_id = apex_domain_id
        self.apex_hostname = str(apex_hostname)
        try:
            package_id = validate_nonzero_signed_int32(
                target_package_id,
                label="target_package_id",
            )
            workspace = Path(candidate_workspace).expanduser().resolve(strict=True)
        except (OSError, ValueError) as exc:
            raise SupervisorStateError("candidate binding is invalid") from exc
        if workspace.is_symlink() or not workspace.is_dir():
            raise SupervisorStateError("candidate workspace is unavailable")
        if not isinstance(direct_access, DirectAuthoringAccess):
            raise SupervisorStateError("direct authoring access is required")
        if direct_access.candidate_workspace != workspace:
            raise SupervisorStateError("direct access targets another candidate")
        if not isinstance(authoring_handoff, AuthoringProcessHandoff):
            raise SupervisorStateError("authoring process handoff is required")
        if authoring_handoff.package_id != package_id:
            raise SupervisorStateError("authoring handoff targets another package")
        cgroup_root = Path(authoring_cgroup_root).expanduser()
        if not cgroup_root.is_absolute():
            raise SupervisorStateError("authoring cgroup root must be absolute")
        if max_candidate_bytes is not None and (
            isinstance(max_candidate_bytes, bool)
            or not isinstance(max_candidate_bytes, int)
            or max_candidate_bytes <= 0
        ):
            raise SupervisorStateError("max_candidate_bytes must be positive")

        self.state = AuthoringSessionState(workspace, package_id)
        self._direct_access = direct_access
        self._authoring_handoff = authoring_handoff
        self._authoring_cgroup_root = cgroup_root
        self._agent_turn = agent_turn
        self.provider = str(provider)
        self.max_candidate_bytes = max_candidate_bytes
        loaded_session_id = run.load_session(self.provider)
        self._session_identity_enforced = expected_session_id is not _SESSION_IDENTITY_UNSET
        if self._session_identity_enforced:
            if expected_session_id is not None and (
                type(expected_session_id) is not str or not expected_session_id
            ):
                raise SupervisorStateError("expected session identity is malformed")
            if loaded_session_id != expected_session_id:
                raise SupervisorStateError("persisted session identity changed")
            self._expected_session_id = expected_session_id
        else:
            self._expected_session_id = loaded_session_id
        self._session_id = loaded_session_id
        self._turn_metrics: list[dict[str, object]] = []
        self.__generation_failure_projection: _GenerationFailureProjection | None = None
        self._autonomous_session_budget: dict[str, object] = {
            "profile": "aichiver-autonomous-session-budget-v2",
            "configured": False,
            "stop_reason": "not_started",
            "stage": "not_started",
        }
        self._assert_candidate()
        self._audit("start")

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
        return self.__generation_failure_projection

    def _record_generation_failure(self, *, phase: str, action: str) -> None:
        if self.__generation_failure_projection is None:
            self.__generation_failure_projection = seal_generation_failure(
                phase=phase,
                action=action,
            )

    def _clear_submit_validation_failure(self) -> None:
        projection = self.__generation_failure_projection
        if (
            projection is not None
            and projection.phase == "submit_validation"
            and projection.action == "host_integrity_error"
        ):
            self.__generation_failure_projection = None

    def _set_autonomous_session_budget(self, metrics: Mapping[str, object]) -> None:
        self._autonomous_session_budget = dict(metrics)

    def build(
        self,
        *,
        prompt: str,
        context: Mapping[str, object] | None = None,
        resume: bool = False,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ) -> ControlEnvelope:
        self._require_active("build")
        validation_revision = bool(
            isinstance(context, Mapping) and "validation_summary" in context
        )
        if resume and not self._session_id:
            raise SupervisorStateError("continuation requires a persisted session")
        if resume:
            prefix = (
                "AUTONOMOUS VALIDATION CONTINUATION: repair the current candidate from the bounded host report, preserve proven work, and submit only after the complete candidate is ready."
                if validation_revision
                else "AUTONOMOUS CONTINUATION: continue in the current candidate using the direct application capabilities."
            )
        else:
            prefix = (
                "AUTONOMOUS WORKSPACE: this working directory is the ordinary writable candidate. The application DSN, raw packfiles, current source/SDK/curated docs/approved knowledge, and unrestricted network/proxy are directly available. SQL effects are real and are not automatically rolled back. Knowledge proposals belong only in AICHIVER_KNOWLEDGE_PROPOSAL_ROOT."
            )
        result = self._turn(
            prompt=f"{prefix}\n\n{prompt}",
            resume=resume,
            validation_revision=validation_revision,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )
        self._assert_candidate()
        return result.envelope  # type: ignore[return-value]

    def submit(self) -> AuthoringSessionState:
        self._require_active("submit")
        self.state.transition(AuthoringStatus.SUBMITTED)
        self._audit("submit")
        return self.state

    def refuse(self, reason: str) -> AuthoringSessionState:
        self._require_active("refuse")
        if type(reason) is not str:
            raise SupervisorStateError("refuse requires a reason")
        normalized = reason.strip()
        if not normalized:
            raise SupervisorStateError("refuse requires a reason")
        self.state.transition(AuthoringStatus.REFUSED, normalized)
        self._audit("refuse")
        return self.state

    def fail(self, event: str) -> None:
        if self.state.status is AuthoringStatus.ACTIVE:
            self.state.transition(AuthoringStatus.FAILED, event)
            self._audit(event)

    def _turn(
        self,
        *,
        prompt: str,
        resume: bool,
        validation_revision: bool,
        timeout_seconds: float | None,
        deadline_monotonic: float | None,
    ) -> AgentTurnResult:
        turn_number = self.run.supervisor_turn_count() + 1
        resume_session = self._session_id if resume else None
        if self._session_identity_enforced:
            persisted = self.run.load_session(self.provider)
            if persisted != self._expected_session_id or self._session_id != persisted:
                raise SupervisorStateError("session identity changed before the turn")
            if resume != (self._expected_session_id is not None):
                raise SupervisorStateError("turn resume mode changed")
        if not resume:
            self._session_id = None
            self.run.discard_session(self.provider)
        kwargs: dict[str, object] = {
            "phase": "authoring",
            "sandbox": "workspace-write",
            "cwd": self.state.candidate_workspace,
            "resume_session": resume_session,
            "prompt": prompt,
            "output_schema": control_envelope_schema(),
            "read_paths": self._direct_access.read_paths,
            "write_paths": self._direct_access.write_paths,
            "authoring_env": dict(self._direct_access.environment),
            "network_enabled": True,
            "network_domains": self._direct_access.network_domains,
            "unix_sockets": self._direct_access.unix_sockets,
            "authoring_handoff": self._authoring_handoff,
            "allow_incomplete_resume": True,
            "validation_revision": validation_revision,
        }
        if _accepts_keyword(self._agent_turn, "authoring_cgroup_root"):
            kwargs["authoring_cgroup_root"] = self._authoring_cgroup_root
        elif self.provider == "codex":
            raise SupervisorStateError("Codex transport lacks cgroup containment")
        if timeout_seconds is not None and _accepts_keyword(self._agent_turn, "timeout"):
            kwargs["timeout"] = timeout_seconds
        if deadline_monotonic is not None and _accepts_keyword(
            self._agent_turn, "deadline_monotonic"
        ):
            kwargs["deadline_monotonic"] = deadline_monotonic
        try:
            result = self._agent_turn(**kwargs)
        except Exception as exc:
            provider_metrics = _mapping(getattr(exc, "metrics", None))
            action = _failure_action(exc, provider_metrics)
            self._record_generation_failure(phase="provider_turn", action=action)
            self._record_turn(
                {
                    "model_invoked": False,
                    **provider_metrics,
                    "turn": turn_number,
                    "phase": "authoring",
                    "action": action,
                    "status": "failed",
                    "error_kind": type(exc).__name__,
                },
                resumed=resume,
            )
            self.fail("turn_failed")
            raise
        self.run.write_input(f"prompt-{turn_number:02d}-authoring.md", prompt)
        if not isinstance(result.envelope, ControlEnvelope):
            self._record_generation_failure(
                phase="provider_turn",
                action="invalid_control_envelope",
            )
            self.fail("invalid_control_envelope")
            raise SupervisorStateError("authoring must return submit or refuse")
        session_id = result.session_id
        if self._session_identity_enforced and (
            type(session_id) is not str
            or not session_id
            or self._expected_session_id is not None
            and session_id != self._expected_session_id
        ):
            self._record_generation_failure(
                phase="provider_turn",
                action="invalid_session_identity",
            )
            self.fail("invalid_session_identity")
            raise SupervisorStateError("authoring session identity changed")
        if session_id:
            self._session_id = session_id
            self._expected_session_id = session_id
            self.run.save_session(self.provider, session_id)
        self._record_turn(
            {
                "turn": turn_number,
                "phase": "authoring",
                **dict(result.metrics),
                "action": result.envelope.action,
                "status": "ok",
            },
            resumed=resume,
        )
        return result

    def _assert_candidate(self) -> None:
        try:
            assert_no_symlinks(self.state.candidate_workspace, label="candidate")
            size = tree_size_bytes(self.state.candidate_workspace)
        except (OSError, PathSafetyError) as exc:
            raise SupervisorStateError("candidate workspace is unsafe") from exc
        if self.max_candidate_bytes is not None and size > self.max_candidate_bytes:
            raise SupervisorStateError("candidate workspace exceeds its byte limit")

    def _require_active(self, action: str) -> None:
        if self.state.status is not AuthoringStatus.ACTIVE:
            raise SupervisorStateError(f"{action} requires active authoring")

    def _record_turn(self, metrics: dict[str, object], *, resumed: bool) -> None:
        self._turn_metrics.append(metrics)
        self.run.append_supervisor_event(
            {
                "event": "turn",
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run.run_id,
                "phase": "authoring",
                "sandbox": "workspace-write",
                "action": metrics.get("action"),
                "resumed": resumed,
                "metrics": metrics,
            }
        )

    def _audit(self, event: str) -> None:
        self.run.append_supervisor_event(
            {
                "event": event,
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run.run_id,
                "target_package_id": self.state.target_package_id,
                "status": self.state.status.value,
            }
        )


def _mapping(value: object) -> dict[str, object]:
    return dict(value) if isinstance(value, Mapping) else {}


def _failure_action(error: Exception, metrics: Mapping[str, object]) -> str:
    if metrics.get("budget_exhausted") is True:
        return "budget_exhausted"
    if metrics.get("provider_stall") is True:
        return "provider_stall"
    if metrics.get("timed_out") is True or isinstance(error, TimeoutError):
        return "timeout"
    return "transport_error"


__all__ = [
    "AgentTurn",
    "AgentTurnResult",
    "AuthoringSessionState",
    "AuthoringStatus",
    "SiteAiAgentSupervisor",
]
