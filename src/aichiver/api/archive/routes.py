from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from site_package_sdk import CaptureRef
from aichiver.api.deps import app_resources, db_session
from aichiver.api.archive.history import router as history_router
from aichiver.api.archive.identities import router as identities_router
from aichiver.capture_identity import capture_finished_at, capture_id_wire
from aichiver.packages.context.packages import url_package_id
from aichiver.packages.contracts import (
    PackageCallFailed,
    PackageCallTimedOut,
    PackageRuntimeError,
)
from aichiver.time import unix_seconds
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
    db: Session = Depends(db_session),
) -> dict[str, object]:
    """Ask the current package to decide whether and how to archive a request."""
    resources = app_resources(request)
    if not resources.coordinator.accepting:
        raise HTTPException(status_code=503, detail="application is stopping")
    try:
        url = canonical_wire_url(payload.url)
        if payload.method == "get" and (payload.body or payload.content_type is not None):
            raise ValueError("GET capture cannot include a request body or Content-Type")
        package_id = url_package_id(db, url)
    except (TypeError, ValueError) as failure:
        raise HTTPException(status_code=400, detail=str(failure)) from failure
    except PackageRuntimeError as failure:
        raise HTTPException(status_code=409, detail=str(failure)) from failure
    finally:
        db.rollback()
    kwargs: dict[str, object] = {
        "url": url, "method": payload.method.upper(),
        "body": payload.body.encode("utf-8"), "content_type": payload.content_type,
    }
    if payload.proxy_url:
        kwargs["proxy_url"] = payload.proxy_url
    try:
        result = resources.package_runtime.call(
            package_id, "router", "capture_url", kwargs,
            url=url, timeout=payload.max_seconds,
        )
    except PackageCallTimedOut as failure:
        raise HTTPException(status_code=504, detail="package capture timed out") from failure
    except PackageCallFailed as failure:
        raise HTTPException(status_code=502, detail="package capture failed") from failure
    except PackageRuntimeError as failure:
        raise HTTPException(status_code=503, detail="package is unavailable") from failure
    if result is None:
        return {"status": "skipped", "url": url}
    if isinstance(result, CaptureRef):
        return {
            "status": "captured", "url": url, "capture_kind": result.kind,
            "capture_id": capture_id_wire(result.id),
            "finished_at": unix_seconds(capture_finished_at(result.id)),
        }
    if isinstance(result, dict):
        return {"url": url, **result}
    raise HTTPException(status_code=500, detail="invalid package capture result")


__all__ = ["ArchiveCaptureRequest", "create_archive_capture", "router"]
