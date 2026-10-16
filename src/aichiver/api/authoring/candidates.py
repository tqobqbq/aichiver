from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.packages.dependencies import console_errors, console_service
from aichiver.api.packages.schemas import (
    JobId,
    CandidateRevision,
    SourceOffset,
    SourceListLimit,
    SourceContentLimit,
)
from aichiver.packages.console.contracts import DEFAULT_CONTENT_PAGE_BYTES
from aichiver.packages.console.service import SiteAiConsoleService

router = APIRouter()


@router.get("/jobs/{job_id}/candidate/diff")
def candidate_diff(
    job_id: JobId,
    candidate_commit_oid: CandidateRevision,
    offset: SourceOffset = 0,
    limit: SourceContentLimit = DEFAULT_CONTENT_PAGE_BYTES,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        return service.candidate_diff(
            db,
            job_id=job_id,
            expected_commit_oid=candidate_commit_oid,
            offset=offset,
            limit=limit,
        )


@router.get("/jobs/{job_id}/candidate/files")
def list_candidate_files(
    job_id: JobId,
    candidate_commit_oid: CandidateRevision,
    offset: SourceOffset = 0,
    limit: SourceListLimit = 100,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        return service.candidate_files(
            db,
            job_id=job_id,
            expected_commit_oid=candidate_commit_oid,
            offset=offset,
            limit=limit,
        )


@router.get("/jobs/{job_id}/candidate/files/{relative_path:path}")
def get_candidate_file(
    job_id: JobId,
    relative_path: str,
    candidate_commit_oid: CandidateRevision,
    offset: SourceOffset = 0,
    limit: SourceContentLimit = DEFAULT_CONTENT_PAGE_BYTES,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        return service.candidate_file(
            db,
            job_id=job_id,
            relative_path=relative_path,
            expected_commit_oid=candidate_commit_oid,
            offset=offset,
            limit=limit,
        )


__all__ = ["router"]
