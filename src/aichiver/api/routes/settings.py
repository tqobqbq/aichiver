from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.application.platform import runtime_settings

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("")
def list_runtime_settings(db: Session = Depends(db_session)) -> dict[str, object]:
    return runtime_settings.list_settings(db)


@router.put("/{key}")
def set_runtime_setting(key: str, payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    if "value" not in payload:
        raise HTTPException(status_code=400, detail="payload must include 'value'")
    updated_by = payload.get("updated_by")
    if updated_by is not None and not isinstance(updated_by, str):
        raise HTTPException(status_code=400, detail="updated_by must be a string")
    try:
        return runtime_settings.set_setting(db, key=key, value=payload["value"], updated_by=updated_by)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown or non-editable setting: {key}") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{key}")
def delete_runtime_setting(key: str, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        removed = runtime_settings.delete_setting(db, key=key)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown or non-editable setting: {key}") from None
    return {"key": key, "removed": removed}
