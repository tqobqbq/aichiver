from __future__ import annotations

from fastapi import APIRouter, HTTPException

from webarchiver.application.console_files import (
    FileConflictError,
    FileTargetError,
    console_file_service,
)


router = APIRouter(prefix="/api/files", tags=["files"])


@router.get("")
def list_files() -> dict[str, object]:
    return console_file_service.list_files()


@router.get("/content")
def read_file(target: str) -> dict[str, object]:
    try:
        return console_file_service.read(target)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="file target not found") from exc
    except FileTargetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/content")
def save_file(payload: dict[str, object]) -> dict[str, object]:
    try:
        return console_file_service.save(
            str(payload.get("target") or ""),
            content=payload.get("content") if isinstance(payload.get("content"), str) else _missing("content"),
            base_digest=str(payload.get("base_digest") or ""),
        )
    except FileConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except FileTargetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/diff")
def preview_diff(payload: dict[str, object]) -> dict[str, object]:
    try:
        candidate = payload.get("candidate")
        if not isinstance(candidate, str):
            _missing("candidate")
        return console_file_service.diff(str(payload.get("target") or ""), candidate=candidate)
    except FileTargetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _missing(field: str):
    raise FileTargetError(f"{field} is required")
