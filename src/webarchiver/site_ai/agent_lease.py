"""Permission-lease state + the agent control envelope.

The CLI agent never changes its own permissions. Each turn ends by emitting a
schema-validated :class:`ControlEnvelope` (the ``--output-schema`` for the agent);
the program reads it, validates the request, and performs the hard transition
(grant a draft folder, switch scope, or finish) by restarting the agent. The lease
is the single source of truth for what the current agent process may write.

This module is pure: no filesystem, subprocess, or DB. The supervisor composes it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class LeaseState(str, Enum):
    REQUESTED = "requested"
    ACTIVE = "active"
    FINISHED = "finished"
    APPROVED = "approved"
    DISCARDED = "discarded"
    REVOKED = "revoked"


_ALLOWED_TRANSITIONS: dict[LeaseState, frozenset[LeaseState]] = {
    LeaseState.REQUESTED: frozenset({LeaseState.ACTIVE, LeaseState.DISCARDED}),
    LeaseState.ACTIVE: frozenset({LeaseState.FINISHED, LeaseState.REVOKED, LeaseState.DISCARDED}),
    LeaseState.FINISHED: frozenset({LeaseState.APPROVED, LeaseState.DISCARDED}),
    LeaseState.APPROVED: frozenset(),
    LeaseState.DISCARDED: frozenset(),
    LeaseState.REVOKED: frozenset(),
}

TERMINAL_STATES = frozenset({LeaseState.APPROVED, LeaseState.DISCARDED, LeaseState.REVOKED})


class LeaseTransitionError(RuntimeError):
    pass


class FolderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    choice: Literal["existing", "new", "package", "apex"]
    script_id: int | None = None
    new_folder_name: str | None = None
    package_id: int | None = None
    apex_domain_id: int | None = None

    @model_validator(mode="after")
    def _check(self) -> "FolderRequest":
        if self.choice == "existing" and not (isinstance(self.script_id, int) and self.script_id >= 0):
            raise ValueError("existing package choice requires a non-negative script_id")
        if self.choice == "new" and not (self.new_folder_name or "").strip():
            raise ValueError("new folder choice requires new_folder_name")
        if self.choice == "package" and not (isinstance(self.package_id, int) and self.package_id > 0):
            raise ValueError("package folder choice requires a positive package_id")
        if self.choice == "apex" and not (isinstance(self.apex_domain_id, int) and self.apex_domain_id > 0):
            raise ValueError("apex folder choice requires a positive apex_domain_id")
        return self


class FinishArtifacts(BaseModel):
    """The files the agent authored in its draft and is handing off on ``finish``."""

    model_config = ConfigDict(extra="forbid")

    scripts: list[str] = Field(min_length=1)  # newly authored numbered .py files, primary candidate first
    codecs: list[str] = Field(min_length=1)   # same-number N.codec.html files, paired with scripts
    router: str  # router.py defining route_url(url) -> package-relative chosen <n>.py
    supersedes: dict[str, int] = Field(default_factory=dict)  # new N.py/stem/codec -> previous script_id
    plans: dict[str, int | None] = Field(default_factory=dict)  # "plans.py:fn" -> interval_seconds (None = one-shot)

    @field_validator("supersedes")
    @classmethod
    def _validate_supersedes(cls, value: dict[str, int]) -> dict[str, int]:
        out: dict[str, int] = {}
        for key, script_id in value.items():
            label = str(key or "").strip()
            if not label:
                raise ValueError("supersedes keys must be script names, stems, or codec names")
            if isinstance(script_id, bool) or int(script_id) < 0:
                raise ValueError("supersedes values must be non-negative script ids")
            out[label] = int(script_id)
        return out

    @field_validator("plans")
    @classmethod
    def _validate_plans(cls, value: dict[str, int | None]) -> dict[str, int | None]:
        from webarchiver.application.crawl_plans import PlanEntrypointError, parse_entrypoint

        out: dict[str, int | None] = {}
        for entry, interval in value.items():
            try:
                parse_entrypoint(entry)
            except PlanEntrypointError as exc:
                raise ValueError(str(exc)) from exc
            if interval is not None and (isinstance(interval, bool) or int(interval) <= 0):
                raise ValueError("plan interval_seconds must be positive or null (one-shot)")
            out[str(entry).strip()] = None if interval is None else int(interval)
        return out


class ControlEnvelope(BaseModel):
    """The agent's per-turn control request (its schema-constrained final message)."""

    model_config = ConfigDict(extra="forbid")

    phase: Literal["select", "write"]
    action: Literal["request_folder", "no_write", "finish", "request_switch"]
    reason: str
    folder: FolderRequest | None = None
    switch_target: FolderRequest | None = None
    artifacts: FinishArtifacts | None = None
    draft_summary: str | None = None
    risks: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _require_payload_for_action(self) -> "ControlEnvelope":
        if self.action == "request_folder" and self.folder is None:
            raise ValueError("request_folder requires a folder")
        if self.action == "request_switch" and self.switch_target is None:
            raise ValueError("request_switch requires a switch_target")
        if self.action == "finish" and self.artifacts is None:
            raise ValueError("finish requires artifacts")
        return self


def control_envelope_schema() -> dict[str, object]:
    """JSON Schema for the agent ``--output-schema``."""
    return ControlEnvelope.model_json_schema(mode="validation")


@dataclass(slots=True)
class Lease:
    """One folder draft lease. At most one is ``ACTIVE`` per run."""

    lease_id: str
    run_id: str
    apex_domain_id: int
    apex_hostname: str
    folder_key: str
    draft_root: str
    target_script_id: int | None = None
    agent_provider: str = "codex"
    state: LeaseState = LeaseState.REQUESTED
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    revoked_at: datetime | None = None

    def transition(self, target: LeaseState) -> None:
        allowed = _ALLOWED_TRANSITIONS[self.state]
        if target not in allowed:
            raise LeaseTransitionError(f"cannot move lease from {self.state.value} to {target.value}")
        self.state = target
        if target in {LeaseState.REVOKED, LeaseState.DISCARDED}:
            self.revoked_at = datetime.now(UTC)

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def writable(self) -> bool:
        return self.state is LeaseState.ACTIVE
