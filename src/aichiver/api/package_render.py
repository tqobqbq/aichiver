from __future__ import annotations

import html
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from site_package_sdk import CaptureRef, RenderResult
from aichiver.api.deps import app_resources, db_session
from aichiver.api.origin import request_uses_origin
from aichiver.api.render_sandbox import sandbox_headers
from aichiver.archive.replay.capture_lookup import ReplayGraphError, capture_selection
from aichiver.archive.replay.rewriter import rewrite_replay_html
from aichiver.parsing.text_encoding import decode_document
from aichiver.db.models import ApexBlacklistEntry, ApexDomain, FullDomain, SiteAiPackage
from aichiver.config import Settings, get_settings
from aichiver.packages.contracts import (
    CallDeferred,
    HostProcessingError,
    PackageCallFailed,
    PackageCallTimedOut,
    PackageContractError,
    PackageRevisionChanged,
    PackageRuntimeError,
)
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.current import PACKAGE_ZERO_REVISION
from aichiver.url_identity import canonical_wire_url

router = APIRouter(tags=["site-ai-render"])


def package_render_runtime(request: Request) -> PackageRuntime:
    return app_resources(request).package_runtime


@router.get("/package-render/{capture_kind}/{capture_id}")
@router.get("/package-render/{capture_kind}/{capture_id}/document")
def render_package_capture(
    capture_kind: str,
    capture_id: str,
    request: Request,
    url: str = Query(...),
    db: Session = Depends(db_session),
    runtime: PackageRuntime = Depends(package_render_runtime),
) -> Response:
    settings = get_settings()
    local_payload = request.url.path.endswith("/document")
    is_render_origin = local_payload or request_uses_origin(request, settings.package_render_origin)
    is_app_origin = request_uses_origin(request, settings.app_origin)
    if settings.enforce_write_origin and not is_render_origin and not is_app_origin:
        raise HTTPException(status_code=404, detail="not_found")

    try:
        canonical = canonical_wire_url(url)
        capture = CaptureRef.from_public_json({"kind": capture_kind, "id": capture_id})
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="invalid_render_identity") from exc

    if not is_render_origin:
        return _wrapper(canonical, capture, str(request.base_url).rstrip("/"))

    try:
        try:
            selection = capture_selection(
                db,
                capture_kind=capture.kind,
                capture_id=capture.id,
            )
        except ReplayGraphError as exc:
            raise HTTPException(
                status_code=503,
                detail="capture_graph_unavailable",
            ) from exc
        if selection is None:
            raise HTTPException(status_code=404, detail="capture_not_found")
        if selection.original_url != canonical:
            raise HTTPException(status_code=404, detail="capture_not_found")

        route = db.execute(
            select(
                ApexDomain.site_ai_package_id,
                SiteAiPackage.current_commit_oid,
                ApexBlacklistEntry.apex_domain_id.is_not(None).label("blacklisted"),
            )
            .join(FullDomain, FullDomain.apex_domain_id == ApexDomain.id)
            .join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id)
            .outerjoin(ApexBlacklistEntry, ApexBlacklistEntry.apex_domain_id == ApexDomain.id)
            .where(FullDomain.id == selection.url.full_domain_id)
        ).one_or_none()
    finally:
        db.rollback()
    # Blacklisted apexes keep their archive but render nothing.
    if route is not None and route.blacklisted:
        raise HTTPException(status_code=404, detail="capture_not_found")
    # A non-default package without a current commit cannot pin the revision a
    # cached Cell is serving, so it is not a render binding.
    if route is None or (
        route.site_ai_package_id != 0 and route.current_commit_oid is None
    ):
        raise HTTPException(status_code=409, detail="render_binding_changed")

    try:
        result = runtime.call(
            int(route.site_ai_package_id),
            "router",
            "render",
            {"url": canonical, "capture": capture},
            url=canonical,
            expected_revision=(
                route.current_commit_oid or PACKAGE_ZERO_REVISION
            ),
        )
    except PackageRevisionChanged as exc:
        raise HTTPException(status_code=409, detail="render_binding_changed") from exc
    except PackageCallFailed as exc:
        if exc.error_kind == "LookupError":
            raise HTTPException(
                status_code=409, detail="render_binding_changed"
            ) from exc
        raise HTTPException(status_code=502, detail="package_render_failed") from exc
    except PackageContractError as exc:
        raise HTTPException(status_code=502, detail="package_render_unavailable") from exc
    except PackageCallTimedOut as exc:
        raise HTTPException(status_code=504, detail="package_render_unavailable") from exc
    except (PackageRuntimeError, HostProcessingError) as exc:
        raise HTTPException(
            status_code=503, detail="package_render_unavailable"
        ) from exc
    if isinstance(result, CallDeferred):
        result = RenderResult(
            body=settings.package_render_maintenance_body.encode("utf-8"),
            media_type="text/plain; charset=utf-8", status_code=503,
        )
    if not isinstance(result, RenderResult):
        raise HTTPException(status_code=502, detail="invalid_package_render_result")

    headers = sandbox_headers(str(request.base_url).rstrip("/")) if local_payload else _payload_headers(settings)
    headers["Content-Type"] = result.media_type
    body = result.body
    if local_payload and route.site_ai_package_id == 0 and result.media_type.split(";", 1)[0] == "text/html":
        body = rewrite_replay_html(
            decode_document(body, result.media_type).text,
            base_url=selection.capture.final_url_override or selection.original_url,
            parent_timestamp=selection.capture_second,
            replay_origin=str(request.base_url).rstrip("/") + "/replay",
        ).encode("utf-8")
        headers["Content-Type"] = "text/html; charset=utf-8"
    return Response(
        content=body,
        status_code=result.status_code,
        headers=headers,
    )


def _wrapper(url: str, capture: CaptureRef, origin: str) -> HTMLResponse:
    query = urlencode({"url": url})
    source = (
        f"/package-render/{capture.kind}/{quote(str(capture.id), safe='')}/document?{query}"
    )
    title = html.escape(f"Package render: {url}")
    escaped_source = html.escape(source, quote=True)
    document = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{title}</title><style>html,body,iframe{{border:0;height:100%;"
        "margin:0;width:100%}}iframe{display:block}</style></head>"
        f'<body><iframe title="{title}" src="{escaped_source}" '
        'sandbox="allow-scripts allow-forms" '
        'referrerpolicy="no-referrer"></iframe></body></html>'
    )
    return HTMLResponse(
        document,
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'unsafe-inline'; "
                "frame-src 'self'; base-uri 'none'; object-src 'none'"
            ),
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _payload_headers(settings: Settings) -> dict[str, str]:
    ancestors = settings.app_origin if settings.enforce_write_origin else "*"
    return {
        "Cache-Control": "no-store",
        "Content-Security-Policy": (
            "default-src 'self' data: blob:; base-uri 'none'; object-src 'none'; "
            "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' data: blob:; "
            "connect-src 'self'; form-action 'self'; "
            f"frame-ancestors {ancestors}"
        ),
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Cross-Origin-Resource-Policy": "same-site" if settings.enforce_write_origin else "cross-origin",
    }


__all__ = ["package_render_runtime", "router"]
