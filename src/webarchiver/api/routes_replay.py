from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, PostCapture
from webarchiver.replay.rewriter import rewrite_replay_css, rewrite_replay_html
from webarchiver.storage.factory import build_artifact_storage

router = APIRouter(prefix="/api/replay", tags=["replay"])
service = archive_service


@router.get("/{capture_kind}/{capture_id}/render", response_class=HTMLResponse)
def render_replay_capture(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> str:
    capture = _capture_row(db, capture_kind=capture_kind, capture_id=capture_id)
    if capture is None:
        raise HTTPException(status_code=404, detail="capture not found")
    html = service.render_capture(db, capture_kind=capture_kind, capture_id=capture_id)
    return rewrite_replay_html(
        html,
        base_url=getattr(capture, "final_url", None),
        capture_kind=capture_kind,
        capture_id=capture_id,
    )


@router.get("/{capture_kind}/{capture_id}/resource")
def replay_resource(
    capture_kind: str,
    capture_id: int,
    url: str = Query(...),
    db: Session = Depends(db_session),
) -> Response:
    _ = capture_kind
    _ = capture_id
    capture = _response_capture_for_url(db, url)
    if capture is None:
        raise HTTPException(status_code=404, detail="replay resource not archived")
    artifact_id = _response_artifact_id(capture)
    artifact = _artifact_row(db, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="replay resource artifact missing")
    content = _read_artifact_bytes(artifact.storage_path)
    content_type = _resolve_content_type(db, capture=capture, artifact=artifact)
    if content_type and "css" in content_type:
        text = content.decode("utf-8", errors="ignore")
        rewritten = rewrite_replay_css(
            text,
            base_url=getattr(capture, "final_url", None) or url,
            capture_kind=str(getattr(capture, "kind", "get")),
            capture_id=int(getattr(capture, "id")),
        )
        return Response(content=rewritten, media_type=content_type)
    if content_type and "html" in content_type:
        text = content.decode("utf-8", errors="ignore")
        rewritten = rewrite_replay_html(
            text,
            base_url=getattr(capture, "final_url", None) or url,
            capture_kind=str(getattr(capture, "kind", "get")),
            capture_id=int(getattr(capture, "id")),
        )
        return HTMLResponse(content=rewritten)
    return Response(content=content, media_type=content_type or "application/octet-stream")


def _capture_row(db: Session, *, capture_kind: str, capture_id: int) -> object | None:
    if capture_kind == "get":
        return db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
    if capture_kind == "post":
        return db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
    return None


def _response_capture_for_url(db: Session, url: str) -> object | None:
    get_capture = (
        db.query(GetCapture)
        .filter(GetCapture.final_url == url, GetCapture.is_deleted.is_(False))
        .order_by(GetCapture.id.desc())
        .limit(1)
        .one_or_none()
    )
    if get_capture is not None:
        setattr(get_capture, "kind", "get")
        return get_capture
    post_capture = (
        db.query(PostCapture)
        .filter(PostCapture.final_url == url, PostCapture.is_deleted.is_(False))
        .order_by(PostCapture.id.desc())
        .limit(1)
        .one_or_none()
    )
    if post_capture is not None:
        setattr(post_capture, "kind", "post")
    return post_capture


def _response_artifact_id(capture: object) -> int | None:
    if getattr(capture, "kind", "get") == "post":
        value = getattr(capture, "response_artifact_id", None)
    else:
        value = getattr(capture, "artifact_id", None)
    return value if isinstance(value, int) else None


def _artifact_row(db: Session, artifact_id: int | None) -> GetArtifact | None:
    if artifact_id is None:
        return None
    return db.query(GetArtifact).filter(GetArtifact.id == artifact_id, GetArtifact.is_deleted.is_(False)).one_or_none()


def _read_artifact_bytes(storage_key: str) -> bytes:
    return build_artifact_storage().get_bytes(storage_key)


def _resolve_content_type(db: Session, *, capture: object, artifact: object) -> str | None:
    for code_id in (getattr(artifact, "content_type_code", None), getattr(capture, "content_type_code", None)):
        if code_id is None:
            continue
        row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
        if row is not None and getattr(row, "name", None):
            return str(row.name).split(";", 1)[0].strip().lower()
    headers = getattr(capture, "response_headers_json", None)
    if isinstance(headers, dict):
        for key, value in headers.items():
            if isinstance(key, str) and key.lower() == "content-type" and isinstance(value, str):
                return value.split(";", 1)[0].strip().lower()
    return None
