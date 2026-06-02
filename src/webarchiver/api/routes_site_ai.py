from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service, site_ai_review_service
from webarchiver.script_runtime.loader import ScriptNotFoundError
from webarchiver.site_ai.package_runtime import SitePackageRuntimeError

router = APIRouter(prefix="/api/site-ai", tags=["site-ai"])
service = archive_service
review_service = site_ai_review_service


@router.get("/packages")
def list_site_ai_packages(
    status: str | None = None,
    limit: int = 50,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return review_service.list_packages(db, status=_optional_text(status), limit=limit)


@router.get("/packages/{package_id}")
def site_ai_package_review(
    package_id: int,
    url: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.package_review(db, package_id=package_id, url=_optional_text(url))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/packages/{package_id}/approve")
def approve_site_ai_package(
    package_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.approve_package(db, package_id=package_id, review_note=_review_note(payload))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/packages/{package_id}/reject")
def reject_site_ai_package(
    package_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.reject_package(db, package_id=package_id, review_note=_review_note(payload))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/packages/{package_id}/instructions")
def record_site_ai_instruction(
    package_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.record_instruction(
            db,
            package_id=package_id,
            instruction=_required_instruction(payload),
            reviewer=_optional_text(payload.get("reviewer")),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/render")
def render_site_ai_url(url: str, db: Session = Depends(db_session)) -> dict[str, object]:
    normalized_url = _required_url(url)
    try:
        return service.render_site_ai_url(db, url=normalized_url)
    except ScriptNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SitePackageRuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/render/html", response_class=HTMLResponse)
def render_site_ai_url_html(url: str, db: Session = Depends(db_session)) -> str:
    return str(render_site_ai_url(url, db=db)["html"])


def _required_url(value: object) -> str:
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="url is required")
    text = value.strip()
    if not text:
        raise HTTPException(status_code=400, detail="url is required")
    return text


def _optional_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _review_note(payload: dict[str, object] | None) -> str | None:
    if not isinstance(payload, dict):
        return None
    return _optional_text(payload.get("review_note"))


def _required_instruction(payload: dict[str, object]) -> str:
    text = _optional_text(payload.get("instruction")) if isinstance(payload, dict) else None
    if text is None:
        raise ValueError("instruction is required")
    return text
