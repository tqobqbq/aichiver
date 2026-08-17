from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session, global_execution_scope
from webarchiver.api.keyset import (
    CursorError,
    cursor_http_error,
    cursor_int,
    decode_cursor,
    encode_cursor,
)
from webarchiver.integer_limits import (
    SIGNED_INT32_MAX,
    SIGNED_INT32_MIN,
    validate_nonzero_signed_int32,
)
from webarchiver.site_ai.candidate_store import CandidateStoreError
from webarchiver.route_packages.routing import GlobalExecutionScope
from webarchiver.site_ai.console_service import (
    DEFAULT_CONTENT_PAGE_BYTES,
    MAX_CONTENT_PAGE_BYTES,
    MAX_FILE_LIST_PAGE,
    SiteAiConsoleService,
)
from webarchiver.site_ai.package_releases import PackageReleaseError
from webarchiver.site_ai.package_repository import PackageRepositoryError
from webarchiver.site_ai.package_tree import PackageTreeError
from webarchiver.site_ai.workflow_state import (
    MAX_REVIEW_INSTRUCTION_BYTES,
    WorkflowConflict,
    WorkflowInvariantError,
    WorkflowNotFound,
)

_LOG = logging.getLogger(__name__)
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


def _disable_http_caching(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/api/site-ai",
    tags=["site-ai"],
    dependencies=[Depends(_disable_http_caching)],
)


def _console_service(request: Request) -> SiteAiConsoleService:
    try:
        return request.app.state.site_ai_runtime.require_console_service()
    except Exception as exc:
        _LOG.warning("Site-AI console service is unavailable", exc_info=True)
        raise HTTPException(
            status_code=503,
            detail="Site-AI workflow unavailable",
        ) from exc


def _snapshot_error(kind: str) -> HTTPException:
    _LOG.warning("Site-AI %s snapshot is unavailable", kind, exc_info=True)
    return HTTPException(
        status_code=409,
        detail=f"Site-AI {kind} snapshot is unavailable or inconsistent",
    )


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


@router.get("/packages")
def list_packages(
    status: PackageStatus | None = None,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(_console_service),
) -> dict[str, object]:
    filters = {"status": status}
    try:
        key = (
            decode_cursor(cursor, "site-ai-packages", filters=filters)
            if cursor
            else None
        )
        before_id = (
            cursor_int(
                key,
                "package_id",
                minimum=SIGNED_INT32_MIN,
                maximum=SIGNED_INT32_MAX,
            )
            if key is not None
            else None
        )
    except CursorError as exc:
        raise cursor_http_error(exc) from exc
    try:
        page = service.list_packages(
            db,
            status=status,
            before_id=before_id,
            limit=limit,
        )
    except WorkflowInvariantError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    payload = page.payload()
    payload["next_cursor"] = (
        encode_cursor(
            "site-ai-packages",
            {"package_id": page.next_id},
            filters=filters,
        )
        if page.next_id is not None
        else None
    )
    return payload


@router.get("/packages/{package_id}")
def get_package(
    package_id: PackageId,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(_console_service),
) -> dict[str, object]:
    try:
        return service.package(db, package_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except WorkflowInvariantError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/packages/{package_id}/files")
def list_package_files(
    package_id: PackageId,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=MAX_FILE_LIST_PAGE),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(_console_service),
) -> dict[str, object]:
    try:
        return service.package_files(
            db,
            package_id=package_id,
            offset=offset,
            limit=limit,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (PackageReleaseError, PackageRepositoryError, PackageTreeError) as exc:
        raise _snapshot_error("package") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/packages/{package_id}/files/{relative_path:path}")
def get_package_file(
    package_id: PackageId,
    relative_path: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(
        default=DEFAULT_CONTENT_PAGE_BYTES,
        ge=4,
        le=MAX_CONTENT_PAGE_BYTES,
    ),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(_console_service),
) -> dict[str, object]:
    try:
        return service.package_file(
            db,
            package_id=package_id,
            relative_path=relative_path,
            offset=offset,
            limit=limit,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (PackageReleaseError, PackageRepositoryError, PackageTreeError) as exc:
        raise _snapshot_error("package") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/jobs")
def list_jobs(
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(_console_service),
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
    except CandidateStoreError as exc:
        raise _snapshot_error("candidate") from exc
    except WorkflowInvariantError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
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
    service: SiteAiConsoleService = Depends(_console_service),
) -> dict[str, object]:
    try:
        return service.start_job(
            db,
            apex_domain_id=request.apex_domain_id,
            operation=request.operation,
            target_package_id=request.target_package_id,
            instruction=request.instruction,
        )
    except WorkflowNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (WorkflowConflict, WorkflowInvariantError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PackageRepositoryError as exc:
        raise _snapshot_error("package publication base") from exc


@router.get("/jobs/{job_id}")
def get_job(
    job_id: JobId,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(_console_service),
) -> dict[str, object]:
    try:
        return service.job(db, job_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CandidateStoreError as exc:
        raise _snapshot_error("candidate") from exc
    except WorkflowInvariantError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/review", status_code=202)
def review_job(
    job_id: JobId,
    request: ReviewRequest,
    service: SiteAiConsoleService = Depends(_console_service),
) -> dict[str, object]:
    try:
        return service.review_job(
            job_id=job_id,
            action=request.action,
            expected_digest=request.expected_candidate_digest,
            expected_review_epoch=request.expected_review_epoch,
            instruction=request.instruction,
        )
    except WorkflowNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (WorkflowConflict, WorkflowInvariantError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CandidateStoreError as exc:
        raise _snapshot_error("candidate") from exc
    except (PackageReleaseError, PackageRepositoryError) as exc:
        raise _snapshot_error("package") from exc


@router.post("/jobs/{job_id}/cancel", status_code=202)
def cancel_job(
    job_id: JobId,
    _scope: GlobalExecutionScope = Depends(global_execution_scope),
    service: SiteAiConsoleService = Depends(_console_service),
) -> dict[str, object]:
    try:
        return service.cancel_job(job_id=job_id)
    except WorkflowNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (WorkflowConflict, WorkflowInvariantError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CandidateStoreError as exc:
        raise _snapshot_error("candidate") from exc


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
    service: SiteAiConsoleService = Depends(_console_service),
) -> dict[str, object]:
    try:
        return service.candidate_diff(
            db,
            job_id=job_id,
            expected_digest=candidate_digest,
            offset=offset,
            limit=limit,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (
        CandidateStoreError,
        PackageReleaseError,
        PackageRepositoryError,
        PackageTreeError,
    ) as exc:
        raise _snapshot_error("candidate diff") from exc
    except (WorkflowConflict, WorkflowInvariantError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
    service: SiteAiConsoleService = Depends(_console_service),
) -> dict[str, object]:
    try:
        return service.candidate_files(
            db,
            job_id=job_id,
            expected_digest=candidate_digest,
            offset=offset,
            limit=limit,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (CandidateStoreError, PackageTreeError) as exc:
        raise _snapshot_error("candidate") from exc
    except (WorkflowConflict, WorkflowInvariantError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
    service: SiteAiConsoleService = Depends(_console_service),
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
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (CandidateStoreError, PackageTreeError) as exc:
        raise _snapshot_error("candidate") from exc
    except (WorkflowConflict, WorkflowInvariantError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/packages/{package_id}/delete", status_code=202)
def delete_package(
    package_id: PackageId,
    request: DeletePackageRequest,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(_console_service),
) -> dict[str, object]:
    try:
        return service.start_delete(
            db,
            package_id=package_id,
            replacements=request.replacements,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (WorkflowConflict, WorkflowInvariantError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


__all__ = ["router"]
