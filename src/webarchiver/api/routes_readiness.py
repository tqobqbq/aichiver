from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.readiness import build_readiness_snapshot

readiness_router = APIRouter(prefix="/api/readiness", tags=["readiness"])


@readiness_router.get("")
def get_readiness(db: Session = Depends(db_session)) -> dict[str, object]:
    return build_readiness_snapshot(db)
