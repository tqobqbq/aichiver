"""Program-side supervisor for a site-ai agent run.

The supervisor owns every hard transition; the agent only *requests* them via its
:class:`ControlEnvelope`. Flow:

  select  — agent runs read-only over the repo + evidence, emits a folder request
  grant   — program validates the target (fail-closed), copies it into a repo-外
            draft, opens an ACTIVE lease, and starts the agent writable in that
            draft only
  write   — agent edits the draft, then finishes, switches target, or requests one fresh continuation
  finish/approve/discard — program lands or drops the draft

The agent invocation (``agent_turn``) and target validation (``validate_target``)
are injected, so the orchestration is unit-tested without spawning a real agent;
the production wiring passes a codex-backed turn and a DB-backed validator.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable
from uuid import uuid4

from webarchiver.runtime_safety import sqlalchemy_cext_disabled_env
from webarchiver.site_ai.agent_lease import (
    ControlEnvelope,
    FinishArtifacts,
    FolderRequest,
    Lease,
    LeaseState,
    control_envelope_schema,
)
from webarchiver.site_ai.agent_run import AgentRun, AgentRunError
from webarchiver.site_ai.path_safety import path_is_under
from webarchiver.site_ai.tool_catalog import SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME


class TargetValidationError(RuntimeError):
    """The agent requested a folder the program refuses to grant (fail-closed)."""


class SupervisorStateError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class AgentTurnResult:
    envelope: ControlEnvelope
    session_id: str | None = None
    metrics: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    folder_key: str
    source_dir: Path | None  # existing package to copy into the draft; None for a new package
    target_script_id: int | None = None


# agent_turn(*, phase, sandbox, cwd, resume_session, prompt) -> AgentTurnResult
AgentTurn = Callable[..., AgentTurnResult]
# validate_target(request) -> ResolvedTarget   (raises TargetValidationError on refusal)
TargetValidator = Callable[[FolderRequest], ResolvedTarget]
FinishValidator = Callable[[Lease, ControlEnvelope], dict[str, object]]
SelectValidator = Callable[[ControlEnvelope], None]
WriteLeaseBootstrapper = Callable[[Lease, str], str]


# For protocol retries these tools imply authoring even if the final draft snapshot is
# unchanged; commands and inspection/validation tools are judged by that snapshot.
_WRITE_PERSISTENT_AUTHORING_TOOL_NAMES = frozenset(
    {
        "induce_page_codec",
        "merge_page_codecs",
        "file_change",
    }
)
# A false no_write after any substantive write-phase progress is a different failure
# mode, so its existing retry gate remains deliberately broader.
_WRITE_PROGRESS_TOOL_NAMES = _WRITE_PERSISTENT_AUTHORING_TOOL_NAMES | frozenset(
    {
        "assert_codec",
        "validate_codec",
        "render_codec_preview",
        "profile_codec_holes",
        "scan_codec_relations",
        "command_execution",
    }
)
_SELECT_ACTIONS = ("request_folder", "no_write")
_WRITE_ACTIONS = ("finish", "request_switch", "request_restart")
_WRITE_ACTIONS_AFTER_RESTART = ("finish", "request_switch")
_REPAIR_ACTIONS = ("finish",)
_CODEC_INDUCTION_TOOL_NAMES = frozenset(
    {"induce_page_codec", "merge_page_codecs"}
)


def _is_invalid_control_envelope_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return "invalid control envelope" in message or (
        "validation error" in message and "controlenvelope" in message
    )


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
        self._write_pair_number: int | None = None
        self._lease: Lease | None = self._restore_lease()
        self._session_id: str | None = self.run.load_session(provider)
        self._turn_metrics: list[dict[str, object]] = []
        self._select_protocol_retry_count = 0
        self._repair_protocol_retry_count = 0
        self._write_protocol_retry_count = 0
        self._write_no_write_retry_count = 0
        self._write_stall_retry_count = self.run.supervisor_event_count(
            "write_stall_retry"
        )
        self._write_restart_count = self.run.supervisor_event_count("write_restart")
        self._draft_baseline: tuple[tuple[str, str, int, str], ...] | None = None
        self._write_baseline: tuple[tuple[str, str, int, str], ...] | None = None
        self._write_bootstrap_lease_id: str | None = None

    @property
    def lease(self) -> Lease | None:
        return self._lease

    @property
    def turn_metrics(self) -> tuple[dict[str, object], ...]:
        return tuple(self._turn_metrics)

    @property
    def select_protocol_retry_count(self) -> int:
        return self._select_protocol_retry_count

    @property
    def repair_protocol_retry_count(self) -> int:
        return self._repair_protocol_retry_count

    @property
    def write_protocol_retry_count(self) -> int:
        return self._write_protocol_retry_count

    @property
    def write_no_write_retry_count(self) -> int:
        return self._write_no_write_retry_count

    @property
    def write_stall_retry_count(self) -> int:
        return self._write_stall_retry_count

    @property
    def write_restart_count(self) -> int:
        return self._write_restart_count

    def record_select_protocol_retry(self, exc: Exception) -> None:
        self._select_protocol_retry_count += 1
        failed_turn = self._turn_metrics[-1].get("turn") if self._turn_metrics else None
        self.run.append_supervisor_event(
            {
                "event": "select_protocol_retry",
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run.run_id,
                "attempt": self._select_protocol_retry_count,
                "failed_turn": failed_turn,
                "reason": str(exc)[:500],
                "fresh_session": True,
            }
        )

    def record_repair_protocol_retry(self, exc: Exception) -> None:
        self._repair_protocol_retry_count += 1
        failed_turn = self._turn_metrics[-1].get("turn") if self._turn_metrics else None
        self.run.append_supervisor_event(
            {
                "event": "repair_protocol_retry",
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run.run_id,
                "repair_protocol_retry_count": self._repair_protocol_retry_count,
                "failed_turn": failed_turn,
                "reason": str(exc)[:500],
                "fresh_session": True,
                "mcp_phase": "repair",
            }
        )

    def select(
        self,
        *,
        prompt: str,
        context: dict[str, object] | None = None,
        evidence_preloaded: bool = False,
    ) -> ControlEnvelope:
        self.run.ensure_dirs()
        self.run.write_input(
            "control_schema.json",
            json.dumps(
                control_envelope_schema(phase="select", actions=_SELECT_ACTIONS),
                ensure_ascii=False,
            ),
        )
        evidence_rule = (
            "The supervisor already attached bounded stored evidence; do not call tools in SELECT."
            if evidence_preloaded
            else (
                f"Call the direct MCP {SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME} tool first. It returns compact "
                "stored URL and capture evidence in one call; use progressive meta-tools only if needed."
            )
        )
        select_prompt = (
            f"{prompt}\n\nApex: {self.apex_hostname} (apex_id={self.apex_domain_id}). "
            f"{evidence_rule} Codec induction belongs to the write phase."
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
            write_pair_number = _next_numbered_pair(draft)
            draft_baseline = self._draft_snapshot(draft)
        except Exception:
            self.run.release_folder_lock(target.folder_key, lease_id=lease_id)
            raise
        lease.transition(LeaseState.ACTIVE)
        self._lease = lease
        self._draft_baseline = draft_baseline
        self._write_baseline = draft_baseline
        self._write_bootstrap_lease_id = None
        self._write_pair_number = write_pair_number
        self._audit(
            "grant",
            lease,
            extra={"write_pair_number": write_pair_number},
        )
        return lease

    def checkpoint_write_baseline(self) -> None:
        """Freeze one completed deterministic bootstrap for this lease."""
        lease = self._require_active("checkpoint_write_baseline")
        if self._write_bootstrap_lease_id == lease.lease_id:
            raise SupervisorStateError(
                "write bootstrap may run only once for each lease"
            )
        self.run.assert_draft_within_limit(lease.folder_key, self.max_draft_bytes)
        self._write_baseline = self._draft_snapshot(Path(lease.draft_root))
        self._write_bootstrap_lease_id = lease.lease_id
        self.run.append_supervisor_event(
            {
                "event": "write_baseline",
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run.run_id,
                "lease_id": lease.lease_id,
                "folder_key": lease.folder_key,
                "entry_count": len(self._write_baseline),
            }
        )

    def write(
        self,
        *,
        prompt: str,
        repair_artifacts: FinishArtifacts | None = None,
        fresh_session: bool = False,
    ) -> ControlEnvelope:
        lease = self._require_active("write")
        return self._write_turn(
            lease=lease,
            prompt=prompt,
            repair_artifacts=repair_artifacts,
            fresh_session=fresh_session,
        )

    def retry_write_protocol_if_safe(
        self,
        *,
        error: Exception,
        prompt: str,
        repair_artifacts: FinishArtifacts | None,
        restart_request: ControlEnvelope | None = None,
    ) -> ControlEnvelope | None:
        """Fresh-retry one untouched write after a pure envelope failure."""
        lease = self._require_active("retry_write_protocol")
        if not self._can_retry_write_protocol(
            lease=lease,
            error=error,
            repair_artifacts=repair_artifacts,
            restart_request=restart_request,
        ):
            return None
        self._write_protocol_retry_count = 1
        failed_turn = self._turn_metrics[-1].get("turn")
        self.run.append_supervisor_event(
            {
                "event": "write_protocol_retry",
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run.run_id,
                "write_protocol_retry_count": self._write_protocol_retry_count,
                "failed_turn": failed_turn,
                "reason": str(error)[:500],
                "fresh_session": True,
                "mcp_phase": "author",
                "lease_id": lease.lease_id,
                "folder_key": lease.folder_key,
            }
        )
        return self._write_turn(
            lease=lease,
            prompt=prompt,
            repair_artifacts=None,
            fresh_session=True,
        )

    def retry_write_no_write_if_safe(
        self,
        *,
        previous: ControlEnvelope,
        prompt: str,
        repair_artifacts: FinishArtifacts | None,
    ) -> ControlEnvelope | None:
        """Fresh-retry one false write refusal only before any authoring progress."""
        lease = self._require_active("retry_write_no_write")
        if previous.phase != "write" or previous.action != "no_write":
            raise SupervisorStateError("write no_write retry requires a write-phase no_write envelope")
        if (
            repair_artifacts is not None
            or self._write_no_write_retry_count
            or not self._grant_started_empty()
            or not self._draft_matches_write_baseline(lease)
            or self._last_write_has_authoring_evidence()
        ):
            return None
        self._write_no_write_retry_count = 1
        try:
            return self._write_turn(
                lease=lease,
                prompt=prompt,
                repair_artifacts=None,
                fresh_session=True,
            )
        finally:
            self.run.append_supervisor_event(
                {
                    "event": "write_no_write_retry",
                    "ts": datetime.now(UTC).isoformat(),
                    "run_id": self.run.run_id,
                    "write_no_write_retry_count": self._write_no_write_retry_count,
                    "reason": (previous.reason or "")[:300],
                    "fresh_session": True,
                }
            )

    def retry_write_stall_if_safe(
        self,
        *,
        previous: ControlEnvelope,
        prompt: str,
        repair_artifacts: FinishArtifacts | None,
    ) -> ControlEnvelope | None:
        """Fresh-retry one false finish that left the bootstrap draft untouched."""
        lease = self._require_active("retry_write_stall")
        if previous.phase != "write" or previous.action != "finish":
            raise SupervisorStateError(
                "write stall retry requires a write-phase finish envelope"
            )
        if (
            self._write_stall_retry_count
            or not self.write_finish_is_stalled(
                previous,
                repair_artifacts=repair_artifacts,
            )
        ):
            return None
        self._write_stall_retry_count = 1
        try:
            return self._write_turn(
                lease=lease,
                prompt=prompt,
                repair_artifacts=None,
                fresh_session=True,
            )
        finally:
            self.run.append_supervisor_event(
                {
                    "event": "write_stall_retry",
                    "ts": datetime.now(UTC).isoformat(),
                    "run_id": self.run.run_id,
                    "write_stall_retry_count": self._write_stall_retry_count,
                    "reason": (previous.reason or "")[:300],
                    "fresh_session": True,
                    "lease_id": lease.lease_id,
                    "folder_key": lease.folder_key,
                }
            )

    def write_finish_is_stalled(
        self,
        previous: ControlEnvelope,
        *,
        repair_artifacts: FinishArtifacts | None,
    ) -> bool:
        lease = self._require_active("inspect_write_stall")
        return (
            previous.phase == "write"
            and previous.action == "finish"
            and repair_artifacts is None
            and self._draft_matches_write_baseline(lease)
            and not self._last_write_used_any(_WRITE_PERSISTENT_AUTHORING_TOOL_NAMES)
        )

    def restart_write(
        self,
        *,
        previous: ControlEnvelope,
        repair_artifacts: FinishArtifacts | None,
        write_prompt: str,
    ) -> ControlEnvelope:
        """Continue one intact draft in a fresh write session without changing scope."""
        lease = self._require_active("restart_write")
        if previous.phase != "write" or previous.action != "request_restart":
            raise SupervisorStateError("restart_write requires a write-phase request_restart envelope")
        if repair_artifacts is not None:
            raise SupervisorStateError("request_restart is unavailable during validation repair")
        if self._write_restart_count:
            raise SupervisorStateError("exceeded max write restarts (1)")
        self.run.assert_draft_within_limit(lease.folder_key, self.max_draft_bytes)
        current_snapshot = self._draft_snapshot(Path(lease.draft_root))
        current_by_path = {entry[0]: entry[1:] for entry in current_snapshot}
        if self._draft_baseline is None:
            raise SupervisorStateError("request_restart requires the original grant baseline")
        baseline_by_path = {entry[0]: entry[1:] for entry in self._draft_baseline}
        changed_baseline = sorted(
            relative
            for relative, signature in baseline_by_path.items()
            if current_by_path.get(relative) != signature
        )
        if changed_baseline:
            raise SupervisorStateError(
                "request_restart requires an unchanged grant baseline; modified or missing: "
                + ", ".join(changed_baseline[:12])
            )
        existing_codecs = sorted(
            relative
            for relative, signature in current_by_path.items()
            if relative.endswith(".codec.html") and signature[0] == "file"
        )
        bootstrap_codecs = sorted(
            relative
            for relative, kind, _mode, _digest in self._write_baseline or ()
            if relative.endswith(".codec.html") and kind == "file"
        )
        missing_bootstrap_codecs = sorted(set(bootstrap_codecs) - set(existing_codecs))
        if missing_bootstrap_codecs:
            raise SupervisorStateError(
                "request_restart must preserve completed bootstrap codecs: "
                + ", ".join(missing_bootstrap_codecs[:12])
            )
        authored_codecs = sorted(
            relative
            for relative in existing_codecs
            if baseline_by_path.get(relative) != current_by_path[relative]
        )
        baseline_codecs = sorted(set(existing_codecs) - set(authored_codecs))
        protected_codec_signatures = {
            relative: current_by_path[relative]
            for relative in existing_codecs
        }
        self._write_restart_count = 1
        previous_turn = self._turn_metrics[-1].get("turn") if self._turn_metrics else None
        self.run.append_supervisor_event(
            {
                "event": "write_restart",
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run.run_id,
                "write_restart_count": self._write_restart_count,
                "previous_turn": previous_turn,
                "reason": (previous.reason or "")[:500],
                "fresh_session": True,
                "mcp_phase": "author",
                "lease_id": lease.lease_id,
                "folder_key": lease.folder_key,
                "draft_root": lease.draft_root,
                "existing_codecs": existing_codecs,
                "authored_codecs": authored_codecs,
            }
        )
        result = self._write_turn(
            lease=lease,
            prompt=_write_restart_prompt(
                write_prompt,
                authored_codecs,
                baseline_codecs,
            ),
            repair_artifacts=None,
            fresh_session=True,
        )
        post_by_path = {
            entry[0]: entry[1:]
            for entry in self._draft_snapshot(Path(lease.draft_root))
        }
        changed_codecs = sorted(
            relative
            for relative, signature in protected_codec_signatures.items()
            if post_by_path.get(relative) != signature
        )
        if changed_codecs:
            raise SupervisorStateError(
                "restart continuation must preserve completed codecs: "
                + ", ".join(changed_codecs[:12])
            )
        post_codec_paths = sorted(
            relative
            for relative, signature in post_by_path.items()
            if relative.endswith(".codec.html") and signature[0] == "file"
        )
        if post_codec_paths != existing_codecs:
            raise SupervisorStateError(
                "restart continuation must not add or replace codec paths"
            )
        if self._last_write_used_any(_CODEC_INDUCTION_TOOL_NAMES):
            raise SupervisorStateError(
                "restart continuation must reuse authored codecs; re-induction is forbidden"
            )
        return result

    def _write_turn(
        self,
        *,
        lease: Lease,
        prompt: str,
        repair_artifacts: FinishArtifacts | None,
        fresh_session: bool,
    ) -> ControlEnvelope:
        # No add_dirs on the write turn: under workspace-write/acceptEdits an --add-dir is WRITABLE,
        # which must never widen the agent's scope beyond its draft. Read-only queries go through the
        # MCP tools. Phase/tool-surface transitions start fresh; bounded repair,
        # restart, and protocol/false-refusal retries are also explicitly fresh.
        handoff = (
            self._repair_handoff(lease, repair_artifacts)
            if repair_artifacts is not None
            else self._handoff(lease)
        )
        result = self._turn(
            phase="write",
            mcp_phase="repair" if repair_artifacts is not None else "author",
            sandbox="workspace-write",
            cwd=Path(lease.draft_root),
            prompt=f"{handoff}\n\n{prompt}",
            resume=not fresh_session,
        )
        self.run.assert_draft_within_limit(lease.folder_key, self.max_draft_bytes)
        if repair_artifacts is not None and result.envelope.action == "finish":
            self._assert_repair_declaration(repair_artifacts, result.envelope.artifacts)
        return result.envelope

    def _last_write_has_authoring_evidence(self) -> bool:
        for metrics in reversed(self._turn_metrics):
            if metrics.get("phase") != "write":
                continue
            counts = metrics.get("tool_name_counts")
            if not isinstance(counts, dict):
                return False
            return any(
                isinstance(counts.get(name), int) and int(counts[name]) > 0
                for name in _WRITE_PROGRESS_TOOL_NAMES
            )
        return False

    def _last_write_used_any(self, names: frozenset[str]) -> bool:
        for metrics in reversed(self._turn_metrics):
            if metrics.get("phase") != "write":
                continue
            counts = metrics.get("tool_name_counts")
            return isinstance(counts, Mapping) and any(
                isinstance(counts.get(name), int) and int(counts[name]) > 0
                for name in names
            )
        return False

    def _can_retry_write_protocol(
        self,
        *,
        lease: Lease,
        error: Exception,
        repair_artifacts: FinishArtifacts | None,
        restart_request: ControlEnvelope | None,
    ) -> bool:
        if (
            repair_artifacts is not None
            or self._write_protocol_retry_count
            or not _is_invalid_control_envelope_error(error)
        ):
            return False
        write_turns = [
            metrics for metrics in self._turn_metrics
            if metrics.get("phase") == "write"
        ]
        expected_turns = 2 if restart_request is not None else 1
        if (
            len(write_turns) != expected_turns
            or write_turns[-1] is not self._turn_metrics[-1]
            or (
                restart_request is not None
                and (
                    restart_request.phase != "write"
                    or restart_request.action != "request_restart"
                    or self._write_restart_count != 1
                )
            )
        ):
            return False
        failed = write_turns[-1]
        counts = failed.get("tool_name_counts")
        if (
            failed.get("action") != "invalid_envelope"
            or failed.get("status") != "failed"
            or not isinstance(counts, Mapping)
            or any(
                isinstance(counts.get(name), int) and int(counts[name]) > 0
                for name in _WRITE_PERSISTENT_AUTHORING_TOOL_NAMES
            )
        ):
            return False
        return self._draft_matches_write_baseline(lease)

    def _draft_matches_grant(self, lease: Lease) -> bool:
        if self._draft_baseline is None:
            return False
        return self._draft_matches_snapshot(lease, self._draft_baseline)

    def _grant_started_empty(self) -> bool:
        return self._draft_baseline is not None and len(self._draft_baseline) == 1

    def _draft_matches_write_baseline(self, lease: Lease) -> bool:
        if self._write_baseline is None:
            return False
        return self._draft_matches_snapshot(lease, self._write_baseline)

    def _draft_matches_snapshot(
        self,
        lease: Lease,
        snapshot: tuple[tuple[str, str, int, str], ...],
    ) -> bool:
        try:
            self.run.assert_draft_within_limit(
                lease.folder_key,
                self.max_draft_bytes,
            )
            return self._draft_snapshot(Path(lease.draft_root)) == snapshot
        except (AgentRunError, OSError):
            return False

    def _active_draft_snapshot(self) -> tuple[tuple[str, str, int, str], ...]:
        lease = self._require_active("snapshot_draft")
        self.run.assert_draft_within_limit(lease.folder_key, self.max_draft_bytes)
        return self._draft_snapshot(Path(lease.draft_root))

    @staticmethod
    def _draft_snapshot(root: Path) -> tuple[tuple[str, str, int, str], ...]:
        if root.is_symlink() or not root.is_dir():
            raise OSError(f"draft root must be a real directory: {root}")
        entries: list[tuple[str, str, int, str]] = [
            (".", "dir", root.stat(follow_symlinks=False).st_mode, "")
        ]
        for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
            relative = path.relative_to(root).as_posix()
            mode = path.stat(follow_symlinks=False).st_mode
            if path.is_symlink():
                entries.append((relative, "symlink", mode, str(path.readlink())))
            elif path.is_dir():
                entries.append((relative, "dir", mode, ""))
            elif path.is_file():
                entries.append(
                    (relative, "file", mode, hashlib.sha256(path.read_bytes()).hexdigest())
                )
            else:
                entries.append((relative, "other", mode, ""))
        return tuple(entries)

    def _handoff(self, lease: Lease) -> str:
        """Compact resume handoff: the new writable scope + current lease (§4.2/§9.2)."""
        next_number = (
            self._write_pair_number
            if getattr(self, "_lease", None) is lease
            and getattr(self, "_write_pair_number", None) is not None
            else _next_numbered_pair(Path(lease.draft_root))
        )
        if lease.target_script_id is None:
            artifact_rule = (
                "This is a new package; the next available pair is "
                f"{next_number}.py and {next_number}.codec.html."
            )
        else:
            artifact_rule = (
                "This is an existing append-only target: do not modify or return any existing numbered "
                f"crawler/codec. Create a new unused pair; the next available pair is {next_number}.py "
                f"and {next_number}.codec.html."
            )
        restart_rule = (
            "The one request_restart allowance is already consumed and unavailable;"
            if getattr(self, "_write_restart_count", 0)
            else (
                "request_restart is only for local authoring-transport failure with this same "
                "target and payload_json={};"
            )
        )
        bootstrap_rule = (
            "The deterministic codec bootstrap for this lease is complete; reuse its codec and never "
            "induce, merge, replace, or renumber it."
            if getattr(self, "_write_bootstrap_lease_id", None) == lease.lease_id
            else (
                "Codec induction is outside the author phase; preserve and reuse any supplied codec, "
                "and never induce or merge one here."
            )
        )
        return (
            "HANDOFF — your ONLY writable scope is this draft folder: "
            f"{lease.draft_root}\n"
            f"Lease: folder_key={lease.folder_key}, target_script_id={lease.target_script_id}, "
            f"apex={lease.apex_hostname} (#{lease.apex_domain_id}), state={lease.state.value}. "
            f"{artifact_rule} {bootstrap_rule} "
            "Use the webarchiver MCP tools for any further read-only queries. "
            f"{restart_rule} "
            "request_switch is only for a different target and requires one complete FolderRequest."
        )

    def _repair_handoff(self, lease: Lease, artifacts: FinishArtifacts) -> str:
        """Self-contained, non-conflicting handoff for an in-place validation repair."""
        declaration = json.dumps(
            artifacts.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        authored_files = [
            *artifacts.scripts,
            *artifacts.codecs,
            artifacts.router,
            *(["plans.py"] if artifacts.plans else []),
        ]
        return (
            "VALIDATION REPAIR HANDOFF — your ONLY writable scope remains this draft folder: "
            f"{lease.draft_root}\n"
            f"Lease: folder_key={lease.folder_key}, target_script_id={lease.target_script_id}, "
            f"apex={lease.apex_hostname} (#{lease.apex_domain_id}), state={lease.state.value}. "
            "Repair only the previously authored files in place: "
            f"{json.dumps(authored_files, ensure_ascii=False, separators=(',', ':'))}. "
            "Do not re-induce, create a new numbered pair, or edit any other file. The program supplied "
            "complete bounded repair targets; do not profile, scan, read guides, fetch HTML, or use shell. "
            "Apply one focused file patch, preserving unrelated literals, then return a finish envelope "
            "with exactly this unchanged artifacts "
            f"object (including supersedes): {declaration}. Use the webarchiver MCP tools for any "
            "further read-only queries only when the repair prompt explicitly names one."
        )

    @staticmethod
    def _assert_repair_declaration(
        previous: FinishArtifacts,
        current: FinishArtifacts | None,
    ) -> None:
        if current != previous:
            raise SupervisorStateError(
                "validation repair finish must preserve the previous authored "
                "files, plans, and supersedes declaration"
            )

    def switch(self, envelope: ControlEnvelope) -> Lease:
        if envelope.action != "request_switch" or envelope.switch_target is None:
            raise SupervisorStateError("switch requires a request_switch envelope")
        old = self._require_active("switch")
        old.transition(LeaseState.REVOKED)
        self.run.release_folder_lock(old.folder_key, lease_id=old.lease_id)
        self.run.discard_draft(old.folder_key)  # don't leak the abandoned draft
        self._session_id = None  # fresh restart for the new scope (§9.4), not the old session
        self.run.discard_session(self.provider)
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

    def _mcp_env(self, *, phase: str) -> dict[str, str]:
        """Per-turn env for the phase-scoped MCP server and its low-privilege DB session."""
        import os

        from webarchiver.ai.cli_runtime import site_ai_agent_env

        env = {
            "WEBARCHIVER_SITE_AI_MCP_APEX_ID": str(self.apex_domain_id),
            "WEBARCHIVER_SITE_AI_MCP_APEX_HOSTNAME": self.apex_hostname,
            "WEBARCHIVER_SITE_AI_MCP_PHASE": phase,
            "WEBARCHIVER_DATABASE_URL": site_ai_agent_env().get("WEBARCHIVER_DATABASE_URL", ""),
        }
        artifact_root = os.environ.get("WEBARCHIVER_LOCAL_ARTIFACT_ROOT", "").strip()
        if artifact_root:
            env["WEBARCHIVER_LOCAL_ARTIFACT_ROOT"] = artifact_root
        if self._lease is not None and self._lease.state is LeaseState.ACTIVE:
            env["WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH"] = self._lease.draft_root
        return sqlalchemy_cext_disabled_env(env)

    def _turn(
        self,
        *,
        phase: str,
        sandbox: str,
        cwd: Path,
        prompt: str,
        resume: bool = False,
        add_dirs: list[str] | None = None,
        mcp_phase: str | None = None,
    ) -> AgentTurnResult:
        turn_number = self.run.supervisor_turn_count() + 1
        self.run.write_input(f"prompt-{turn_number:02d}-{phase}.md", prompt)
        resume_session = self._session_id if resume else None
        if not resume:
            self._session_id = None
            self.run.discard_session(self.provider)
        actions = (
            _SELECT_ACTIONS
            if phase == "select"
            else _REPAIR_ACTIONS
            if mcp_phase == "repair"
            else _WRITE_ACTIONS_AFTER_RESTART
            if self._write_restart_count
            else _WRITE_ACTIONS
        )
        try:
            result = self._agent_turn(
                phase=phase,
                sandbox=sandbox,
                cwd=cwd,
                resume_session=resume_session,
                prompt=prompt,
                output_schema=control_envelope_schema(phase=phase, actions=actions),
                add_dirs=add_dirs,
                mcp_env=self._mcp_env(phase=mcp_phase or phase),
            )
        except Exception as exc:
            raw_metrics = getattr(exc, "metrics", None)
            if isinstance(raw_metrics, Mapping) and raw_metrics:
                action = (
                    "invalid_envelope"
                    if _is_invalid_control_envelope_error(exc)
                    else "transport_error"
                )
                metrics = {
                    **dict(raw_metrics),
                    "turn": turn_number,
                    "phase": phase,
                    "action": action,
                    "status": "failed",
                    "error_kind": type(exc).__name__,
                    "error_message": str(exc)[:500],
                }
                self._turn_metrics.append(metrics)
                self.run.append_supervisor_event(
                    {
                        "event": "turn",
                        "ts": datetime.now(UTC).isoformat(),
                        "run_id": self.run.run_id,
                        "phase": phase,
                        "sandbox": sandbox,
                        "action": action,
                        "resumed": resume_session is not None,
                        "metrics": metrics,
                    }
                )
            raise
        if result.session_id:
            self._session_id = result.session_id
            self.run.save_session(self.provider, result.session_id)
        metrics = {
            "turn": turn_number,
            "phase": phase,
            **dict(result.metrics),
            "action": result.envelope.action,
            "status": "ok",
        }
        self._turn_metrics.append(metrics)
        self.run.append_supervisor_event(
            {
                "event": "turn",
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run.run_id,
                "phase": phase,
                "sandbox": sandbox,
                "action": result.envelope.action,
                "resumed": resume_session is not None,
                "metrics": metrics,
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
        self._write_pair_number = _optional_non_negative_int(
            event.get("write_pair_number")
        )
        return lease

    def _audit(
        self,
        event: str,
        lease: Lease,
        *,
        extra: dict[str, object] | None = None,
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


def _optional_non_negative_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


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


@dataclass(frozen=True, slots=True)
class SessionOutcome:
    decision: str  # "no_write" | "finished"
    envelope: ControlEnvelope
    lease: Lease | None
    validation_revisions: int = 0
    validation_report: dict[str, object] | None = None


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


def _repick_prompt(select_prompt: str, reason: str) -> str:
    return (
        f"{select_prompt}\n\nYour previous folder request was REFUSED: {reason}. "
        "Pick a different folder (existing/new/package/apex) or return no_write."
    )


def _validation_repair_prompt(exc: Exception, *, attempt: int, maximum: int) -> str:
    raw_issues = getattr(exc, "issues", None)
    issues = (
        [str(item)[:300] for item in raw_issues[:8]]
        if isinstance(raw_issues, tuple)
        else [str(exc)[:500]]
    )
    payload = {
        "profile": "webarchiver-agent-validation-repair-v2",
        "attempt": attempt,
        "maximum": maximum,
        "issues": issues,
    }
    report = getattr(exc, "report", None)
    if isinstance(report, dict):
        targets = report.get("repair_targets")
        if isinstance(targets, list):
            payload["target_count"] = len(targets)
            payload["targets"] = targets[:128]
    return (
        "PROGRAM VALIDATION FAILED. Evidence is complete. Apply every target exactly once in one "
        "focused patch; for drift, match observed bytes without weakening unrelated anchors; for "
        "shared markup, lift common structure; for equality, use the named identity derive; field-only "
        "differences remain vars. Do not profile, scan, fetch HTML, read guides, or use shell. Then "
        "return a new finish envelope with the unchanged artifacts object. Repair plan (JSON): "
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    )


def _write_no_write_retry_prompt(write_prompt: str, reason: str) -> str:
    return (
        f"{write_prompt}\n\nRETRY: the folder is already granted, so write must not return no_write. "
        "The deterministic codec bootstrap is already complete; preserve and reuse its codec. "
        "Author only the missing crawler, router, or plans files, validate, and finish. "
        f"Previous reason: {reason[:300]}"
    )


def _write_stall_retry_prompt(write_prompt: str, reason: str) -> str:
    return (
        f"{write_prompt}\n\nAUTHORING RETRY (fresh): the previous finish left the deterministic "
        "bootstrap draft unchanged, so the declared crawler/router do not exist. Complete the original "
        "authoring task now; request_restart is unavailable. Make the required file patch, validate as "
        f"instructed, and finish only after every declared file exists. Previous reason: {reason[:300]}"
    )


def _persist_validation_failure(
    supervisor: SiteAiAgentSupervisor,
    exc: Exception,
    *,
    attempt: int,
    maximum: int,
) -> None:
    report = getattr(exc, "report", None)
    targets = report.get("repair_targets") if isinstance(report, dict) else None
    payload = {
        "profile": "webarchiver-agent-validation-attempt-v1",
        "attempt": attempt,
        "maximum_attempts": maximum + 1,
        "error_kind": type(exc).__name__,
        "message": str(exc)[:1000],
        "issues": [str(item) for item in getattr(exc, "issues", ())],
        "report": report if isinstance(report, dict) else None,
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    path = supervisor.run.write_output(
        f"validation-attempt-{attempt}.json",
        encoded.decode("utf-8"),
    )
    supervisor.run.append_supervisor_event(
        {
            "event": "validation_attempt",
            "attempt": attempt,
            "status": "failed",
            "path": str(path),
            "bytes": len(encoded),
            "sha256": hashlib.sha256(encoded).hexdigest(),
            "repair_target_count": len(targets) if isinstance(targets, list) else 0,
        }
    )


def _write_protocol_retry_prompt(
    write_prompt: str,
    *,
    restart_consumed: bool = False,
) -> str:
    prompt = (
        write_prompt
        + "\n\nPROTOCOL RETRY (fresh): the folder is already granted and its deterministic "
        "codec bootstrap is complete. Preserve and reuse the supplied codec; do not inspect evidence again, "
        "induce, merge, replace, or renumber codecs. Finish missing authoring and validation, then return exactly "
        "one valid write envelope: finish "
        "with payload_json equal to the complete artifacts object, or, only if this target is "
        "truly wrong, request_switch with payload_json equal to one complete FolderRequest. Never "
        "return no_write or emit an empty switch_target, required_tools, or extra keys. Put the explanation "
        "only in top-level reason; payload_json must never contain phase, action, reason, or payload_json."
    )
    if restart_consumed:
        prompt += " The one request_restart allowance is already consumed; do not request it again."
    return prompt


def _write_restart_prompt(
    write_prompt: str,
    authored_codecs: list[str],
    baseline_codecs: list[str],
) -> str:
    codec_paths = [*authored_codecs, *baseline_codecs]
    codec_instruction = (
        "Preserve and reuse these completed codec files: "
        + json.dumps(codec_paths, ensure_ascii=False, separators=(",", ":"))
        + ". "
        if codec_paths
        else "No codec file is present; this continuation must not create one. "
    )
    return (
        write_prompt
        + "\n\nWRITE RESTART (fresh continuation): inspect the existing draft before acting and preserve "
        "all completed work. "
        + codec_instruction
        + "Do not call induce_page_codec or merge_page_codecs, and do not add, replace, or renumber codecs. "
        "Author only missing crawler, router, or plans files; validate the draft-relative codec(s), "
        "then finish with the complete artifacts payload. The one request_restart allowance is already "
        "consumed; do not request another restart."
    )


def _select_protocol_retry_prompt(select_prompt: str) -> str:
    return (
        select_prompt
        + "\n\nPROTOCOL RETRY (fresh turn): inspect stored evidence first with the "
        "webarchiver evidence tools, then return exactly one valid select envelope. Legal actions "
        "are only request_folder with payload_json equal to one exact FolderRequest target "
        "({choice:existing,script_id:N}, {choice:new,new_folder_name:NAME}, "
        "{choice:package,package_id:N}, or {choice:apex,apex_domain_id:N}), or no_write with "
        "payload_json={}. Do not use request_switch or include required_tools or any extra key."
    )


def _repair_protocol_retry_prompt(validation_prompt: str) -> str:
    return (
        validation_prompt
        + "\n\nPROTOCOL RETRY (fresh): return phase=write and action=finish only; "
        "payload_json must equal the frozen artifacts object in the repair handoff. "
        "Do not emit folder, request_folder, switch, switch_target, request_switch, "
        "required_tools, or extra keys."
    )


def _can_retry_select_protocol(
    supervisor: SiteAiAgentSupervisor,
    exc: Exception,
) -> bool:
    metrics = getattr(exc, "metrics", None)
    return (
        supervisor.select_protocol_retry_count == 0
        and _is_invalid_control_envelope_error(exc)
        and isinstance(metrics, Mapping)
        and metrics.get("tool_call_count") == 0
    )


def _can_retry_repair_protocol(
    supervisor: SiteAiAgentSupervisor,
    exc: Exception,
    *,
    repair_artifacts: FinishArtifacts | None,
    draft_snapshot: tuple[tuple[str, str, int, str], ...] | None,
) -> bool:
    metrics = getattr(exc, "metrics", None)
    lease = supervisor.lease
    return (
        repair_artifacts is not None
        and draft_snapshot is not None
        and lease is not None
        and supervisor.repair_protocol_retry_count == 0
        and _is_invalid_control_envelope_error(exc)
        and isinstance(metrics, Mapping)
        and metrics.get("tool_call_count") == 0
        and supervisor._draft_matches_snapshot(lease, draft_snapshot)
    )


def _bootstrap_lease_for_authoring(
    supervisor: SiteAiAgentSupervisor,
    lease: Lease,
    write_prompt: str,
    bootstrapper: WriteLeaseBootstrapper | None,
) -> str:
    """Run the deterministic pre-authoring stage once, then freeze its draft."""
    if bootstrapper is None:
        return write_prompt
    prepared_prompt = bootstrapper(lease, write_prompt)
    supervisor.checkpoint_write_baseline()
    return prepared_prompt


def drive_agent_session(
    supervisor: SiteAiAgentSupervisor,
    *,
    select_prompt: str,
    write_prompt: str,
    context: dict[str, object] | None = None,
    max_switches: int = 3,
    max_repicks: int = 2,
    validate_select: SelectValidator | None = None,
    validate_finish: FinishValidator | None = None,
    max_validation_revisions: int = 2,
    select_evidence_preloaded: bool = False,
    prepare_write_prompt: WriteLeaseBootstrapper | None = None,
    retry_unchanged_finish: bool = False,
) -> SessionOutcome:
    """Run the standard supervised flow to a finished (review-ready) lease.

    select -> (no_write | request_folder) -> grant -> write* -> finish, honouring
    up to ``max_switches`` mid-run scope switches and re-prompting the agent up to
    ``max_repicks`` times when a folder request is refused (fail-closed: a refusal
    never grants, the agent is restarted with the reason to re-pick — §9.2). The
    finished draft + lease are returned for the program's diff/trial/human-review
    gate; nothing is promoted here. ``prepare_write_prompt`` is the deterministic
    lease bootstrapper: it runs once after each grant (including a switch grant),
    before any author turn, and its resulting draft becomes the retry baseline.
    """
    try:
        envelope = supervisor.select(
            prompt=select_prompt,
            context=context,
            evidence_preloaded=select_evidence_preloaded,
        )
    except Exception as exc:
        if not _can_retry_select_protocol(supervisor, exc):
            raise
        supervisor.record_select_protocol_retry(exc)
        envelope = supervisor.select(
            prompt=_select_protocol_retry_prompt(select_prompt),
            context=context,
            evidence_preloaded=select_evidence_preloaded,
        )
    if validate_select is not None:
        validate_select(envelope)
    repicks = 0
    while True:
        if envelope.action == "no_write":
            return _finalize_session(supervisor, SessionOutcome(decision="no_write", envelope=envelope, lease=None))
        if envelope.action != "request_folder":
            raise SupervisorStateError(f"select returned unexpected action: {envelope.action}")
        try:
            lease = supervisor.grant(envelope)
            break
        except (TargetValidationError, AgentRunError) as exc:
            if repicks >= max_repicks:
                raise
            repicks += 1
            envelope = supervisor.select(
                prompt=_repick_prompt(select_prompt, str(exc)),
                context=context,
                evidence_preloaded=select_evidence_preloaded,
            )

    switches = 0
    validation_revisions = 0
    next_write_prompt = _bootstrap_lease_for_authoring(
        supervisor,
        lease,
        write_prompt,
        prepare_write_prompt,
    )
    repair_artifacts: FinishArtifacts | None = None
    fresh_write_session = True
    while True:
        repair_draft_snapshot = (
            supervisor._active_draft_snapshot()
            if repair_artifacts is not None
            else None
        )
        try:
            result = supervisor.write(
                prompt=next_write_prompt,
                repair_artifacts=repair_artifacts,
                fresh_session=fresh_write_session,
            )
        except Exception as exc:
            protocol_retry = supervisor.retry_write_protocol_if_safe(
                error=exc,
                prompt=_write_protocol_retry_prompt(next_write_prompt),
                repair_artifacts=repair_artifacts,
            )
            if protocol_retry is not None:
                result = protocol_retry
            else:
                if not _can_retry_repair_protocol(
                    supervisor,
                    exc,
                    repair_artifacts=repair_artifacts,
                    draft_snapshot=repair_draft_snapshot,
                ):
                    raise
                supervisor.record_repair_protocol_retry(exc)
                result = supervisor.write(
                    prompt=_repair_protocol_retry_prompt(next_write_prompt),
                    repair_artifacts=repair_artifacts,
                    fresh_session=True,
                )
        fresh_write_session = False
        while True:
            if result.action == "no_write":
                retry = supervisor.retry_write_no_write_if_safe(
                    previous=result,
                    prompt=_write_no_write_retry_prompt(
                        next_write_prompt,
                        result.reason or "",
                    ),
                    repair_artifacts=repair_artifacts,
                )
                if retry is not None:
                    result = retry
                    continue
            elif result.action == "request_restart":
                restart_request = result
                try:
                    result = supervisor.restart_write(
                        previous=restart_request,
                        repair_artifacts=repair_artifacts,
                        write_prompt=next_write_prompt,
                    )
                except Exception as exc:
                    protocol_retry = supervisor.retry_write_protocol_if_safe(
                        error=exc,
                        prompt=_write_protocol_retry_prompt(
                            next_write_prompt,
                            restart_consumed=True,
                        ),
                        repair_artifacts=repair_artifacts,
                        restart_request=restart_request,
                    )
                    if protocol_retry is None:
                        raise
                    result = protocol_retry
                continue
            elif result.action == "finish" and retry_unchanged_finish:
                retry = supervisor.retry_write_stall_if_safe(
                    previous=result,
                    prompt=_write_stall_retry_prompt(
                        next_write_prompt,
                        result.reason or "",
                    ),
                    repair_artifacts=repair_artifacts,
                )
                if retry is not None:
                    result = retry
                    continue
                if supervisor.write_finish_is_stalled(
                    result,
                    repair_artifacts=repair_artifacts,
                ):
                    supervisor.run.append_supervisor_event(
                        {
                            "event": "write_stall_failed",
                            "write_stall_retry_count": supervisor.write_stall_retry_count,
                            "reason": (result.reason or "")[:300],
                        }
                    )
                    raise SupervisorStateError(
                        "author turn finished without changing the deterministic bootstrap "
                        "draft after one fresh retry"
                    )
            break
        if result.action == "finish":
            validation_report = None
            if validate_finish is not None:
                lease = supervisor._require_active("validate_finish")
                try:
                    validation_report = validate_finish(lease, result)
                except Exception as exc:
                    _persist_validation_failure(
                        supervisor,
                        exc,
                        attempt=validation_revisions + 1,
                        maximum=max_validation_revisions,
                    )
                    if validation_revisions >= max_validation_revisions:
                        supervisor.fail_validation(str(exc))
                        raise SupervisorStateError(
                            "agent draft failed validation after "
                            f"{validation_revisions + 1} attempt(s): {str(exc)[:500]}"
                        ) from exc
                    validation_revisions += 1
                    fresh_write_session = True
                    repair_artifacts = result.artifacts
                    next_write_prompt = _validation_repair_prompt(
                        exc,
                        attempt=validation_revisions,
                        maximum=max_validation_revisions,
                    )
                    continue
                supervisor.run.write_output(
                    "validation.json",
                    json.dumps(validation_report, ensure_ascii=False, indent=2),
                )
            lease = supervisor.finish()
            return _finalize_session(
                supervisor,
                SessionOutcome(
                    decision="finished",
                    envelope=result,
                    lease=lease,
                    validation_revisions=validation_revisions,
                    validation_report=validation_report,
                ),
            )
        if result.action == "request_switch":
            if switches >= max_switches:
                raise SupervisorStateError(f"exceeded max scope switches ({max_switches})")
            switches += 1
            lease = supervisor.switch(result)
            next_write_prompt = _bootstrap_lease_for_authoring(
                supervisor,
                lease,
                write_prompt,
                prepare_write_prompt,
            )
            repair_artifacts = None
            fresh_write_session = True
            continue
        raise SupervisorStateError(f"write returned unexpected action: {result.action}")
