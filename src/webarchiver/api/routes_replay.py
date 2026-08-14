from __future__ import annotations

import html
from time import perf_counter
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.application.capture_manifest import build_capture_debug_package
from webarchiver.db.models import GetCapture, PostCapture
from webarchiver.replay import capture_lookup, memento_http, memento_service, readiness_profiles
from webarchiver.replay.dependency_index import decide_replay_rewrite
from webarchiver.replay.memento import cdxj_lookup_key_evidence, memento_headers_for_capture
from webarchiver.replay.rewriter import (
    replay_worker_runtime_script,
    rewrite_replay_css,
    rewrite_replay_html,
    rewrite_replay_javascript,
)
from webarchiver.url_identity import (
    canonical_wire_url,
    embedded_original_url,
    parse_unix_second,
    replay_url,
)
from webarchiver.request_identity import (
    normalize_http_body_identity,
    render_http_content_type,
)
from webarchiver.settings import get_settings


router = APIRouter(prefix="/api/replay", tags=["replay"])
render_router = APIRouter(tags=["replay"])

@router.get("/cdxj-lookup-key")
def replay_cdxj_lookup_key(url: str = Query(...), timestamp: int = Query(..., ge=0)) -> dict[str, object]:
    try:
        return cdxj_lookup_key_evidence(canonical_wire_url(url), capture_second=timestamp)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/lookup-profile")
def replay_lookup_profile(
    url: str = Query(...),
    timestamp: int | None = Query(default=None, ge=0),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return _url_lookup(lambda: memento_service.lookup_profile(db, url, target_second=timestamp))


@router.get("/temporal-coverage-profile")
def replay_temporal_coverage_profile(
    url: str = Query(...),
    stale_gap_days: int = Query(default=30, ge=1, le=3650),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return _url_lookup(lambda: memento_service.temporal_coverage_profile(db, url, stale_gap_days=stale_gap_days))


@router.get("/timegate-preview")
def replay_timegate_preview(
    url: str = Query(...),
    timestamp: int | None = Query(default=None, ge=0),
    accept_datetime: str | None = Header(default=None, alias="Accept-Datetime"),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        target = timestamp if timestamp is not None else memento_http.parse_accept_datetime(accept_datetime)
        profile = memento_service.timegate_preview(db, url, target_second=target)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if profile is None:
        raise HTTPException(status_code=404, detail="memento not found")
    return profile


@router.get("/{capture_kind}/{capture_id}/readiness-profile")
def replay_readiness_profile(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    package = build_capture_debug_package(db, capture_kind=capture_kind, capture_id=capture_id)
    model = GetCapture if capture_kind == "get" else PostCapture if capture_kind == "post" else None
    capture = (
        db.query(model).filter(model.id == capture_id, model.is_deleted.is_(False)).one_or_none()
        if model is not None
        else None
    )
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
    try:
        result = memento_http.timemap_http_result(
            db,
            url=url,
            timemap_format=timemap_format,
            limit=limit,
            cursor=cursor,
            accept=accept,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result.is_payload:
        return result.payload
    return Response(content=result.content or "", media_type=result.media_type)


@router.get("/timegate")
def replay_timegate(
    url: str = Query(...),
    timestamp: int | None = Query(default=None, ge=0),
    accept_datetime: str | None = Header(default=None, alias="Accept-Datetime"),
    db: Session = Depends(db_session),
) -> RedirectResponse:
    try:
        redirect = memento_http.timegate_redirect(
            db,
            url=url,
            timestamp=timestamp,
            accept_datetime=accept_datetime,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if redirect is None:
        raise HTTPException(status_code=404, detail="memento not found")
    response = RedirectResponse(url=redirect.memento_url, status_code=302)
    response.headers["Vary"] = "accept-datetime"
    response.headers["Link"] = redirect.link_header
    return response


@render_router.api_route("/render/{timestamp_text}/{original_url:path}", methods=["GET", "POST"])
async def render_archive(
    timestamp_text: str,
    original_url: str,
    request: Request,
    db: Session = Depends(db_session),
) -> Response:
    _ = original_url
    try:
        timestamp = parse_unix_second(timestamp_text)
        archived_url = embedded_original_url(
            request.scope.get("raw_path", b""),
            request.scope.get("query_string", b""),
            timestamp_text=timestamp_text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    settings = get_settings()
    if not _is_replay_origin(request, settings.replay_origin):
        if request.method != "GET":
            raise HTTPException(status_code=405, detail="the replay wrapper only accepts GET")
        return _wrapper_response(
            timestamp=timestamp,
            original_url=archived_url,
            app_origin=settings.app_origin,
            replay_origin=settings.replay_origin,
        )

    if _is_direct_document_navigation(request):
        if request.method == "GET":
            return RedirectResponse(replay_url(settings.app_origin, timestamp, archived_url), status_code=307)
        raise HTTPException(status_code=403, detail="replay payload documents must be loaded by the archive wrapper")

    lookup_started = perf_counter()
    if request.method == "GET":
        selection = capture_lookup.nearest_get_capture(db, archived_url, timestamp)
    else:
        content_type = request.headers.get("content-type")
        if not content_type:
            raise HTTPException(status_code=415, detail="archived POST replay requires Content-Type")
        try:
            identity = normalize_http_body_identity(
                content_type,
                await request.body(),
                fixed_boundary=settings.multipart_boundary,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        selection = capture_lookup.nearest_post_capture(db, archived_url, identity, timestamp)
    lookup_ms = (perf_counter() - lookup_started) * 1000
    if selection is None:
        raise HTTPException(status_code=404, detail="no archived capture matches this request")
    try:
        payload = capture_lookup.read_selection_bytes(selection)
    except capture_lookup.ReplayStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    content_type = capture_lookup.response_content_type(db, selection)
    return _payload_response(
        db,
        selection=selection,
        payload=payload,
        content_type=content_type,
        app_origin=settings.app_origin,
        replay_origin=settings.replay_origin,
        original_url=archived_url,
        multipart_boundary=settings.multipart_boundary,
        fetch_destination=request.headers.get("sec-fetch-dest", ""),
        lookup_ms=lookup_ms,
    )


def _payload_response(
    db: Session,
    *,
    selection: capture_lookup.ReplaySelection,
    payload: bytes,
    content_type: str | None,
    app_origin: str,
    replay_origin: str,
    original_url: str,
    multipart_boundary: str,
    fetch_destination: str,
    lookup_ms: float,
) -> Response:
    _ = db
    base_url = selection.capture.final_url_override or selection.original_url or original_url
    decision = decide_replay_rewrite(content_type, decoded_text=payload[:4096].decode("utf-8", errors="ignore"))
    if decision.mode == "html":
        payload = rewrite_replay_html(
            _decode_text(payload, content_type),
            base_url=base_url,
            parent_timestamp=selection.capture_second,
            replay_origin=replay_origin,
        ).encode("utf-8")
        content_type = "text/html; charset=utf-8"
    elif decision.mode == "css":
        payload = rewrite_replay_css(
            _decode_text(payload, content_type),
            base_url=base_url,
            parent_timestamp=selection.capture_second,
            replay_origin=replay_origin,
        ).encode("utf-8")
        content_type = "text/css; charset=utf-8"
    elif not decision.boundary_framed and _is_javascript(content_type):
        source = _decode_text(payload, content_type)
        rewritten = rewrite_replay_javascript(
            source,
            base_url=base_url,
            parent_timestamp=selection.capture_second,
            replay_origin=replay_origin,
        )
        if fetch_destination.casefold() in {"worker", "sharedworker"}:
            rewritten = replay_worker_runtime_script(
                base_url=base_url,
                parent_timestamp=selection.capture_second,
                replay_origin=replay_origin,
            ) + rewritten
        if rewritten != source:
            payload = rewritten.encode("utf-8")
            content_type = "text/javascript; charset=utf-8"
    if content_type is not None:
        content_type = render_http_content_type(
            content_type,
            fixed_boundary=multipart_boundary,
        )
    headers = _payload_headers(
        memento_headers_for_capture(selection.capture, original_url=original_url),
        app_origin=app_origin,
        replay_origin=replay_origin,
        lookup_ms=lookup_ms,
        candidate_count=selection.candidate_count,
        capture_second=selection.capture_second,
    )
    return Response(
        content=payload,
        status_code=capture_lookup.response_status(selection),
        media_type=content_type or "application/octet-stream",
        headers=headers,
    )


def _wrapper_response(*, timestamp: int, original_url: str, app_origin: str, replay_origin: str) -> HTMLResponse:
    if _origin(app_origin) == _origin(replay_origin):
        raise HTTPException(status_code=503, detail="APP_ORIGIN and REPLAY_ORIGIN must be different origins")
    payload_url = replay_url(replay_origin, timestamp, original_url)
    title = html.escape(f"Archived replay: {original_url}")
    escaped_payload = html.escape(payload_url, quote=True)
    document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>html,body,iframe{{border:0;height:100%;margin:0;width:100%}}iframe{{display:block}}</style></head>
<body><iframe id="archive" title="{title}" sandbox="allow-scripts allow-forms allow-same-origin" referrerpolicy="no-referrer" data-src="{escaped_payload}"></iframe>
<script>const f=document.getElementById('archive');f.src=f.dataset.src+window.location.hash;</script></body></html>"""
    csp = (
        "default-src 'none'; "
        "script-src 'unsafe-inline'; "
        "style-src 'unsafe-inline'; "
        f"frame-src {_origin(replay_origin)}; "
        "base-uri 'none'; object-src 'none'"
    )
    return HTMLResponse(
        content=document,
        headers={
            "Content-Security-Policy": csp,
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-DNS-Prefetch-Control": "off",
        },
    )


def _payload_headers(
    extra: dict[str, str],
    *,
    app_origin: str,
    replay_origin: str,
    lookup_ms: float,
    candidate_count: int,
    capture_second: int,
) -> dict[str, str]:
    return {
        "Content-Security-Policy": _payload_csp(app_origin=app_origin, replay_origin=replay_origin),
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "X-DNS-Prefetch-Control": "off",
        "Server-Timing": f"archive_lookup;dur={lookup_ms:.3f}",
        "X-Archive-Candidate-Count": str(candidate_count),
        "X-Archive-Capture-Timestamp": str(capture_second),
        **extra,
    }


def _decode_text(payload: bytes, content_type: str | None) -> str:
    charset = "utf-8"
    for parameter in (content_type or "").split(";")[1:]:
        name, separator, value = parameter.strip().partition("=")
        if separator and name.casefold() == "charset" and value.strip(" \"'"):
            charset = value.strip(" \"'")
            break
    try:
        return payload.decode(charset)
    except (LookupError, UnicodeDecodeError):
        return payload.decode("utf-8", errors="replace")


def _is_javascript(content_type: str | None) -> bool:
    media_type = (content_type or "").split(";", 1)[0].strip().casefold()
    return media_type in {"application/javascript", "application/ecmascript", "text/javascript", "text/ecmascript"}


def _is_replay_origin(request: Request, replay_origin: str) -> bool:
    expected = urlsplit(replay_origin)
    actual_port = request.url.port or (443 if request.url.scheme == "https" else 80)
    expected_port = expected.port or (443 if expected.scheme == "https" else 80)
    return (
        request.url.scheme.casefold(),
        (request.url.hostname or "").casefold(),
        actual_port,
    ) == (expected.scheme.casefold(), (expected.hostname or "").casefold(), expected_port)


def _is_direct_document_navigation(request: Request) -> bool:
    return request.headers.get("sec-fetch-dest", "").casefold() == "document"


def _payload_csp(*, app_origin: str, replay_origin: str) -> str:
    ancestors = f"{_origin(app_origin)} {_origin(replay_origin)}"
    return (
        "default-src 'self' data: blob:; "
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob:; "
        "style-src 'self' 'unsafe-inline' data: blob:; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "media-src 'self' data: blob:; "
        "connect-src 'self'; "
        "worker-src 'self' blob:; "
        "frame-src 'self' data: blob:; "
        "form-action 'self'; "
        "base-uri 'self'; "
        "object-src 'none'; "
        f"frame-ancestors {ancestors}"
    )


def _origin(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise HTTPException(status_code=503, detail="invalid replay origin configuration")
    port = parts.port
    default = 80 if parts.scheme == "http" else 443
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host}{f':{port}' if port is not None and port != default else ''}"


def _url_lookup(operation):
    try:
        return operation()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


__all__ = ["render_archive", "render_router", "router"]
