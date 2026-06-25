from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.application.capture_manifest import build_capture_debug_package
from webarchiver.replay import capture_lookup
from webarchiver.replay.dependency_index import decide_replay_rewrite
from webarchiver.replay import memento_http
from webarchiver.replay import memento_service
from webarchiver.replay import readiness_profiles
from webarchiver.replay.memento import cdxj_lookup_key_evidence, memento_headers_for_capture
from webarchiver.replay.urlkey_index import replay_urlkey_index_coverage_profile
from webarchiver.replay.rewriter import rewrite_replay_css, rewrite_replay_html

router = APIRouter(prefix="/api/replay", tags=["replay"])
service = archive_service


@router.get("/cdxj-lookup-key")
def replay_cdxj_lookup_key(
    url: str = Query(...),
    datetime_value: str = Query(..., alias="datetime"),
) -> dict[str, object]:
    try:
        parsed_datetime = datetime.fromisoformat(datetime_value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid cdxj lookup datetime") from exc
    return cdxj_lookup_key_evidence(url, capture_datetime=parsed_datetime)


@router.get("/urlkey-index-coverage-profile")
def replay_urlkey_index_coverage(limit: int = 100, db: Session = Depends(db_session)) -> dict[str, object]:
    return replay_urlkey_index_coverage_profile(db, limit=limit)


@router.get("/lookup-profile")
def replay_lookup_profile(
    url: str = Query(...),
    datetime_value: str | None = Query(default=None, alias="datetime"),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    requested_datetime = _parse_memento_datetime(datetime_value)
    return memento_service.lookup_profile(db, url, requested_datetime=requested_datetime)


@router.get("/temporal-coverage-profile")
def replay_temporal_coverage_profile(
    url: str = Query(...),
    stale_gap_days: int = 30,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    if stale_gap_days < 1 or stale_gap_days > 3650:
        raise HTTPException(status_code=400, detail="stale_gap_days must be between 1 and 3650")
    return memento_service.temporal_coverage_profile(db, url, stale_gap_days=stale_gap_days)


@router.get("/timegate-preview")
def replay_timegate_preview(
    url: str = Query(...),
    datetime_value: str | None = Query(default=None, alias="datetime"),
    accept_datetime: str | None = Header(default=None, alias="Accept-Datetime"),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    requested_datetime = _parse_memento_datetime(datetime_value or accept_datetime)
    profile = memento_service.timegate_preview(db, url, requested_datetime=requested_datetime)
    if profile is None:
        raise HTTPException(status_code=404, detail="memento not found")
    return profile


@router.get("/{capture_kind}/{capture_id}/readiness-profile")
def replay_readiness_profile(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    package = build_capture_debug_package(db, capture_kind=capture_kind, capture_id=capture_id)
    capture = capture_lookup.capture_row(db, capture_kind=capture_kind, capture_id=capture_id)
    if package is None or capture is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return readiness_profiles.replay_readiness_profile(package, capture, capture_kind=capture_kind, capture_id=capture_id)


@router.get("/timemap", response_model=None)
def replay_timemap(
    url: str = Query(...),
    timemap_format: str | None = Query(default=None, alias="format"),
    limit: int = 1000,
    cursor: str | None = None,
    accept: str | None = Header(default=None, alias="Accept"),
    db: Session = Depends(db_session),
) -> object:
    result = _timemap_http_result(
        db,
        url=url,
        timemap_format=timemap_format,
        limit=limit,
        cursor=cursor,
        accept=accept,
    )
    if result.is_payload:
        return result.payload
    return Response(content=result.content or "", media_type=result.media_type)


@router.get("/timegate")
def replay_timegate(
    url: str = Query(...),
    datetime_value: str | None = Query(default=None, alias="datetime"),
    accept_datetime: str | None = Header(default=None, alias="Accept-Datetime"),
    db: Session = Depends(db_session),
) -> RedirectResponse:
    redirect = _timegate_redirect(db, url=url, datetime_value=datetime_value, accept_datetime=accept_datetime)
    if redirect is None:
        raise HTTPException(status_code=404, detail="memento not found")
    response = RedirectResponse(url=redirect.memento_url, status_code=302)
    response.headers["Vary"] = "accept-datetime"
    response.headers["Link"] = redirect.link_header
    return response


def _parse_memento_datetime(value: str | None) -> datetime | None:
    try:
        return memento_http.parse_timegate_datetime(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _timemap_http_result(db: Session, **kwargs) -> memento_http.TimemapHttpResult:
    try:
        return memento_http.timemap_http_result(db, **kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _timegate_redirect(db: Session, **kwargs) -> memento_http.TimegateRedirect | None:
    try:
        return memento_http.timegate_redirect(db, **kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{capture_kind}/{capture_id}/render", response_class=HTMLResponse)
def render_replay_capture(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> HTMLResponse:
    capture = capture_lookup.capture_row(db, capture_kind=capture_kind, capture_id=capture_id)
    if capture is None:
        raise HTTPException(status_code=404, detail="capture not found")
    html = service.render_capture(db, capture_kind=capture_kind, capture_id=capture_id)
    rewritten = rewrite_replay_html(
        html,
        base_url=getattr(capture, "final_url", None),
        capture_kind=capture_kind,
        capture_id=capture_id,
    )
    return HTMLResponse(content=rewritten, headers=memento_headers_for_capture(capture))


@router.get("/{capture_kind}/{capture_id}/resource")
def replay_resource(
    capture_kind: str,
    capture_id: int,
    url: str = Query(...),
    db: Session = Depends(db_session),
) -> Response:
    parent_capture = capture_lookup.capture_row(db, capture_kind=capture_kind, capture_id=capture_id)
    if parent_capture is None:
        raise HTTPException(status_code=404, detail="capture not found")
    capture = capture_lookup.response_capture_for_url(db, url, not_after=getattr(parent_capture, "finished_at", None))
    if capture is None:
        raise HTTPException(status_code=404, detail="replay resource not archived")
    artifact_id = capture_lookup.response_artifact_id(capture)
    artifact = capture_lookup.artifact_row(db, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="replay resource artifact missing")
    content = capture_lookup.read_artifact_bytes(artifact.storage_path)
    content_type = capture_lookup.resolve_content_type(db, capture=capture, artifact=artifact)
    decoded_text = content.decode("utf-8", errors="ignore")
    rewrite_decision = decide_replay_rewrite(content_type, decoded_text=decoded_text)
    if rewrite_decision.mode == "css":
        rewritten = rewrite_replay_css(
            decoded_text,
            base_url=getattr(capture, "final_url", None) or url,
            capture_kind=str(getattr(capture, "kind", "get")),
            capture_id=int(getattr(capture, "id")),
        )
        return Response(content=rewritten, media_type=content_type)
    if rewrite_decision.mode == "html":
        rewritten = rewrite_replay_html(
            decoded_text,
            base_url=getattr(capture, "final_url", None) or url,
            capture_kind=str(getattr(capture, "kind", "get")),
            capture_id=int(getattr(capture, "id")),
        )
        return HTMLResponse(content=rewritten)
    return Response(content=content, media_type=content_type or "application/octet-stream")
