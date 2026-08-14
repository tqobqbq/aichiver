"""Read-only views over explicitly archived captures."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.failures import raise_http_failure
from webarchiver.db.models import GetCapture, GetUrl, PostCapture, PostUrl
from webarchiver.time import unix_seconds


router = APIRouter(prefix="/api/captures", tags=["captures"])


@router.get("")
def list_captures(db: Session = Depends(db_session)) -> dict[str, list[dict[str, object]]]:
    get_rows = (
        db.query(GetCapture, GetUrl)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .filter(GetCapture.is_deleted.is_(False))
        .filter(GetUrl.is_deleted.is_(False))
        .order_by(GetCapture.finished_at.desc(), GetCapture.id.desc())
        .limit(100)
        .all()
    )
    post_rows = (
        db.query(PostCapture, PostUrl)
        .join(PostUrl, PostUrl.id == PostCapture.url_id)
        .filter(PostCapture.is_deleted.is_(False))
        .filter(PostUrl.is_deleted.is_(False))
        .order_by(PostCapture.finished_at.desc(), PostCapture.id.desc())
        .limit(100)
        .all()
    )
    items = [_capture_payload(capture, "get", url) for capture, url in get_rows]
    items.extend(_capture_payload(capture, "post", url) for capture, url in post_rows)
    items.sort(
        key=lambda item: (int(item.get("captured_at") or 0), int(item["id"])),
        reverse=True,
    )
    return {"items": items[:100]}


@router.get("/{capture_kind}/{capture_id}")
def get_capture(
    capture_kind: str,
    capture_id: int,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    model = GetCapture if capture_kind == "get" else PostCapture if capture_kind == "post" else None
    if model is None:
        raise_http_failure(400, error_kind="validation_error", reason="unsupported_capture_kind", next_action="fix_request")
    row = (
        db.query(model)
        .filter(model.id == capture_id, model.is_deleted.is_(False))
        .one_or_none()
    )
    if row is None:
        raise_http_failure(404, error_kind="not_found", reason="capture_not_found", next_action="fix_request")
    url_model = GetUrl if capture_kind == "get" else PostUrl
    url = db.get(url_model, row.url_id)
    if url is None or url.is_deleted:
        raise_http_failure(404, error_kind="not_found", reason="capture_url_not_found", next_action="fix_request")
    return _capture_payload(row, capture_kind, url)


def _capture_payload(
    capture: GetCapture | PostCapture,
    kind: str,
    url: GetUrl | PostUrl,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": int(capture.id),
        "kind": kind,
        "url_id": int(capture.url_id),
        "final_url": capture.final_url_override or url.original_url,
        "http_status": capture.http_status,
        "captured_at": unix_seconds(capture.finished_at),
        "content_type_code": capture.content_type_code,
    }
    if kind == "get":
        payload["artifact_id"] = capture.artifact_id
        return payload
    post = capture
    payload["response_artifact_id"] = post.response_artifact_id
    payload["request_artifact_id"] = post.request_artifact_id
    payload["request_content_type_code"] = url.request_content_type_code
    return payload


__all__ = ["router"]
