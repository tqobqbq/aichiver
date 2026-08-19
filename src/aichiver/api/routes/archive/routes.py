from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session, global_execution_scope
from aichiver.api.routes.archive.history import router as history_router
from aichiver.api.routes.archive.identities import router as identities_router
from aichiver.api.routes.archive.schemas import (
    COMMIT_INDETERMINATE_MESSAGE,
    COMMIT_INDETERMINATE_OPENAPI,
)
from aichiver.application.archive.service import (
    ArchiveCommitOutcomeUnknown,
    ArchiveService,
)
from aichiver.artifact_locator import artifact_id_wire
from aichiver.capture_identity import capture_id_wire
from aichiver.execution_gates.admission import GlobalExecutionScope
from aichiver.time import unix_seconds


router = APIRouter(prefix="/api/archive", tags=["archive"])
router.include_router(identities_router)
router.include_router(history_router)


def runtime_archive_service(request: Request) -> ArchiveService:
    """Resolve the one application facade owned by the production runtime."""

    try:
        return request.app.state.runtime_manager.require_execution().archive_service
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="execution boundary unavailable",
        ) from exc


def archive_commit_outcome_unknown_response(
    _request: Request,
    exc: ArchiveCommitOutcomeUnknown,
) -> JSONResponse:
    """Expose the original candidate without turning uncertainty into a retry."""

    receipt = exc.receipt
    return JSONResponse(
        status_code=202,
        content={
            "status": "commit_indeterminate",
            "capture_kind": receipt.intent.capture_kind,
            "capture_id": capture_id_wire(receipt.result.capture_id),
            "url": receipt.expected_url,
            "next_action": COMMIT_INDETERMINATE_MESSAGE,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/captures",
    status_code=201,
    responses={202: COMMIT_INDETERMINATE_OPENAPI},
)
def create_archive_capture(
    payload: dict[str, object],
    db: Session = Depends(db_session),
    execution_scope: GlobalExecutionScope = Depends(global_execution_scope),
    service: ArchiveService = Depends(runtime_archive_service),
) -> dict[str, object]:
    url = payload.get("url")
    method = payload.get("method", "get")
    body = payload.get("body", "")
    content_type = payload.get("content_type")
    proxy_url = payload.get("proxy_url")
    if not isinstance(url, str) or not url.strip():
        raise HTTPException(status_code=400, detail="url is required")
    if not isinstance(method, str):
        raise HTTPException(status_code=400, detail="method must be get or post")
    if not isinstance(body, (str, bytes)):
        raise HTTPException(status_code=400, detail="body must be text or bytes")
    if content_type is not None and not isinstance(content_type, str):
        raise HTTPException(status_code=400, detail="content_type must be a string")
    if proxy_url is not None and not isinstance(proxy_url, str):
        raise HTTPException(status_code=400, detail="proxy_url must be a string")
    result = service.capture_url(
        db,
        url.strip(),
        proxy_url=(
            proxy_url.strip()
            if isinstance(proxy_url, str) and proxy_url.strip()
            else None
        ),
        request_method=method,
        request_body=body,
        request_content_type=content_type,
        execution_scope=execution_scope,
    )
    response = dict(result)
    response.pop("url", None)
    response["capture_id"] = capture_id_wire(response["capture_id"])
    for key in (
        "artifact_id",
        "request_artifact_id",
        "response_artifact_id",
    ):
        artifact_id = response.get(key)
        if artifact_id is not None:
            response[key] = artifact_id_wire(artifact_id)
    response["finished_at"] = unix_seconds(response["finished_at"])
    return response


__all__ = [
    "archive_commit_outcome_unknown_response",
    "create_archive_capture",
    "router",
    "runtime_archive_service",
]
