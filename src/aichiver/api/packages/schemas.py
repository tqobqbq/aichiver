from __future__ import annotations
from typing import Annotated, Literal
from fastapi import Path, Query
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.packages.console.contracts import (
    MAX_REVIEW_INSTRUCTION_BYTES,
    MAX_CONTENT_PAGE_BYTES,
    MAX_FILE_LIST_PAGE,
)

StartOperation = Literal["select", "repair"]
ReviewAction = Literal["modify", "reject", "accept"]
RequestApexId = Annotated[
    int, Field(strict=True, ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX)
]
RequestPackageId = Annotated[
    int,
    Field(strict=True, ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX),
]
PackageId = Annotated[int, Path(ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX)]
JobId = Annotated[int, Path(ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX)]
SourceOffset = Annotated[int, Query(ge=0)]
SourceListLimit = Annotated[int, Query(ge=1, le=MAX_FILE_LIST_PAGE)]
SourceContentLimit = Annotated[int, Query(ge=4, le=MAX_CONTENT_PAGE_BYTES)]
CandidateRevision = Annotated[str, Query(min_length=1, max_length=128)]


def _validate_instruction_bytes(value: str) -> str:
    if len(value.encode()) > MAX_REVIEW_INSTRUCTION_BYTES:
        raise ValueError(
            f"instruction exceeds the {MAX_REVIEW_INSTRUCTION_BYTES}-byte limit"
        )
    return value


Instruction = Annotated[
    str,
    Field(max_length=MAX_REVIEW_INSTRUCTION_BYTES),
    AfterValidator(_validate_instruction_bytes),
]


class StartJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    apex_domain_id: RequestApexId
    operation: StartOperation
    target_package_id: RequestPackageId | None = None
    instruction: Instruction | None = None

    @model_validator(mode="after")
    def validate_target(self) -> StartJobRequest:
        if self.operation == "select" and self.target_package_id is not None:
            raise ValueError("select chooses its package inside the LLM workflow")
        if self.operation == "repair" and self.target_package_id is None:
            raise ValueError("repair requires a target package")
        return self


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: ReviewAction
    expected_review_epoch: int = Field(strict=True, gt=0)
    expected_candidate_commit_oid: str = Field(min_length=1, max_length=64)
    instruction: Instruction | None = None

    @model_validator(mode="after")
    def validate_instruction(self) -> ReviewRequest:
        if (self.action == "modify") != (self.instruction is not None):
            raise ValueError("an instruction is required for, and only for, modify")
        if self.instruction is not None and not self.instruction.strip():
            raise ValueError("review instruction is required")
        return self
