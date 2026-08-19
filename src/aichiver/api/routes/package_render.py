from __future__ import annotations

import html
from urllib.parse import quote, urlencode, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from site_package_sdk import CaptureRef
from aichiver.api.deps import db_session
from aichiver.application.archive import queries as archive_queries
from aichiver.replay import capture_lookup
from aichiver.request_identity import render_http_content_type
from aichiver.settings import Settings, get_settings
from aichiver.site_ai.runtime.render import (
    PackageRenderBindingChanged,
    PackageRenderFailed,
    PackageRenderService,
    PackageRenderUnavailable,
)
from aichiver.url_identity import canonical_wire_url

router = APIRouter(tags=["site-ai-render"])


def package_render_service(request: Request) -> PackageRenderService:
    service = getattr(request.app.state, "site_ai_package_render", None)
    if not isinstance(service, PackageRenderService):
        raise HTTPException(status_code=503, detail="package_render_unavailable")
    return service


@router.get("/package-render/{capture_kind}/{capture_id}")
def render_package_capture(
    capture_kind: str,
    capture_id: str,
    request: Request,
    url: str = Query(...),
    db: Session = Depends(db_session),
    service: PackageRenderService = Depends(package_render_service),
) -> Response:
    settings = get_settings()
    is_render_origin = _uses_origin(request, settings.package_render_origin)
    is_app_origin = _uses_origin(request, settings.app_origin)
    if not is_render_origin and not is_app_origin:
        raise HTTPException(status_code=404, detail="not_found")

    try:
        canonical = canonical_wire_url(url)
        capture = CaptureRef.from_public_json({"kind": capture_kind, "id": capture_id})
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="invalid_render_identity") from exc

    if is_app_origin:
        return _wrapper(canonical, capture, settings)

    try:
        selection = archive_queries.capture_selection_read_boundary(
            db,
            capture_kind=capture.kind,
            capture_id=capture.id,
        )
    except capture_lookup.ReplayGraphError as exc:
        raise HTTPException(
            status_code=503, detail="capture_graph_unavailable"
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="capture_graph_unavailable",
        ) from exc
    if selection is None:
        raise HTTPException(status_code=404, detail="capture_not_found")
    try:
        _validate_capture_binding(
            selection,
            capture=capture,
            canonical_url=canonical,
        )
    except capture_lookup.ReplayGraphError as exc:
        raise HTTPException(
            status_code=503,
            detail="capture_graph_unavailable",
        ) from exc

    try:
        result = service.render(url=canonical, capture=capture)
    except PackageRenderBindingChanged as exc:
        raise HTTPException(status_code=409, detail="render_binding_changed") from exc
    except PackageRenderFailed as exc:
        raise HTTPException(status_code=500, detail="package_render_failed") from exc
    except PackageRenderUnavailable as exc:
        raise HTTPException(
            status_code=503, detail="package_render_unavailable"
        ) from exc

    content_type = render_http_content_type(
        result.media_type,
        fixed_boundary=settings.multipart_boundary,
    )
    headers = _payload_headers(settings)
    headers["Content-Type"] = content_type
    return Response(
        content=result.body,
        status_code=result.status_code,
        headers=headers,
    )


def _validate_capture_binding(
    selection: capture_lookup.ReplaySelection,
    *,
    capture: CaptureRef,
    canonical_url: str,
) -> None:
    selected_capture = getattr(selection, "capture", None)
    selected_id = getattr(selected_capture, "id", None)
    if (
        not isinstance(selection, capture_lookup.ReplaySelection)
        or selection.kind != capture.kind
        or type(selected_id) is not int
        or selected_id != capture.id
    ):
        raise capture_lookup.ReplayGraphError(
            "capture verifier returned a different identity"
        )
    try:
        selected_url = canonical_wire_url(selection.original_url)
    except (TypeError, ValueError) as exc:
        raise capture_lookup.ReplayGraphError(
            "capture verifier returned an invalid URL identity"
        ) from exc
    if selected_url != canonical_url:
        raise HTTPException(status_code=404, detail="capture_not_found")


def _wrapper(url: str, capture: CaptureRef, settings: Settings) -> HTMLResponse:
    query = urlencode({"url": url})
    source = (
        f"{settings.package_render_origin}/package-render/"
        f"{capture.kind}/{quote(str(capture.id), safe='')}?{query}"
    )
    title = html.escape(f"Package render: {url}")
    escaped_source = html.escape(source, quote=True)
    document = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{title}</title><style>html,body,iframe{{border:0;height:100%;"
        "margin:0;width:100%}}iframe{display:block}</style></head>"
        f'<body><iframe title="{title}" src="{escaped_source}" '
        'sandbox="allow-scripts allow-forms allow-same-origin" '
        'referrerpolicy="no-referrer"></iframe></body></html>'
    )
    package_origin = _origin(settings.package_render_origin)
    return HTMLResponse(
        document,
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'unsafe-inline'; "
                f"frame-src {package_origin}; base-uri 'none'; object-src 'none'"
            ),
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _payload_headers(settings: Settings) -> dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "Content-Security-Policy": (
            "default-src 'self' data: blob:; base-uri 'none'; object-src 'none'; "
            "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' data: blob:; "
            "connect-src 'self'; form-action 'self'; "
            f"frame-ancestors {_origin(settings.app_origin)}"
        ),
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Cross-Origin-Resource-Policy": "same-site",
    }


def _uses_origin(request: Request, configured: str) -> bool:
    expected = urlsplit(configured)
    actual_port = request.url.port or (443 if request.url.scheme == "https" else 80)
    expected_port = expected.port or (443 if expected.scheme == "https" else 80)
    return (
        request.url.scheme.casefold(),
        (request.url.hostname or "").casefold(),
        actual_port,
    ) == (
        expected.scheme.casefold(),
        (expected.hostname or "").casefold(),
        expected_port,
    )


def _origin(value: str) -> str:
    parts = urlsplit(value)
    port = parts.port
    default = 443 if parts.scheme == "https" else 80
    host = (
        f"[{parts.hostname}]"
        if parts.hostname and ":" in parts.hostname
        else parts.hostname
    )
    return f"{parts.scheme}://{host}{f':{port}' if port is not None and port != default else ''}"


__all__ = ["package_render_service", "router"]
