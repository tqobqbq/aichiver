from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.failures import raise_http_failure
from webarchiver.api.runtime import archive_service
from webarchiver.application.capture_manifest import (
    build_capture_debug_package,
    build_capture_dependency_index,
    build_capture_manifest,
)
from webarchiver.application.capture_revisit_profile import capture_revisit_candidate_profile
from webarchiver.db.models import CrawlerScript, GetCapture, PostCapture

router = APIRouter(prefix="/api/captures", tags=["captures"])
service = archive_service


@router.get("")
def list_captures(db: Session = Depends(db_session)) -> dict[str, list]:
    get_items = (
        db.query(GetCapture)
        .filter(GetCapture.is_deleted.is_(False))
        .order_by(GetCapture.finished_at.desc().nullslast())
        .limit(100)
        .all()
    )
    post_items = (
        db.query(PostCapture)
        .filter(PostCapture.is_deleted.is_(False))
        .order_by(PostCapture.finished_at.desc().nullslast())
        .limit(100)
        .all()
    )
    items = [
        {
            "id": item.id,
            "kind": "get",
            "final_url": item.final_url,
            "http_status": item.http_status,
            "captured_at": item.finished_at.isoformat() if item.finished_at else None,
            "script_id": item.script_id,
            "artifact_id": item.artifact_id,
            "artifact_processor_script_id": getattr(item, "artifact_processor_script_id", 0),
            "content_type_code": item.content_type_code,
        }
        for item in get_items
    ] + [
        {
            "id": item.id,
            "kind": "post",
            "final_url": item.final_url,
            "http_status": item.http_status,
            "captured_at": item.finished_at.isoformat() if item.finished_at else None,
            "script_id": item.script_id,
            "request_artifact_id": item.request_artifact_id,
            "response_artifact_id": item.response_artifact_id,
            "artifact_processor_script_id": getattr(item, "artifact_processor_script_id", 0),
            "content_type_code": item.content_type_code,
        }
        for item in post_items
    ]
    return {"items": items}


@router.post("/execute")
def execute_capture(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    url = (payload.get("url") or "").strip()
    if not url:
        raise_http_failure(400, error_kind="validation_error", reason="url_required", next_action="fix_request")
    proxy_url = _optional_proxy_url(payload.get("proxy_url"))
    return service.capture_url(db, url=url, proxy_url=proxy_url)


def _optional_proxy_url(value: object) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise_http_failure(400, error_kind="validation_error", reason="invalid_proxy_url", next_action="fix_request")
    text = value.strip()
    if not text:
        return None
    return text


@router.get("/{capture_kind}/{capture_id}")
def get_capture(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    if capture_kind == "get":
        capture = db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
    else:
        capture = db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
    if capture is None:
        raise_http_failure(404, error_kind="not_found", reason="capture_not_found", next_action="fix_request")
    script = db.query(CrawlerScript).filter(CrawlerScript.id == capture.script_id).one_or_none()
    payload = {
        "id": capture.id,
        "kind": capture_kind,
        "final_url": capture.final_url,
        "http_status": capture.http_status,
        "captured_at": capture.finished_at.isoformat() if capture.finished_at else None,
        "script_id": capture.script_id,
        "script_path": script.script_path if script else None,
        "artifact_processor_script_id": getattr(capture, "artifact_processor_script_id", 0),
        "used_session_reuse": False,
        "content_type_code": capture.content_type_code,
    }
    if capture_kind == "get":
        payload["artifact_id"] = capture.artifact_id
    else:
        payload["request_artifact_id"] = capture.request_artifact_id
        payload["response_artifact_id"] = capture.response_artifact_id
    return payload


@router.get("/{capture_kind}/{capture_id}/manifest")
def capture_manifest(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    manifest = build_capture_manifest(db, capture_kind=capture_kind, capture_id=capture_id)
    if manifest is None:
        raise_http_failure(404, error_kind="not_found", reason="capture_not_found", next_action="fix_request")
    return manifest


@router.get("/{capture_kind}/{capture_id}/dependency-index")
def capture_dependency_index(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    dependency_index = build_capture_dependency_index(db, capture_kind=capture_kind, capture_id=capture_id)
    if dependency_index is None:
        raise_http_failure(404, error_kind="not_found", reason="capture_not_found", next_action="fix_request")
    return dependency_index


@router.get("/{capture_kind}/{capture_id}/debug-package")
def capture_debug_package(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    package = build_capture_debug_package(db, capture_kind=capture_kind, capture_id=capture_id)
    if package is None:
        raise_http_failure(404, error_kind="not_found", reason="capture_not_found", next_action="fix_request")
    return package


@router.get("/{capture_kind}/{capture_id}/revisit-candidate-profile")
def capture_revisit_candidate_profile_route(
    capture_kind: str,
    capture_id: int,
    limit: int = 5,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        profile = capture_revisit_candidate_profile(db, capture_kind=capture_kind, capture_id=capture_id, limit=limit)
    except ValueError as exc:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="invalid_revisit_profile_request",
            next_action="fix_request",
            exc=exc,
        )
    if profile is None:
        raise_http_failure(404, error_kind="not_found", reason="capture_not_found", next_action="fix_request")
    return profile


@router.get("/{capture_kind}/{capture_id}/render", response_class=HTMLResponse)
def render_capture(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> str:
    return service.render_capture(db, capture_kind=capture_kind, capture_id=capture_id)
