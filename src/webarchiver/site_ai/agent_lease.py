"""Permission-lease state + the agent control envelope.

The CLI agent never changes its own permissions. Each turn ends by emitting a
schema-validated :class:`ControlEnvelope` (the ``--output-schema`` for the agent);
the program reads it, validates the request, and performs the hard transition
(grant a draft folder, switch scope, or finish) by restarting the agent. The lease
is the single source of truth for what the current agent process may write.

This module is pure: no filesystem, subprocess, or DB. The supervisor composes it.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from webarchiver.site_ai.contracts import LiveCheck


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
    # Legacy values remain ``int | None``; a mapping may additionally carry
    # max_run_seconds/no_progress_seconds for the isolated plan supervisor.
    plans: dict[str, int | None | dict[str, object]] = Field(default_factory=dict)
    live_checks: list[LiveCheck] = Field(min_length=1)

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
    def _validate_plans(
        cls,
        value: dict[str, int | None | dict[str, object]],
    ) -> dict[str, int | None | dict[str, object]]:
        from webarchiver.application.crawl_plans import PlanEntrypointError, parse_entrypoint

        out: dict[str, int | None | dict[str, object]] = {}
        for entry, declaration in value.items():
            try:
                parse_entrypoint(entry)
            except PlanEntrypointError as exc:
                raise ValueError(str(exc)) from exc
            if isinstance(declaration, Mapping):
                allowed = {"interval_seconds", "max_run_seconds", "no_progress_seconds"}
                unknown = set(declaration) - allowed
                if unknown:
                    raise ValueError(f"plan declaration has unknown fields: {sorted(unknown)}")
                interval = declaration.get("interval_seconds")
                max_run = declaration.get("max_run_seconds")
                no_progress = declaration.get("no_progress_seconds")
                if interval is not None and (isinstance(interval, bool) or int(interval) <= 0):
                    raise ValueError("plan interval_seconds must be positive or null (one-shot)")
                for name, seconds in (("max_run_seconds", max_run), ("no_progress_seconds", no_progress)):
                    if seconds is not None and (isinstance(seconds, bool) or float(seconds) <= 0):
                        raise ValueError(f"plan {name} must be positive or null")
                normalized: dict[str, object] = {
                    "interval_seconds": None if interval is None else int(interval),
                }
                if max_run is not None:
                    normalized["max_run_seconds"] = float(max_run)
                if no_progress is not None:
                    normalized["no_progress_seconds"] = float(no_progress)
                out[str(entry).strip()] = normalized
            else:
                interval = declaration
                if interval is not None and (isinstance(interval, bool) or int(interval) <= 0):
                    raise ValueError("plan interval_seconds must be positive or null (one-shot)")
                out[str(entry).strip()] = None if interval is None else int(interval)
        return out

    @model_validator(mode="after")
    def _validate_live_checks(self) -> "FinishArtifacts":
        script_names = set(self.scripts)
        checked_crawlers = {check.crawler for check in self.live_checks}
        unknown = sorted(
            check.crawler
            for check in self.live_checks
            if check.crawler not in script_names
        )
        if unknown:
            raise ValueError(f"live_checks reference unknown crawler(s): {unknown}")
        uncovered = sorted(script_names - checked_crawlers)
        if uncovered:
            raise ValueError(f"live_checks do not cover authored crawler(s): {uncovered}")
        return self


class ControlEnvelope(BaseModel):
    """A validated agent result.

    ``phase`` remains an internal compatibility discriminator for the legacy
    staged driver.  The autonomous production wire omits it and receives the
    ``build`` default after parsing.
    """

    model_config = ConfigDict(extra="forbid")

    phase: Literal["select", "write", "build"] = "build"
    action: Literal[
        "request_folder",
        "no_write",
        "finish",
        "request_switch",
        "request_restart",
    ]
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
        if self.action == "request_restart":
            if self.phase != "write":
                raise ValueError("request_restart is write-phase only")
            payload_fields = {
                "folder",
                "switch_target",
                "artifacts",
                "draft_summary",
                "risks",
            } & self.model_fields_set
            if payload_fields:
                raise ValueError("request_restart payload must be empty")
        if self.action == "finish" and self.artifacts is None:
            raise ValueError("finish requires artifacts")
        return self


_CONTROL_PHASES = ("select", "write", "build")
_CONTROL_ACTIONS = (
    "request_folder",
    "no_write",
    "finish",
    "request_switch",
    "request_restart",
)


def control_envelope_schema(
    *,
    phase: Literal["select", "write", "build"] | None = None,
    actions: Sequence[
        Literal[
            "request_folder",
            "no_write",
            "finish",
            "request_switch",
            "request_restart",
        ]
    ]
    | None = None,
    include_phase: bool = True,
) -> dict[str, object]:
    """Small provider-facing schema; :class:`ControlEnvelope` remains the strict gate.

    Some structured-output providers exhibit pathological latency on Pydantic's
    nested nullable schema. The CLI schema constrains the routing discriminator
    to the current turn when requested; ``ControlEnvelope.model_validate_json``
    still validates every payload field before the supervisor can act on it.
    """
    if phase is not None and phase not in _CONTROL_PHASES:
        raise ValueError(f"unknown control envelope phase: {phase}")
    if not include_phase and phase not in (None, "build"):
        raise ValueError("only the autonomous build wire may omit phase")
    phases = list(_CONTROL_PHASES if phase is None else (phase,))
    allowed_actions = list(
        _CONTROL_ACTIONS if actions is None else dict.fromkeys(actions)
    )
    if not allowed_actions:
        raise ValueError("control envelope actions must not be empty")
    unknown = sorted(set(allowed_actions) - set(_CONTROL_ACTIONS))
    if unknown:
        raise ValueError(f"unknown control envelope action(s): {unknown}")
    payload_description = "JSON-encoded action payload object."
    if "finish" in allowed_actions:
        payload_description += (
            " Finish uses only scripts, codecs, router, supersedes, plans, and live_checks; "
            "no wrapper, summary, or risks."
        )
    properties: dict[str, object] = {
        "action": {
            "type": "string",
            "enum": allowed_actions,
        },
        "reason": {"type": "string", "description": "Concise top-level outcome."},
        "payload_json": {"type": "string", "description": payload_description},
    }
    required = ["action", "reason", "payload_json"]
    if include_phase:
        properties = {
            "phase": {"type": "string", "enum": phases},
            **properties,
        }
        required.insert(0, "phase")
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def parse_control_envelope_json(raw: str) -> ControlEnvelope:
    """Decode the scalar provider wire format, then apply the full model gate."""
    decoded = json.loads(raw)
    if not isinstance(decoded, dict):
        raise ValueError("control envelope must be a JSON object")
    if "payload_json" not in decoded:
        return ControlEnvelope.model_validate(decoded)
    payload_text = decoded.pop("payload_json")
    if not isinstance(payload_text, str):
        raise ValueError("control envelope payload_json must be a string")
    payload = json.loads(payload_text)
    if not isinstance(payload, dict):
        raise ValueError("control envelope payload_json must encode an object")
    conflicts = sorted(set(payload) & {"phase", "action", "reason", "payload_json"})
    if conflicts:
        raise ValueError(f"control envelope payload_json overrides wire field(s): {conflicts}")
    if decoded.get("action") == "request_restart" and payload:
        raise ValueError("request_restart payload_json must be exactly '{}'")
    action_payload_key = {
        "request_folder": "folder",
        "request_switch": "switch_target",
        "finish": "artifacts",
    }.get(decoded.get("action"))
    if action_payload_key is not None:
        if action_payload_key in payload:
            raise ValueError(
                f"{decoded.get('action')} payload_json must be the unwrapped "
                f"{action_payload_key} object"
            )
        payload = {action_payload_key: payload}
    return ControlEnvelope.model_validate({**decoded, **payload})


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
