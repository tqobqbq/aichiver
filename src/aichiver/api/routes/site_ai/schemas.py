from __future__ import annotations

from typing import Annotated, Literal

from fastapi import Path, Query
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from aichiver.integer_limits import (
    SIGNED_INT32_MAX,
    SIGNED_INT32_MIN,
    SIGNED_INT64_MAX,
    validate_nonzero_signed_int32,
)
from aichiver.site_ai.authoring.review.proposals import MAX_PROPOSAL_TOPIC_BYTES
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


def _validate_candidate_commit_oid(value: str) -> str:
    if value != value.strip() or "\x00" in value or len(value.encode("utf-8")) > 128:
        raise ValueError("candidate commit OID must be normalized opaque text")
    return value


KnowledgeApexDomainId = Annotated[
    int,
    Query(ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX),
]
KnowledgeCandidateCommitOid = Annotated[
    str,
    Query(min_length=1, max_length=128),
    AfterValidator(_validate_candidate_commit_oid),
]
KnowledgeReviewEpoch = Annotated[
    int,
    Query(gt=0, le=SIGNED_INT64_MAX),
]
OptionalKnowledgeManifestSha256 = Annotated[
    str | None,
    Query(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$"),
]

Sha256 = Annotated[
    str,
    Field(strict=True, min_length=64, max_length=64, pattern="^[0-9a-f]{64}$"),
]
CandidateCommitOid = Annotated[
    str,
    Field(strict=True, min_length=1, max_length=128),
    AfterValidator(_validate_candidate_commit_oid),
]
ReviewEpoch = Annotated[
    int,
    Field(strict=True, gt=0, le=SIGNED_INT64_MAX),
]
KnowledgePath = Annotated[
    str,
    Field(strict=True, min_length=1, max_length=1024),
]


def _validate_reviewed_knowledge_bytes(value: str) -> str:
    if len(value.encode("utf-8")) > MAX_PROPOSAL_TOPIC_BYTES:
        raise ValueError(
            f"reviewed knowledge exceeds the {MAX_PROPOSAL_TOPIC_BYTES}-byte limit"
        )
    return value


ReviewedKnowledge = Annotated[
    str,
    Field(strict=True, min_length=1, max_length=MAX_PROPOSAL_TOPIC_BYTES),
    AfterValidator(_validate_reviewed_knowledge_bytes),
]
KnowledgeTimestamp = Annotated[str, Field(min_length=1, max_length=256)]
ApprovedByteCount = Annotated[
    int,
    Field(strict=True, gt=0, le=MAX_PROPOSAL_TOPIC_BYTES),
]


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


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartJobRequest(_StrictModel):
    apex_domain_id: RequestApexId
    operation: StartOperation
    target_package_id: RequestNonzeroPackageId | None = None
    instruction: Instruction | None = None


class ReviewRequest(_StrictModel):
    action: ReviewAction
    expected_review_epoch: int = Field(strict=True, gt=0)
    expected_candidate_commit_oid: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
    )
    instruction: Instruction | None = None


class DeletePackageRequest(_StrictModel):
    replacements: dict[ReplacementApexId, ReplacementPackageId] = Field(
        default_factory=dict
    )


class PromoteKnowledgeRequest(_StrictModel):
    apex_domain_id: RequestApexId
    candidate_commit_oid: CandidateCommitOid
    review_epoch: ReviewEpoch
    manifest_sha256: Sha256
    candidate_path: KnowledgePath
    candidate_sha256: Sha256
    approved_path: KnowledgePath
    reviewed_content: ReviewedKnowledge
    expected_approved_sha256: Sha256 | None
    reviewed_generic_attestation: Literal[True]


class KnowledgeProposalTopicResponse(_StrictModel):
    candidate_path: KnowledgePath
    candidate_sha256: Sha256
    content: ReviewedKnowledge
    suggested_approved_path: KnowledgePath
    expected_approved_sha256: Sha256 | None
    promoted: bool


class KnowledgeProposalResponse(_StrictModel):
    profile: Literal["aichiver-site-ai-knowledge-proposal-v1"]
    job_id: RequestApexId
    apex_domain_id: RequestApexId
    candidate_commit_oid: CandidateCommitOid
    review_epoch: ReviewEpoch
    manifest_sha256: Sha256
    captured_at: KnowledgeTimestamp
    topics: list[KnowledgeProposalTopicResponse]
    requires_explicit_promotion: Literal[True]


class KnowledgePromotionReceipt(_StrictModel):
    profile: Literal["aichiver-site-ai-knowledge-promotion-v1"]
    promoted_at: KnowledgeTimestamp
    job_id: RequestApexId
    apex_domain_id: RequestApexId
    candidate_commit_oid: CandidateCommitOid
    review_epoch: ReviewEpoch
    manifest_sha256: Sha256
    candidate_path: KnowledgePath
    candidate_sha256: Sha256
    approved_path: KnowledgePath
    previous_approved_sha256: Sha256 | None
    approved_sha256: Sha256
    approved_bytes: ApprovedByteCount
    reviewed_generic_attestation: Literal[True]


__all__ = [
    "DeletePackageRequest",
    "JobId",
    "KnowledgeApexDomainId",
    "KnowledgeCandidateCommitOid",
    "KnowledgePromotionReceipt",
    "KnowledgeProposalResponse",
    "KnowledgeReviewEpoch",
    "OptionalKnowledgeManifestSha256",
    "PackageId",
    "PackageStatus",
    "PromoteKnowledgeRequest",
    "ReviewRequest",
    "StartJobRequest",
]
