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
from webarchiver.db.models import CrawlerScript, GetCapture, PostCapture, RequestBody
from webarchiver.request_replay import normalize_idempotency_key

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
    ]
    for item in post_items:
        request_identity = _post_request_identity(db, item.request_body_id)
        items.append(
            {
                "id": item.id,
                "kind": "post",
                "final_url": item.final_url,
                "http_status": item.http_status,
                "captured_at": item.finished_at.isoformat() if item.finished_at else None,
                "script_id": item.script_id,
                **request_identity,
                "response_artifact_id": item.response_artifact_id,
                "artifact_processor_script_id": getattr(item, "artifact_processor_script_id", 0),
                "content_type_code": item.content_type_code,
            }
        )
    return {"items": items}


@router.post("/execute")
def execute_capture(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    url = (payload.get("url") or "").strip()
    if not url:
        raise_http_failure(400, error_kind="validation_error", reason="url_required", next_action="fix_request")
    options: dict[str, object] = {"proxy_url": _optional_proxy_url(payload.get("proxy_url"))}
    request_method = _resolved_request_method(payload)
    if request_method is not None:
        options["request_method"] = request_method

    has_request_body = (
        "request_body" in payload and payload["request_body"] is not None
    )
    request_body = (
        _optional_request_body(payload["request_body"])
        if has_request_body
        else None
    )
    request_content_type = _optional_content_type(
        payload.get("request_content_type")
    )
    has_retry_safe = "retry_safe" in payload
    retry_safe = payload.get("retry_safe")
    if has_retry_safe and not isinstance(retry_safe, bool):
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="invalid_retry_safe",
            next_action="fix_request",
        )

    has_idempotency_key = "idempotency_key" in payload
    idempotency_key = (
        _optional_idempotency_key(payload.get("idempotency_key"))
        if has_idempotency_key
        else None
    )

    effective_method = request_method or ("post" if has_request_body else "get")
    if effective_method == "get" and (
        has_request_body
        or request_content_type is not None
        or has_retry_safe
        or has_idempotency_key
    ):
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="get_request_identity_conflict",
            next_action="fix_request",
        )
    if has_request_body:
        options["request_body"] = request_body
    if request_content_type is not None:
        options["request_content_type"] = request_content_type
    if has_retry_safe:
        options["retry_safe"] = retry_safe
    if has_idempotency_key:
        options["idempotency_key"] = idempotency_key
    return service.capture_url(db, url=url, **options)


def _resolved_request_method(payload: dict[str, object]) -> str | None:
    request_method = _optional_request_method(payload.get("request_method"))
    method_alias = _optional_request_method(payload.get("method"))
    if (
        request_method is not None
        and method_alias is not None
        and request_method != method_alias
    ):
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="conflicting_request_method",
            next_action="fix_request",
        )
    return request_method or method_alias


def _optional_request_body(value: object) -> str | bytes:
    if isinstance(value, (str, bytes)):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    raise_http_failure(400, error_kind="validation_error", reason="invalid_request_body", next_action="fix_request")


def _optional_request_method(value: object) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise_http_failure(400, error_kind="validation_error", reason="invalid_request_method", next_action="fix_request")
    method = value.strip().lower()
    if method not in {"get", "post"}:
        raise_http_failure(400, error_kind="validation_error", reason="unsupported_request_method", next_action="fix_request")
    return method


def _optional_content_type(value: object) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise_http_failure(400, error_kind="validation_error", reason="invalid_request_content_type", next_action="fix_request")
    return value.strip() or None


def _optional_idempotency_key(value: object) -> str:
    try:
        normalized = normalize_idempotency_key(value)
    except (TypeError, ValueError) as exc:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="invalid_idempotency_key",
            next_action="fix_request",
            exc=exc,
        )
    if normalized is None:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="invalid_idempotency_key",
            next_action="fix_request",
        )
    return normalized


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
    elif capture_kind == "post":
        capture = db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
    else:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="unsupported_capture_kind",
            next_action="fix_request",
        )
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
        payload.update(_post_request_identity(db, capture.request_body_id))
        payload["response_artifact_id"] = capture.response_artifact_id
    return payload


def _post_request_identity(db: Session, request_body_id: int) -> dict[str, int | None]:
    request_body = db.get(RequestBody, request_body_id)
    return {
        "request_body_id": request_body_id,
        "request_artifact_id": request_body.artifact_id if request_body is not None else None,
        "request_content_type_code": (
            request_body.request_content_type_code if request_body is not None else None
        ),
    }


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
