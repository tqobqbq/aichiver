"""Program-side supervisor for a site-ai agent run.

The supervisor owns every hard transition; the agent only *requests* them via its
:class:`ControlEnvelope`. Flow:

  select  — agent runs read-only over the repo + evidence, emits a folder request
  grant   — program validates the target (fail-closed), copies it into a repo-外
            draft, opens an ACTIVE lease, and restarts the agent writable in that
            draft only (resuming the session for context)
  write   — agent freely edits the draft, emits ``finish`` or ``request_switch``
  finish/approve/discard — program lands or drops the draft

The agent invocation (``agent_turn``) and target validation (``validate_target``)
are injected, so the orchestration is unit-tested without spawning a real agent;
the production wiring passes a codex-backed turn and a DB-backed validator.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from uuid import uuid4

from webarchiver.site_ai.agent_lease import ControlEnvelope, FolderRequest, Lease, LeaseState, control_envelope_schema
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.path_safety import path_is_under


class TargetValidationError(RuntimeError):
    """The agent requested a folder the program refuses to grant (fail-closed)."""


class SupervisorStateError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class AgentTurnResult:
    envelope: ControlEnvelope
    session_id: str | None = None


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    folder_key: str
    source_dir: Path | None  # existing folder to copy into the draft; None for a new folder


# agent_turn(*, phase, sandbox, cwd, resume_session, prompt) -> AgentTurnResult
AgentTurn = Callable[..., AgentTurnResult]
# validate_target(request) -> ResolvedTarget   (raises TargetValidationError on refusal)
TargetValidator = Callable[[FolderRequest], ResolvedTarget]


class SiteAiAgentSupervisor:
    def __init__(
        self,
        *,
        run: AgentRun,
        repo_root: str | Path,
        apex_domain_id: int,
        apex_hostname: str,
        agent_turn: AgentTurn,
        validate_target: TargetValidator,
        provider: str = "codex",
        max_draft_bytes: int | None = None,
    ) -> None:
        self.run = run
        self.repo_root = Path(repo_root)
        if path_is_under(self.run.root, self.repo_root):
            raise SupervisorStateError(f"site-ai run root must be outside repository root: {self.run.root}")
        self.apex_domain_id = apex_domain_id
        self.apex_hostname = apex_hostname
        self.provider = provider
        self.max_draft_bytes = max_draft_bytes
        self._agent_turn = agent_turn
        self._validate_target = validate_target
        self._lease: Lease | None = self._restore_lease()
        self._session_id: str | None = self.run.load_session(provider)

    @property
    def lease(self) -> Lease | None:
        return self._lease

    def select(self, *, evidence: dict[str, object], prompt: str) -> ControlEnvelope:
        self.run.ensure_dirs()
        self.run.write_input("evidence.json", json.dumps(evidence, ensure_ascii=False))
        self.run.write_input("control_schema.json", json.dumps(control_envelope_schema(), ensure_ascii=False))
        self.run.write_input("prompt.md", prompt)
        result = self._turn(phase="select", sandbox="read-only", cwd=self.repo_root, prompt=prompt)
        if result.envelope.phase != "select":
            raise SupervisorStateError("select turn must return a select-phase envelope")
        return result.envelope

    def grant(self, envelope: ControlEnvelope) -> Lease:
        if envelope.action != "request_folder" or envelope.folder is None:
            raise SupervisorStateError("grant requires a request_folder envelope")
        if self._lease is not None and not self._lease.is_terminal:
            raise SupervisorStateError("an active lease already exists; switch or finish it first")
        target = self._validate_target(envelope.folder)  # fail-closed: raises to refuse
        lease_id = uuid4().hex
        self.run.acquire_folder_lock(target.folder_key, lease_id=lease_id)
        lease = Lease(
            lease_id=lease_id,
            run_id=self.run.run_id,
            apex_domain_id=self.apex_domain_id,
            apex_hostname=self.apex_hostname,
            folder_key=target.folder_key,
            draft_root="",
            agent_provider=self.provider,
        )
        try:
            draft = self.run.create_draft(target.folder_key, source_dir=target.source_dir)
            self.run.assert_draft_within_limit(target.folder_key, self.max_draft_bytes)
            lease.draft_root = str(draft)
        except Exception:
            self.run.release_folder_lock(target.folder_key, lease_id=lease_id)
            raise
        lease.transition(LeaseState.ACTIVE)
        self._lease = lease
        self._audit("grant", lease)
        return lease

    def write(self, *, prompt: str) -> ControlEnvelope:
        lease = self._require_active("write")
        result = self._turn(
            phase="write", sandbox="workspace-write", cwd=Path(lease.draft_root), prompt=prompt, resume=True
        )
        self.run.assert_draft_within_limit(lease.folder_key, self.max_draft_bytes)
        return result.envelope

    def switch(self, envelope: ControlEnvelope) -> Lease:
        if envelope.action != "request_switch" or envelope.switch_target is None:
            raise SupervisorStateError("switch requires a request_switch envelope")
        old = self._require_active("switch")
        old.transition(LeaseState.REVOKED)
        self.run.release_folder_lock(old.folder_key, lease_id=old.lease_id)
        self._audit("revoke", old)
        # Reuse the grant path for the new target (a folder request carries the same shape).
        return self.grant(ControlEnvelope(phase="select", action="request_folder", reason="switch", folder=envelope.switch_target))

    def finish(self) -> Lease:
        lease = self._require_active("finish")
        lease.transition(LeaseState.FINISHED)
        self._audit("finish", lease)
        return lease

    def approve(self) -> Lease:
        lease = self._lease
        if lease is None or lease.state is not LeaseState.FINISHED:
            raise SupervisorStateError("approve requires a finished lease")
        lease.transition(LeaseState.APPROVED)
        self.run.release_folder_lock(lease.folder_key, lease_id=lease.lease_id)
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

    def _turn(self, *, phase: str, sandbox: str, cwd: Path, prompt: str, resume: bool = False) -> AgentTurnResult:
        result = self._agent_turn(
            phase=phase,
            sandbox=sandbox,
            cwd=cwd,
            resume_session=self._session_id if resume else None,
            prompt=prompt,
            output_schema=control_envelope_schema(),
        )
        if result.session_id:
            self._session_id = result.session_id
            self.run.save_session(self.provider, result.session_id)
        return result

    def _require_active(self, action: str) -> Lease:
        if self._lease is None or self._lease.state is not LeaseState.ACTIVE:
            raise SupervisorStateError(f"{action} requires an active lease")
        return self._lease

    def _restore_lease(self) -> Lease | None:
        event = self.run.latest_lease_event()
        if not isinstance(event, dict):
            return None
        state_value = event.get("state")
        if state_value not in {LeaseState.ACTIVE.value, LeaseState.FINISHED.value}:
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
            agent_provider=self.provider,
        )
        lease.state = LeaseState(state_value)
        return lease

    def _audit(self, event: str, lease: Lease) -> None:
        self.run.append_audit(
            {
                "event": event,
                "lease_id": lease.lease_id,
                "folder_key": lease.folder_key,
                "state": lease.state.value,
                "apex_hostname": lease.apex_hostname,
            }
        )


@dataclass(frozen=True, slots=True)
class SessionOutcome:
    decision: str  # "no_write" | "finished"
    envelope: ControlEnvelope
    lease: Lease | None


def drive_agent_session(
    supervisor: SiteAiAgentSupervisor,
    *,
    evidence: dict[str, object],
    select_prompt: str,
    write_prompt: str,
    max_switches: int = 3,
) -> SessionOutcome:
    """Run the standard supervised flow to a finished (review-ready) lease.

    select -> (no_write | request_folder) -> grant -> write* -> finish, honouring
    up to ``max_switches`` mid-run scope switches. The finished draft + lease are
    returned for the program's diff/trial/human-review gate; nothing is promoted
    here.
    """
    envelope = supervisor.select(evidence=evidence, prompt=select_prompt)
    if envelope.action == "no_write":
        return SessionOutcome(decision="no_write", envelope=envelope, lease=None)
    if envelope.action != "request_folder":
        raise SupervisorStateError(f"select returned unexpected action: {envelope.action}")

    supervisor.grant(envelope)
    switches = 0
    while True:
        result = supervisor.write(prompt=write_prompt)
        if result.action == "finish":
            lease = supervisor.finish()
            return SessionOutcome(decision="finished", envelope=result, lease=lease)
        if result.action == "request_switch":
            if switches >= max_switches:
                raise SupervisorStateError(f"exceeded max scope switches ({max_switches})")
            switches += 1
            supervisor.switch(result)
            continue
        raise SupervisorStateError(f"write returned unexpected action: {result.action}")
