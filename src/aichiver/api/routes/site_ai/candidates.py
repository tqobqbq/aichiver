from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.routes.site_ai.dependencies import console_http_error, console_service
from aichiver.api.routes.site_ai.schemas import JobId
from aichiver.site_ai.console.contracts import (
    DEFAULT_CONTENT_PAGE_BYTES,
    MAX_CONTENT_PAGE_BYTES,
    MAX_FILE_LIST_PAGE,
)
from aichiver.site_ai.console.errors import ConsoleError
from aichiver.site_ai.console.service import SiteAiConsoleService


router = APIRouter()


@router.get("/jobs/{job_id}/candidate/diff")
def candidate_diff(
    job_id: JobId,
    candidate_digest: str = Query(
        ...,
        min_length=64,
        max_length=64,
        pattern="^[0-9a-f]{64}$",
    ),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(
        default=DEFAULT_CONTENT_PAGE_BYTES,
        ge=4,
        le=MAX_CONTENT_PAGE_BYTES,
    ),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    try:
        return service.candidate_diff(
            db,
            job_id=job_id,
            expected_digest=candidate_digest,
            offset=offset,
            limit=limit,
        )
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


@router.get("/jobs/{job_id}/candidate/files")
def list_candidate_files(
    job_id: JobId,
    candidate_digest: str = Query(
        ...,
        min_length=64,
        max_length=64,
        pattern="^[0-9a-f]{64}$",
    ),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=MAX_FILE_LIST_PAGE),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    try:
        return service.candidate_files(
            db,
            job_id=job_id,
            expected_digest=candidate_digest,
            offset=offset,
            limit=limit,
        )
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


@router.get("/jobs/{job_id}/candidate/files/{relative_path:path}")
def get_candidate_file(
    job_id: JobId,
    relative_path: str,
    candidate_digest: str = Query(
        ...,
        min_length=64,
        max_length=64,
        pattern="^[0-9a-f]{64}$",
    ),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(
        default=DEFAULT_CONTENT_PAGE_BYTES,
        ge=4,
        le=MAX_CONTENT_PAGE_BYTES,
    ),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    try:
        return service.candidate_file(
            db,
            job_id=job_id,
            relative_path=relative_path,
            expected_digest=candidate_digest,
            offset=offset,
            limit=limit,
        )
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


__all__ = ["router"]
