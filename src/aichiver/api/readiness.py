from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from aichiver.api.deps import app_resources, db_session
from aichiver.application.platform.readiness import build_readiness_snapshot

if TYPE_CHECKING:
    from aichiver.app import AppResources

router = APIRouter(prefix="/api/readiness", tags=["readiness"])


@router.get("")
def get_readiness(request: Request, db: Session = Depends(db_session)) -> dict[str, object]:
    return runtime_readiness_snapshot(app_resources(request), db)


def runtime_readiness_snapshot(resources: AppResources, db: Session) -> dict[str, object]:
    snapshot = build_readiness_snapshot(db, storage=resources.script_resources.storage)
    snapshot["runtime"] = resources.status_snapshot()
    snapshot["authoring_preflight"] = resources.authoring_preflight
    return snapshot
