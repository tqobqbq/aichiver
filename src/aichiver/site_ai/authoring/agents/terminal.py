"""Strict terminal envelopes for Discovery and Authoring/Repair."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from aichiver.strict_json import strict_json_loads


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


def _schema(actions: tuple[str, str]) -> dict[str, object]:
    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(actions)},
            "reason": {"type": "string", "minLength": 1},
        },
        "required": ["action", "reason"],
        "additionalProperties": False,
    }


def control_envelope_schema() -> dict[str, object]:
    return _schema(("submit", "refuse"))


def discovery_envelope_schema() -> dict[str, object]:
    return _schema(("generate", "skip"))


def _parse(raw: str, envelope: type[_TerminalEnvelope]) -> _TerminalEnvelope:
    decoded = strict_json_loads(raw)
    if not isinstance(decoded, dict):
        raise ValueError("terminal envelope must be an exact JSON object")
    return envelope.model_validate(decoded)


def parse_control_envelope_json(raw: str) -> ControlEnvelope:
    return ControlEnvelope.model_validate(_parse(raw, ControlEnvelope))


def parse_discovery_envelope_json(raw: str) -> DiscoveryEnvelope:
    return DiscoveryEnvelope.model_validate(_parse(raw, DiscoveryEnvelope))


__all__ = [
    "ControlEnvelope",
    "DiscoveryEnvelope",
    "control_envelope_schema",
    "discovery_envelope_schema",
    "parse_control_envelope_json",
    "parse_discovery_envelope_json",
]
