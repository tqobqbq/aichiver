from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from aichiver.api.deps import app_resources, db_session
from aichiver.api.request_body import MAX_CAPTURE_BODY_BYTES
from aichiver.api.archive.history import router as history_router
from aichiver.api.archive.identities import router as identities_router
from aichiver.crawl.capture_requests import request_status
from aichiver.db.models import CaptureRequest
from aichiver.packages.contracts import HostProcessingError, PackageRuntimeError

router = APIRouter(prefix="/api/archive", tags=["archive"])
router.include_router(identities_router)
router.include_router(history_router)


class ArchiveCaptureRequest(BaseModel):
    url: str = Field(min_length=1)
    method: Literal["get", "post"] = "get"
    body: str = ""
    content_type: str | None = None
    proxy_url: str | None = None
    max_seconds: float = Field(default=300.0, gt=0, allow_inf_nan=False)


@router.post("/captures", status_code=201)
def create_archive_capture(
    payload: ArchiveCaptureRequest,
    request: Request,
    response: Response,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    """Process a complete request through its site package."""
    resources = app_resources(request)
    if not resources.coordinator.accepting:
        raise HTTPException(status_code=503, detail="application is stopping")
    try:
        body = payload.body.encode("utf-8")
        if payload.method == "post" and len(body) > MAX_CAPTURE_BODY_BYTES:
            raise HTTPException(status_code=413, detail="POST capture body must not exceed 1 MiB")
        identity = resources.capture_requests.submit(
            db, url=payload.url, method=payload.method.upper(), body=body,
            content_type=payload.content_type, proxy_url=payload.proxy_url, max_seconds=payload.max_seconds,
        )
    except (TypeError, ValueError) as failure:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(failure)) from failure
    try:
        result = resources.capture_requests.execute(db, identity)
    except (PackageRuntimeError, HostProcessingError):
        result = request_status(db.get(CaptureRequest, identity))
    if result.get("status") in {"pending", "running"}:
        response.status_code = 202
    elif result.get("status") == "settlement_failed":
        response.status_code = 503
    elif result.get("status") == "failed":
        response.status_code = {
            "script": 502, "timeout": 504, "host": 503, "unexpected": 500,
        }.get(result.get("failure_kind"), 502)
    return result


@router.get("/capture-requests/{request_id}")
def get_capture_request(request_id: int, db: Session = Depends(db_session)) -> dict:
    saved = db.get(CaptureRequest, request_id)
    if saved is None:
        raise HTTPException(status_code=404, detail="capture request not found")
    return request_status(saved)


__all__ = ["ArchiveCaptureRequest", "create_archive_capture", "router"]
