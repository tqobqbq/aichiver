"""Pure package-authoring lease state and its terminal control envelope."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from webarchiver.integer_limits import (
    SIGNED_INT32_MAX,
    SIGNED_INT32_MIN,
    validate_nonzero_signed_int32,
)


class LeaseState(str, Enum):
    REQUESTED = "requested"
    ACTIVE = "active"
    FINISHED = "finished"
    REFUSED = "refused"
    APPROVED = "approved"
    DISCARDED = "discarded"
    REVOKED = "revoked"


_ALLOWED_TRANSITIONS: dict[LeaseState, frozenset[LeaseState]] = {
    LeaseState.REQUESTED: frozenset({LeaseState.ACTIVE, LeaseState.DISCARDED}),
    LeaseState.ACTIVE: frozenset(
        {
            LeaseState.FINISHED,
            LeaseState.REFUSED,
            LeaseState.REVOKED,
            LeaseState.DISCARDED,
        }
    ),
    LeaseState.FINISHED: frozenset({LeaseState.APPROVED, LeaseState.DISCARDED}),
    LeaseState.REFUSED: frozenset(),
    LeaseState.APPROVED: frozenset(),
    LeaseState.DISCARDED: frozenset(),
    LeaseState.REVOKED: frozenset(),
}
TERMINAL_STATES = frozenset(
    {
        LeaseState.APPROVED,
        LeaseState.REFUSED,
        LeaseState.DISCARDED,
        LeaseState.REVOKED,
    }
)


class LeaseTransitionError(RuntimeError):
    pass


class FolderRequest(BaseModel):
    """Host-owned package target; never part of the model result schema."""

    model_config = ConfigDict(extra="forbid")

    choice: Literal["create", "reuse", "repair"]
    target_package_id: Annotated[
        int,
        Field(strict=True, ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX),
    ]

    @field_validator("target_package_id")
    @classmethod
    def _validate_target_package_id(cls, value: int) -> int:
        return validate_nonzero_signed_int32(value, label="target_package_id")


class ControlEnvelope(BaseModel):
    """The complete model-authored terminal result."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["finish", "refuse"]
    reason: str
    payload_json: Literal["{}"]

    @model_validator(mode="after")
    def _validate_reason(self) -> "ControlEnvelope":
        reason = str(self.reason or "").strip()
        if not reason:
            raise ValueError("control envelope requires a non-empty reason")
        self.reason = reason
        return self


def control_envelope_schema() -> dict[str, object]:
    """Compact provider schema for the strict terminal wire format."""

    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["finish", "refuse"]},
            "reason": {
                "type": "string",
                "minLength": 1,
                "description": "Concise outcome.",
            },
            "payload_json": {
                "type": "string",
                "enum": ["{}"],
                "description": "Exactly {}, for every action.",
            },
        },
        "required": ["action", "reason", "payload_json"],
        "additionalProperties": False,
    }


def parse_control_envelope_json(raw: str) -> ControlEnvelope:
    decoded = json.loads(raw)
    if not isinstance(decoded, dict):
        raise ValueError("control envelope must be a JSON object")
    if decoded.get("payload_json") != "{}":
        raise ValueError("control envelope payload_json must be exactly '{}'")
    return ControlEnvelope.model_validate(decoded)


@dataclass(slots=True)
class Lease:
    lease_id: str
    run_id: str
    apex_domain_id: int
    apex_hostname: str
    folder_key: str
    draft_root: str
    target_package_id: int
    agent_provider: str = "codex"
    state: LeaseState = LeaseState.REQUESTED
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    revoked_at: datetime | None = None

    def __post_init__(self) -> None:
        validate_nonzero_signed_int32(
            self.target_package_id,
            label="target_package_id",
        )

    def transition(self, target: LeaseState) -> None:
        if target not in _ALLOWED_TRANSITIONS[self.state]:
            raise LeaseTransitionError(
                f"cannot move lease from {self.state.value} to {target.value}"
            )
        self.state = target
        if target in {LeaseState.REVOKED, LeaseState.DISCARDED}:
            self.revoked_at = datetime.now(UTC)

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def writable(self) -> bool:
        return self.state is LeaseState.ACTIVE


__all__ = [
    "ControlEnvelope",
    "FolderRequest",
    "Lease",
    "LeaseState",
    "LeaseTransitionError",
    "control_envelope_schema",
    "parse_control_envelope_json",
]
