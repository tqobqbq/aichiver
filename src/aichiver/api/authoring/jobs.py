from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.packages.dependencies import console_errors, console_service
from aichiver.api.packages.schemas import JobId, ReviewRequest, StartJobRequest
from aichiver.api.pagination import cursor_int, decode_cursor, encode_cursor
from aichiver.authoring.conversations import ConversationAudit
from aichiver.config import get_settings
from aichiver.db.enums import LlmState
from aichiver.db.list_search import SearchMode
from aichiver.packages.console.service import SiteAiConsoleService

router = APIRouter()


@router.get("/jobs")
def list_jobs(
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    state: LlmState | None = None,
    offset: int = Query(default=0, ge=0, le=2147483647),
    q: str = Query(default="", max_length=255),
    match: SearchMode = "exact",
    search_by: Literal["job", "apex", "package", "conversation"] = "job",
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    filters = {"q": q.strip(), "match": match, "state": state, "search_by": search_by}
    before_id = cursor_int(decode_cursor(cursor, "site-ai-jobs", filters=filters), "job_id", minimum=None) if cursor else None
    with console_errors():
        page = service.list_jobs(db, before_id=before_id, limit=limit, state=state, offset=offset, q=q.strip(), match=match, search_by=search_by)
    return {
        "items": [{**row, "execution_paused": get_settings().console_only} for row in page.rows],
        "has_more": page.has_more,
        "next_cursor": None if page.next_id is None else encode_cursor("site-ai-jobs", {"job_id": page.next_id}, filters=filters),
    }


@router.post("/jobs", status_code=202)
def start_job(
    request: StartJobRequest,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        return service.start_job(
            db,
            apex_domain_id=request.apex_domain_id,
            operation=request.operation,
            target_package_id=request.target_package_id,
            instruction=request.instruction,
        )


@router.get("/jobs/{job_id}")
def get_job(
    job_id: JobId,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        result = service.job(db, job_id)
        return {**result, "execution_paused": get_settings().console_only,
                "review_evidence": ConversationAudit(service.audit_root).candidate_evidence(job_id, result["candidate_commit_oid"])}


@router.post("/jobs/{job_id}/review", status_code=202)
def review_job(
    job_id: JobId,
    request: ReviewRequest,
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        return service.review_job(
            job_id=job_id,
            action=request.action,
            expected_commit_oid=request.expected_candidate_commit_oid,
            expected_review_epoch=request.expected_review_epoch,
            instruction=request.instruction,
        )


@router.post("/jobs/{job_id}/cancel", status_code=202)
def cancel_job(job_id: JobId, service: SiteAiConsoleService = Depends(console_service)) -> dict[str, object]:
    with console_errors():
        return service.cancel_job(job_id=job_id)


@router.post("/jobs/{job_id}/resume", status_code=202)
def resume_job(job_id: JobId, service: SiteAiConsoleService = Depends(console_service)) -> dict[str, object]:
    with console_errors():
        return service.resume_job(job_id=job_id)


__all__ = ["router"]
