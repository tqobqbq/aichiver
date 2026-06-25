from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.application.readiness import build_readiness_snapshot
from webarchiver.application.storage_lifecycle import build_artifact_storage_health
from webarchiver.application.worker_preflight import build_worker_preflight
from webarchiver.site_ai.preflight import build_site_ai_agent_preflight

router = APIRouter(prefix="/api/readiness", tags=["readiness"])


@router.get("")
def get_readiness(db: Session = Depends(db_session)) -> dict[str, object]:
    return build_readiness_snapshot(db)


@router.get("/storage")
def get_storage_health(prefix: str | None = None, db: Session = Depends(db_session)) -> dict[str, object]:
    return build_artifact_storage_health(db, prefix=prefix)


@router.get("/worker")
def get_worker_preflight(check_db: bool = False) -> dict[str, object]:
    return build_worker_preflight(check_db=check_db)


@router.get("/site-ai-agent")
def get_site_ai_agent_preflight() -> dict[str, object]:
    return build_site_ai_agent_preflight()
