from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.application.artifact_storage.health import build_artifact_storage_health
from aichiver.application.platform.readiness import build_readiness_snapshot

router = APIRouter(prefix="/api/readiness", tags=["readiness"])


@router.get("")
def get_readiness(
    request: Request,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    snapshot = build_readiness_snapshot(db)
    runtime = request.app.state.runtime_manager
    slots = runtime.status_snapshot()
    snapshot["runtime_slots"] = slots
    snapshot["authoring_preflight"] = runtime.authoring_preflight_snapshot()
    return snapshot


@router.get("/storage")
def get_storage_health(
    prefix: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return build_artifact_storage_health(db, prefix=prefix)


@router.get("/site-ai-agent")
def get_site_ai_agent_preflight(request: Request) -> dict[str, object]:
    return request.app.state.runtime_manager.authoring_preflight_snapshot()
