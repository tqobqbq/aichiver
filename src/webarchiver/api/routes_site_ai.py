from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.failures import raise_http_failure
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


@router.post("/packages/{package_id}/assets/{key}")
def update_site_ai_package_asset(
    package_id: int,
    key: str,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.update_asset(
            db,
            package_id=package_id,
            key=key,
            content=_required_content(payload),
            scope="package",
        )
    except LookupError as exc:
        _raise_not_found("site_ai_package_not_found", exc)
    except ValueError as exc:
        _raise_validation("invalid_site_ai_asset", exc)


@router.post("/assets/{key}")
def update_site_ai_global_asset(
    key: str,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.update_asset(
            db,
            package_id=None,
            key=key,
            content=_required_content(payload),
            scope="global",
        )
    except ValueError as exc:
        _raise_validation("invalid_site_ai_asset", exc)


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


@router.post("/packages/{package_id}/autonomy/approve")
def approve_site_ai_autonomy(
    package_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.approve_autonomy(db, package_id=package_id, review_note=_review_note(payload))
    except LookupError as exc:
        _raise_not_found("site_ai_package_not_found", exc)
    except ValueError as exc:
        _raise_conflict("site_ai_autonomy_not_approvable", exc)


@router.post("/packages/{package_id}/autonomy/check-storage")
def check_site_ai_autonomy_storage(
    package_id: int,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.check_autonomy_storage(db, package_id=package_id)
    except LookupError as exc:
        _raise_not_found("site_ai_package_not_found", exc)


@router.post("/packages/{package_id}/autonomy/run-once")
def run_site_ai_autonomy_once(
    package_id: int,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return review_service.run_autonomy_once(db, package_id=package_id)
    except LookupError as exc:
        _raise_not_found("site_ai_package_not_found", exc)
    except ValueError as exc:
        _raise_validation("invalid_site_ai_autonomy_run", exc)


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


def _required_content(payload: dict[str, object]) -> str:
    if not isinstance(payload, dict) or not isinstance(payload.get("content"), str):
        raise ValueError("content is required")
    return str(payload["content"])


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
