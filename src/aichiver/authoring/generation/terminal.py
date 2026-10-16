"""Strict terminal envelopes for Discovery and Authoring/Repair."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator


class _TerminalEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    reason: str

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        reason = value.strip()
        if not reason:
            raise ValueError("terminal envelope requires a non-empty reason")
        return reason


class ControlEnvelope(_TerminalEnvelope):
    """The complete Authoring/Repair terminal result."""

    action: Literal["submit", "refuse"]


class DiscoveryEnvelope(_TerminalEnvelope):
    """The complete Discovery terminal result."""

    action: Literal["generate", "skip"]


def control_envelope_schema() -> dict[str, object]:
    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["submit", "refuse"]},
            "reason": {"type": "string", "minLength": 1},
        },
        "required": ["action", "reason"],
        "additionalProperties": False,
    }


def discovery_envelope_schema() -> dict[str, object]:
    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["generate", "skip"]},
            "reason": {
                "type": "string",
                "pattern": r"^(?:none|create|reuse:-?[1-9][0-9]{0,9})$",
                "maxLength": 32,
            },
        },
        "required": ["action", "reason"],
        "additionalProperties": False,
    }


__all__ = [
    "ControlEnvelope",
    "DiscoveryEnvelope",
    "control_envelope_schema",
    "discovery_envelope_schema",
]
