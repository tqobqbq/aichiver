from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session, global_execution_scope
from aichiver.api.pagination import (
    CursorError,
    cursor_http_error,
    cursor_int,
    decode_cursor,
    encode_cursor,
)
from aichiver.api.routes.site_ai.dependencies import (
    authoring_runtime,
    console_http_error,
    console_service,
)
from aichiver.api.routes.site_ai.schemas import (
    JobId,
    KnowledgeApexDomainId,
    KnowledgeCandidateCommitOid,
    KnowledgePromotionReceipt,
    KnowledgeProposalResponse,
    KnowledgeReviewEpoch,
    OptionalKnowledgeManifestSha256,
    PromoteKnowledgeRequest,
    ReviewRequest,
    StartJobRequest,
)
from aichiver.execution_gates.admission import GlobalExecutionScope
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.site_ai.console.errors import ConsoleError
from aichiver.site_ai.console.service import SiteAiConsoleService

router = APIRouter()


@router.get("/jobs")
def list_jobs(
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    try:
        key = decode_cursor(cursor, "site-ai-jobs") if cursor else None
        before_id = (
            cursor_int(
                key,
                "job_id",
                minimum=SIGNED_INT32_MIN,
                maximum=SIGNED_INT32_MAX,
            )
            if key is not None
            else None
        )
    except CursorError as exc:
        raise cursor_http_error(exc) from exc
    try:
        page = service.list_jobs(db, before_id=before_id, limit=limit)
    except ConsoleError as exc:
        raise console_http_error(exc) from exc
    payload = page.payload()
    payload["next_cursor"] = (
        encode_cursor("site-ai-jobs", {"job_id": page.next_id})
        if page.next_id is not None
        else None
    )
    return payload


@router.post("/jobs", status_code=202)
def start_job(
    request: StartJobRequest,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
    _authoring: object = Depends(authoring_runtime),
) -> dict[str, object]:
    try:
        return service.start_job(
            db,
            apex_domain_id=request.apex_domain_id,
            operation=request.operation,
            target_package_id=request.target_package_id,
            instruction=request.instruction,
        )
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


@router.get("/jobs/{job_id}")
def get_job(
    job_id: JobId,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    try:
        return service.job(db, job_id)
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


@router.get(
    "/jobs/{job_id}/knowledge-proposal",
    response_model=KnowledgeProposalResponse,
)
def inspect_knowledge_proposal(
    job_id: JobId,
    apex_domain_id: KnowledgeApexDomainId,
    candidate_commit_oid: KnowledgeCandidateCommitOid,
    review_epoch: KnowledgeReviewEpoch,
    expected_manifest_sha256: OptionalKnowledgeManifestSha256 = None,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    try:
        return service.inspect_knowledge_proposal(
            db,
            job_id=job_id,
            apex_domain_id=apex_domain_id,
            candidate_commit_oid=candidate_commit_oid,
            review_epoch=review_epoch,
            expected_manifest_sha256=expected_manifest_sha256,
        )
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


@router.post(
    "/jobs/{job_id}/knowledge-proposal/promote",
    response_model=KnowledgePromotionReceipt,
)
def promote_knowledge_proposal(
    job_id: JobId,
    request: PromoteKnowledgeRequest,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    try:
        return service.promote_knowledge_proposal(
            db,
            job_id=job_id,
            apex_domain_id=request.apex_domain_id,
            candidate_commit_oid=request.candidate_commit_oid,
            review_epoch=request.review_epoch,
            manifest_sha256=request.manifest_sha256,
            candidate_path=request.candidate_path,
            candidate_sha256=request.candidate_sha256,
            approved_path=request.approved_path,
            reviewed_content=request.reviewed_content,
            expected_approved_sha256=request.expected_approved_sha256,
            reviewed_generic_attestation=request.reviewed_generic_attestation,
        )
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


@router.post("/jobs/{job_id}/review", status_code=202)
def review_job(
    job_id: JobId,
    request: ReviewRequest,
    http_request: Request,
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    if request.action == "modify":
        authoring_runtime(http_request)
    try:
        return service.review_job(
            job_id=job_id,
            action=request.action,
            expected_commit_oid=request.expected_candidate_commit_oid,
            expected_review_epoch=request.expected_review_epoch,
            instruction=request.instruction,
        )
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


@router.post("/jobs/{job_id}/cancel", status_code=202)
def cancel_job(
    job_id: JobId,
    _scope: GlobalExecutionScope = Depends(global_execution_scope),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    try:
        return service.cancel_job(job_id=job_id)
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


__all__ = ["router"]
