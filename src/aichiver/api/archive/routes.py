from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from aichiver.api.deps import app_resources, db_session
from aichiver.api.archive.history import router as history_router
from aichiver.api.archive.identities import router as identities_router
from aichiver.crawl.capture_requests import request_status
from aichiver.db.models import CaptureRequest
from aichiver.packages.contracts import (
    PackageCallFailed,
    PackageCallTimedOut,
    PackageRuntimeError,
)
from aichiver.url_identity import canonical_wire_url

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
        url = canonical_wire_url(payload.url)
        if payload.method == "get" and (payload.body or payload.content_type is not None):
            raise ValueError("GET capture cannot include a request body or Content-Type")
        identity = resources.capture_requests.submit(
            db, url=url, method=payload.method.upper(), body=payload.body.encode("utf-8"),
            content_type=payload.content_type, proxy_url=payload.proxy_url, max_seconds=payload.max_seconds,
        )
    except (TypeError, ValueError) as failure:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(failure)) from failure
    try:
        result = resources.capture_requests.execute(db, identity)
    except PackageCallTimedOut as failure:
        raise HTTPException(status_code=504, detail="package capture timed out") from failure
    except PackageCallFailed as failure:
        raise HTTPException(status_code=502, detail="package capture failed") from failure
    except PackageRuntimeError as failure:
        raise HTTPException(status_code=503, detail="package is unavailable") from failure
    if result.get("status") in {"pending", "running"}:
        response.status_code = 202
    elif result.get("status") == "failed":
        response.status_code = 502
    return result


@router.get("/capture-requests/{request_id}")
def get_capture_request(request_id: int, db: Session = Depends(db_session)) -> dict:
    saved = db.get(CaptureRequest, request_id)
    if saved is None:
        raise HTTPException(status_code=404, detail="capture request not found")
    return request_status(saved)


__all__ = ["ArchiveCaptureRequest", "create_archive_capture", "router"]
