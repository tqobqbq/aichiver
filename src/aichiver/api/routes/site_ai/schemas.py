from __future__ import annotations

from typing import Annotated, Literal

from fastapi import Path
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from aichiver.integer_limits import (
    SIGNED_INT32_MAX,
    SIGNED_INT32_MIN,
    validate_nonzero_signed_int32,
)
from aichiver.site_ai.console.contracts import MAX_REVIEW_INSTRUCTION_BYTES


PackageStatus = Literal["active", "updating"]
StartOperation = Literal["select", "repair"]
ReviewAction = Literal["modify", "reject", "accept"]


def _parse_replacement_apex_id(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("replacement apex ID must be a signed 32-bit integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            parsed = int(value, 10)
        except ValueError:
            pass
        else:
            if str(parsed) == value:
                return parsed
    raise ValueError("replacement apex ID must be a signed 32-bit integer")


RequestApexId = Annotated[
    int,
    Field(strict=True, ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX),
]
ReplacementApexId = Annotated[
    int,
    BeforeValidator(_parse_replacement_apex_id),
    Field(strict=True, ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX),
]
ReplacementPackageId = Annotated[
    int,
    Field(strict=True, ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX),
]


def _validate_nonzero_package_id(value: int) -> int:
    return validate_nonzero_signed_int32(value, label="target package ID")


RequestNonzeroPackageId = Annotated[
    int,
    Field(strict=True, ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX),
    AfterValidator(_validate_nonzero_package_id),
]
PackageId = Annotated[int, Path(ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX)]
JobId = Annotated[int, Path(ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX)]


def _validate_instruction_bytes(value: str) -> str:
    if len(value.encode("utf-8")) > MAX_REVIEW_INSTRUCTION_BYTES:
        raise ValueError(
            f"instruction exceeds the {MAX_REVIEW_INSTRUCTION_BYTES}-byte limit"
        )
    return value


Instruction = Annotated[
    str,
    Field(max_length=MAX_REVIEW_INSTRUCTION_BYTES),
    AfterValidator(_validate_instruction_bytes),
]


class _StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartJobRequest(_StrictRequest):
    apex_domain_id: RequestApexId
    operation: StartOperation
    target_package_id: RequestNonzeroPackageId | None = None
    instruction: Instruction | None = None


class ReviewRequest(_StrictRequest):
    action: ReviewAction
    expected_review_epoch: int = Field(strict=True, gt=0)
    expected_candidate_digest: str | None = Field(
        default=None,
        min_length=64,
        max_length=64,
        pattern="^[0-9a-f]{64}$",
    )
    instruction: Instruction | None = None


class DeletePackageRequest(_StrictRequest):
    replacements: dict[ReplacementApexId, ReplacementPackageId] = Field(
        default_factory=dict
    )


__all__ = [
    "DeletePackageRequest",
    "JobId",
    "PackageId",
    "PackageStatus",
    "ReviewRequest",
    "StartJobRequest",
]
