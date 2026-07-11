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
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable
from uuid import uuid4

from webarchiver.site_ai.agent_lease import ControlEnvelope, FolderRequest, Lease, LeaseState, control_envelope_schema
from webarchiver.site_ai.agent_run import AgentRun, AgentRunError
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
    source_dir: Path | None  # existing package to copy into the draft; None for a new package
    target_script_id: int | None = None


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

    def select(self, *, prompt: str, context: dict[str, object] | None = None) -> ControlEnvelope:
        self.run.ensure_dirs()
        self.run.write_input("control_schema.json", json.dumps(control_envelope_schema(), ensure_ascii=False))
        select_prompt = (
            f"{prompt}\n\nApex: {self.apex_hostname} (apex_id={self.apex_domain_id}). "
            "Use the webarchiver MCP tools (list_tools -> describe_tool -> call_tool) to explore this apex's "
            "URLs, captures, artifacts, and induced page template before deciding — there is no pre-baked evidence file."
        )
        if context:
            select_prompt += f"\n\nContext (JSON): {json.dumps(context, ensure_ascii=False)}"
        self.run.write_input("prompt.md", select_prompt)
        result = self._turn(phase="select", sandbox="read-only", cwd=self.repo_root, prompt=select_prompt)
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
            target_script_id=target.target_script_id,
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
        # No add_dirs on the write turn: under workspace-write/acceptEdits an --add-dir is WRITABLE,
        # which must never widen the agent's scope beyond its draft. Read-only queries go through the
        # MCP tools; resume preserves the select-phase context.
        result = self._turn(
            phase="write",
            sandbox="workspace-write",
            cwd=Path(lease.draft_root),
            prompt=f"{self._handoff(lease)}\n\n{prompt}",
            resume=True,
        )
        self.run.assert_draft_within_limit(lease.folder_key, self.max_draft_bytes)
        return result.envelope

    def _handoff(self, lease: Lease) -> str:
        """Compact resume handoff: the new writable scope + current lease (§4.2/§9.2)."""
        if lease.target_script_id is None:
            artifact_rule = "This is a new package; its first numbered crawler may be 0.py."
        else:
            used = {
                int(path.stem)
                for path in Path(lease.draft_root).glob("*.py")
                if path.stem.isdigit()
            }
            next_number = 0
            while next_number in used:
                next_number += 1
            artifact_rule = (
                "This is an existing append-only target: do not modify or return any existing numbered "
                f"crawler/codec. Create a new unused pair; the next available pair is {next_number}.py "
                f"and {next_number}.codec.html."
            )
        return (
            "HANDOFF — your ONLY writable scope is this draft folder: "
            f"{lease.draft_root}\n"
            f"Lease: folder_key={lease.folder_key}, target_script_id={lease.target_script_id}, "
            f"apex={lease.apex_hostname} (#{lease.apex_domain_id}), state={lease.state.value}. "
            f"{artifact_rule} "
            "Use the webarchiver MCP tools for any further read-only queries."
        )

    def switch(self, envelope: ControlEnvelope) -> Lease:
        if envelope.action != "request_switch" or envelope.switch_target is None:
            raise SupervisorStateError("switch requires a request_switch envelope")
        old = self._require_active("switch")
        old.transition(LeaseState.REVOKED)
        self.run.release_folder_lock(old.folder_key, lease_id=old.lease_id)
        self.run.discard_draft(old.folder_key)  # don't leak the abandoned draft
        self._session_id = None  # fresh restart for the new scope (§9.4), not the old session
        self._audit("revoke", old)
        # Reuse the grant path for the new target (a folder request carries the same shape).
        return self.grant(ControlEnvelope(phase="select", action="request_folder", reason="switch", folder=envelope.switch_target))

    def finish(self) -> Lease:
        lease = self._require_active("finish")
        lease.transition(LeaseState.FINISHED)
        # The cross-run folder lock's job ends at generation finish; the DB
        # pending-package guard blocks re-generation while the candidate awaits review.
        self.run.release_folder_lock(lease.folder_key, lease_id=lease.lease_id)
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

    def _mcp_env(self) -> dict[str, str]:
        """Per-run env for the agent's MCP tool server (apex scope + the low-privilege DB DSN)."""
        from webarchiver.ai.cli_runtime import site_ai_agent_env

        return {
            "WEBARCHIVER_SITE_AI_MCP_APEX_ID": str(self.apex_domain_id),
            "WEBARCHIVER_SITE_AI_MCP_APEX_HOSTNAME": self.apex_hostname,
            "WEBARCHIVER_DATABASE_URL": site_ai_agent_env().get("WEBARCHIVER_DATABASE_URL", ""),
        }

    def _turn(self, *, phase: str, sandbox: str, cwd: Path, prompt: str, resume: bool = False, add_dirs: list[str] | None = None) -> AgentTurnResult:
        result = self._agent_turn(
            phase=phase,
            sandbox=sandbox,
            cwd=cwd,
            resume_session=self._session_id if resume else None,
            prompt=prompt,
            output_schema=control_envelope_schema(),
            add_dirs=add_dirs,
            mcp_env=self._mcp_env(),
        )
        if result.session_id:
            self._session_id = result.session_id
            self.run.save_session(self.provider, result.session_id)
        self.run.append_supervisor_event(
            {
                "event": "turn",
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run.run_id,
                "phase": phase,
                "sandbox": sandbox,
                "action": result.envelope.action,
                "resumed": bool(resume and self._session_id),
            }
        )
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
            target_script_id=_optional_non_negative_int(event.get("target_script_id")),
            agent_provider=self.provider,
        )
        lease.state = LeaseState(state_value)
        return lease

    def _audit(self, event: str, lease: Lease) -> None:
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
            }
        )


def _optional_non_negative_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


@dataclass(frozen=True, slots=True)
class SessionOutcome:
    decision: str  # "no_write" | "finished"
    envelope: ControlEnvelope
    lease: Lease | None


def _lease_summary(lease: Lease | None) -> dict[str, object] | None:
    if lease is None:
        return None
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


def _finalize_session(supervisor: "SiteAiAgentSupervisor", outcome: SessionOutcome) -> SessionOutcome:
    """Persist the run-dir decision/outcome artifacts (design §11)."""
    supervisor.run.write_output(
        "decision.json", json.dumps(outcome.envelope.model_dump(mode="json"), ensure_ascii=False, indent=2)
    )
    supervisor.run.write_output(
        "final.json",
        json.dumps(
            {"decision": outcome.decision, "lease": _lease_summary(outcome.lease)}, ensure_ascii=False, indent=2
        ),
    )
    return outcome


def _repick_prompt(select_prompt: str, reason: str) -> str:
    return (
        f"{select_prompt}\n\nYour previous folder request was REFUSED: {reason}. "
        "Pick a different folder (existing/new/package/apex) or return no_write."
    )


def drive_agent_session(
    supervisor: SiteAiAgentSupervisor,
    *,
    select_prompt: str,
    write_prompt: str,
    context: dict[str, object] | None = None,
    max_switches: int = 3,
    max_repicks: int = 2,
) -> SessionOutcome:
    """Run the standard supervised flow to a finished (review-ready) lease.

    select -> (no_write | request_folder) -> grant -> write* -> finish, honouring
    up to ``max_switches`` mid-run scope switches and re-prompting the agent up to
    ``max_repicks`` times when a folder request is refused (fail-closed: a refusal
    never grants, the agent is restarted with the reason to re-pick — §9.2). The
    finished draft + lease are returned for the program's diff/trial/human-review
    gate; nothing is promoted here.
    """
    envelope = supervisor.select(prompt=select_prompt, context=context)
    repicks = 0
    while True:
        if envelope.action == "no_write":
            return _finalize_session(supervisor, SessionOutcome(decision="no_write", envelope=envelope, lease=None))
        if envelope.action != "request_folder":
            raise SupervisorStateError(f"select returned unexpected action: {envelope.action}")
        try:
            supervisor.grant(envelope)
            break
        except (TargetValidationError, AgentRunError) as exc:
            if repicks >= max_repicks:
                raise
            repicks += 1
            envelope = supervisor.select(prompt=_repick_prompt(select_prompt, str(exc)), context=context)

    switches = 0
    while True:
        result = supervisor.write(prompt=write_prompt)
        if result.action == "finish":
            lease = supervisor.finish()
            return _finalize_session(supervisor, SessionOutcome(decision="finished", envelope=result, lease=lease))
        if result.action == "request_switch":
            if switches >= max_switches:
                raise SupervisorStateError(f"exceeded max scope switches ({max_switches})")
            switches += 1
            supervisor.switch(result)
            continue
        raise SupervisorStateError(f"write returned unexpected action: {result.action}")
