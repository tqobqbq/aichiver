from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.script_runtime.loader import ScriptNotFoundError
from webarchiver.site_ai.package_runtime import SitePackageRuntimeError

router = APIRouter(prefix="/api/site-ai", tags=["site-ai"])
service = archive_service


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
