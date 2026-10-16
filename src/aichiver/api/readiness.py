from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from aichiver.api.deps import app_resources, db_session
from aichiver.application.platform.readiness import build_readiness_snapshot

router = APIRouter(prefix="/api/readiness", tags=["readiness"])


@router.get("")
def get_readiness(request: Request, db: Session = Depends(db_session)) -> dict[str, object]:
    resources = app_resources(request)
    snapshot = build_readiness_snapshot(db, storage=resources.script_resources.storage)
    snapshot["runtime"] = resources.status_snapshot()
    snapshot["authoring_preflight"] = resources.authoring_preflight
    return snapshot
