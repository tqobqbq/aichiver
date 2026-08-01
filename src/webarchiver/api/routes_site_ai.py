from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.failures import raise_http_failure
from webarchiver.api.keyset import CursorError, cursor_http_error, cursor_int, decode_cursor, encode_cursor
from webarchiver.api.runtime import archive_service, site_ai_review_service
from webarchiver.script_runtime.loader import ScriptNotFoundError
from webarchiver.site_ai.package_runtime import SitePackageRuntimeError

router = APIRouter(prefix="/api/site-ai", tags=["site-ai"])
service = archive_service
review_service = site_ai_review_service


@router.get("/packages")
def list_site_ai_packages(
    status: str | None = Query(default=None, max_length=32),
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    normalized_status = _optional_text(status)
    filters = {"status": normalized_status}
    try:
        key = decode_cursor(cursor, "site-ai-packages", filters=filters) if cursor else None
        before_id = cursor_int(key, "package_id", minimum=1) if key is not None else None
    except CursorError as exc:
        raise cursor_http_error(exc) from exc
    result = review_service.list_packages(db, status=normalized_status, before_id=before_id, limit=limit)
    next_id = result.get("next_cursor")
    return {
        **result,
        "next_cursor": (
            encode_cursor("site-ai-packages", {"package_id": next_id}, filters=filters)
            if isinstance(next_id, int)
            else None
        ),
    }


@router.post("/generate")
def request_site_ai_generation(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.request_generation(
            db,
            apex_domain_id=_optional_int(payload.get("apex_domain_id")) if isinstance(payload, dict) else None,
            apex_hostname=_optional_text(payload.get("apex_hostname")) if isinstance(payload, dict) else None,
        )
    except LookupError as exc:
        _raise_not_found("site_ai_package_not_found", exc)
    except ValueError as exc:
        _raise_validation("invalid_site_ai_generation_request", exc)


@router.get("/packages/{package_id}")
def site_ai_package_review(
    package_id: int,
    url: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.package_review(db, package_id=package_id, url=_optional_text(url))
    except LookupError as exc:
        _raise_not_found("site_ai_package_not_found", exc)


@router.get("/packages/{package_id}/files")
def list_site_ai_package_files(package_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return review_service.list_package_files(db, package_id=package_id)
    except LookupError as exc:
        _raise_not_found("site_ai_package_not_found", exc)


@router.get("/packages/{package_id}/files/{relative_path:path}")
def read_site_ai_package_file(
    package_id: int,
    relative_path: str,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.read_package_file(db, package_id=package_id, relative_path=relative_path)
    except LookupError as exc:
        _raise_not_found("site_ai_package_file_not_found", exc)


@router.post("/packages/{package_id}/approve")
def approve_site_ai_package(
    package_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.approve_package(db, package_id=package_id, review_note=_review_note(payload))
    except LookupError as exc:
        _raise_not_found("site_ai_package_not_found", exc)
    except ValueError as exc:
        _raise_conflict("site_ai_package_not_approvable", exc)


@router.post("/packages/{package_id}/reject")
def reject_site_ai_package(
    package_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.reject_package(db, package_id=package_id, review_note=_review_note(payload))
    except LookupError as exc:
        _raise_not_found("site_ai_package_not_found", exc)
    except ValueError as exc:
        _raise_conflict("site_ai_package_not_rejectable", exc)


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
        _raise_not_found("site_ai_package_not_found", exc)
    except ValueError as exc:
        _raise_validation("invalid_site_ai_instruction", exc)


@router.post("/packages/{package_id}/rewrite")
def rewrite_site_ai_package(
    package_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.rewrite_package(
            db,
            package_id=package_id,
            instruction=_optional_text(payload.get("instruction")) if isinstance(payload, dict) else None,
        )
    except LookupError as exc:
        _raise_not_found("site_ai_package_not_found", exc)
    except ValueError as exc:
        _raise_conflict("site_ai_package_not_rewritable", exc)


@router.post("/packages/{package_id}/production-review")
def record_site_ai_production_review(
    package_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.record_production_review(
            db,
            package_id=package_id,
            decision=_required_decision(payload),
            reviewer=_optional_text(payload.get("reviewer")),
            note=_optional_text(payload.get("note")),
        )
    except LookupError as exc:
        _raise_not_found("site_ai_package_not_found", exc)
    except ValueError as exc:
        _raise_validation("invalid_site_ai_production_review", exc)


@router.get("/render")
def render_site_ai_url(url: str, db: Session = Depends(db_session)) -> dict[str, object]:
    normalized_url = _required_url(url)
    try:
        return service.render_site_ai_url(db, url=normalized_url)
    except ScriptNotFoundError as exc:
        _raise_not_found("site_ai_route_not_found", exc)
    except SitePackageRuntimeError as exc:
        _raise_conflict("site_ai_render_failed", exc, next_action="review_package")


@router.get("/render/html", response_class=HTMLResponse)
def render_site_ai_url_html(url: str, db: Session = Depends(db_session)) -> str:
    return str(render_site_ai_url(url, db=db)["html"])


@router.get("/render/resource")
def render_routed_resource(url: str, db: Session = Depends(db_session)) -> Response:
    normalized_url = _required_url(url)
    try:
        result = service.render_routed_resource(db, url=normalized_url)
    except ScriptNotFoundError as exc:
        _raise_not_found("site_ai_route_not_found", exc)
    return Response(
        content=result.body,
        status_code=result.status_code,
        media_type=result.content_type,
        headers=dict(result.headers),
    )


def _required_url(value: object) -> str:
    if not isinstance(value, str):
        _raise_validation("url_required")
    text = value.strip()
    if not text:
        _raise_validation("url_required")
    return text


def _optional_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None


def _review_note(payload: dict[str, object] | None) -> str | None:
    if not isinstance(payload, dict):
        return None
    return _optional_text(payload.get("review_note"))


def _required_instruction(payload: dict[str, object]) -> str:
    text = _optional_text(payload.get("instruction")) if isinstance(payload, dict) else None
    if text is None:
        raise ValueError("instruction is required")
    return text


def _required_decision(payload: dict[str, object]) -> str:
    text = _optional_text(payload.get("decision")) if isinstance(payload, dict) else None
    if text is None:
        raise ValueError("decision is required")
    return text


def _raise_not_found(reason: str, exc: Exception | None = None) -> None:
    raise_http_failure(404, error_kind="not_found", reason=reason, next_action="fix_request", exc=exc)


def _raise_validation(reason: str, exc: Exception | None = None) -> None:
    raise_http_failure(400, error_kind="validation_error", reason=reason, next_action="fix_request", exc=exc)


def _raise_conflict(reason: str, exc: Exception | None = None, *, next_action: str = "review_package") -> None:
    raise_http_failure(409, error_kind="conflict", reason=reason, next_action=next_action, exc=exc)
