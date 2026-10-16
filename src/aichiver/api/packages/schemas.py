from __future__ import annotations
from typing import Annotated, Literal
from fastapi import Path, Query
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.packages.console.contracts import (
    MAX_REVIEW_INSTRUCTION_BYTES,
    MAX_CONTENT_PAGE_BYTES,
    MAX_FILE_LIST_PAGE,
)

def _nonzero_package_id(value: int) -> int:
    if value == 0:
        raise ValueError("target package ID must not be the built-in package 0")
    return value


PackageStatus = Literal["active", "updating"]
StartOperation = Literal["select", "repair"]
ReviewAction = Literal["modify", "reject", "accept"]
RequestApexId = Annotated[
    int, Field(strict=True, ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX)
]
RequestNonzeroPackageId = Annotated[
    int,
    Field(strict=True, ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX),
    AfterValidator(_nonzero_package_id),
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
    target_package_id: RequestNonzeroPackageId | None = None
    instruction: Instruction | None = None


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: ReviewAction
    expected_review_epoch: int = Field(strict=True, gt=0)
    expected_candidate_commit_oid: str = Field(min_length=1, max_length=64)
    instruction: Instruction | None = None
