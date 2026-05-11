from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import script_template_service

router = APIRouter(prefix="/api/script-templates", tags=["script-templates"])
service = script_template_service


@router.post("")
def create_script_template(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    name = str(payload.get("name") or "").strip()
    module_capture_transport = str(payload.get("module_capture_transport") or "").strip()
    script_tables = payload.get("script_tables") or []
    if not name or not module_capture_transport:
        raise HTTPException(status_code=400, detail="name and module_capture_transport are required")
    if not isinstance(script_tables, list):
        raise HTTPException(status_code=400, detail="script_tables must be a list")
    return service.create_script_template(
        db,
        name=name,
        module_capture_transport=module_capture_transport,
        script_tables=[str(item) for item in script_tables] if script_tables else None,
    )
