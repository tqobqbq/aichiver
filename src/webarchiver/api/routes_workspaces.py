from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.service import ArchiveService

router = APIRouter(prefix="/api/workspaces", tags=["workspaces"])
service = ArchiveService()


@router.post("/bootstrap")
def bootstrap_workspace(db: Session = Depends(db_session)) -> dict[str, int]:
    return service.bootstrap(db)


@router.get("")
def list_workspaces() -> dict[str, list]:
    return {"items": []}
