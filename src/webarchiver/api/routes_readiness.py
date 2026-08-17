from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.application.artifact_storage_health import build_artifact_storage_health
from webarchiver.application.readiness import build_readiness_snapshot
from webarchiver.settings import get_settings
from webarchiver.site_ai.preflight import build_site_ai_agent_preflight

router = APIRouter(prefix="/api/readiness", tags=["readiness"])


@router.get("")
def get_readiness(
    request: Request,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    snapshot = build_readiness_snapshot(db)
    runtime = request.app.state.site_ai_runtime
    snapshot["site_ai_runtime"] = runtime.status_snapshot()
    return snapshot


@router.get("/storage")
def get_storage_health(prefix: str | None = None, db: Session = Depends(db_session)) -> dict[str, object]:
    return build_artifact_storage_health(db, prefix=prefix)


@router.get("/site-ai-agent")
def get_site_ai_agent_preflight() -> dict[str, object]:
    return build_site_ai_agent_preflight(
        get_settings().site_ai_data_database_url
    )
