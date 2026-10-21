"""Strict terminal envelopes for Discovery and Authoring/Repair.

Every field is required (nullable or empty when unused) so the generated JSON
schema also satisfies strict structured-output providers.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Reason = Field(min_length=1, pattern=r"\S")


class ControlEnvelope(BaseModel):
    """The complete Authoring/Repair terminal result."""

    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["submit", "refuse"]
    reason: str = Reason
    bind_apexes: list[str]

    @model_validator(mode="after")
    def bindings_belong_to_a_submission(self) -> ControlEnvelope:
        if self.bind_apexes and self.action != "submit":
            raise ValueError("only submit can bind additional apexes")
        return self


class RuntimeRepairEnvelope(ControlEnvelope):
    action: Literal["submit", "refuse", "resume"]


class DiscoveryEnvelope(BaseModel):
    """The complete Discovery terminal result."""

    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["create", "reuse", "wait", "skip", "blacklist"]
    package_id: int | None
    apex_id: int | None
    reason: str = Reason

    @model_validator(mode="after")
    def target_matches_action(self) -> DiscoveryEnvelope:
        if (self.package_id is not None) != (self.action == "reuse"):
            raise ValueError("package_id is required for reuse and null otherwise")
        if (self.apex_id is not None) != (self.action == "wait"):
            raise ValueError("apex_id is required for wait and null otherwise")
        return self


class ReviewEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["accept", "modify", "reject"]
    reason: str = Reason


def control_envelope_schema(*, allow_resume: bool = False) -> dict[str, object]:
    return (RuntimeRepairEnvelope if allow_resume else ControlEnvelope).model_json_schema()


def discovery_envelope_schema() -> dict[str, object]:
    return DiscoveryEnvelope.model_json_schema()


__all__ = [
    "ControlEnvelope",
    "DiscoveryEnvelope",
    "ReviewEnvelope",
    "RuntimeRepairEnvelope",
    "control_envelope_schema",
    "discovery_envelope_schema",
]
