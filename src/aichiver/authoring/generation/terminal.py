"""Strict terminal envelopes for Discovery and Authoring/Repair."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ControlEnvelope(BaseModel):
    """The complete Authoring/Repair terminal result."""

    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["submit", "refuse"]
    reason: str = Field(min_length=1, pattern=r"\S")


class DiscoveryEnvelope(BaseModel):
    """The complete Discovery terminal result."""

    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["generate", "skip"]
    reason: str = Field(pattern=r"^(?:none|create|reuse:-?[1-9][0-9]{0,9})$", max_length=32)


class ReviewEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["accept", "modify", "reject"]
    reason: str = Field(min_length=1, pattern=r"\S")


class RuntimeRepairEnvelope(ControlEnvelope):
    action: Literal["submit", "refuse", "resume"]


def control_envelope_schema(*, allow_resume: bool = False) -> dict[str, object]:
    return (RuntimeRepairEnvelope if allow_resume else ControlEnvelope).model_json_schema()


def discovery_envelope_schema() -> dict[str, object]:
    return DiscoveryEnvelope.model_json_schema()


__all__ = [
    "ControlEnvelope",
    "DiscoveryEnvelope",
    "RuntimeRepairEnvelope",
    "control_envelope_schema",
    "discovery_envelope_schema",
]
