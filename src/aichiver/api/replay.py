from __future__ import annotations

import html
from time import perf_counter

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from aichiver.api.deps import app_resources, db_session
from aichiver.api.render_sandbox import sandbox_headers
from aichiver.api.request_body import MAX_CAPTURE_BODY_BYTES, read_bounded_request_body
from aichiver.archive.replay import capture_lookup
from aichiver.archive.replay.rewriter import (
    rewrite_replay_css,
    rewrite_replay_html,
    rewrite_replay_javascript,
)
from aichiver.archive.replay.rewriter.decision import decide_replay_rewrite
from aichiver.url_identity import (
    embedded_original_url,
    parse_unix_second,
    replay_url,
)
from aichiver.request_identity import normalize_request_identity
from aichiver.http_content_encoding import ContentDecodingError
from aichiver.parsing.text_encoding import decode_document


render_router = APIRouter(tags=["replay"])


def _archive_identity(request: Request, timestamp_text: str, *, prefix: bytes) -> tuple[int, str]:
    try:
        return parse_unix_second(timestamp_text), embedded_original_url(
            request.scope.get("raw_path", b"").removeprefix(prefix),
            request.scope.get("query_string", b""),
            timestamp_text=timestamp_text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@render_router.get("/render/{timestamp_text}/{original_url:path}")
def archive_wrapper(timestamp_text: str, original_url: str, request: Request) -> HTMLResponse:
    """Console page whose opaque iframe loads the archived document from this address."""
    timestamp, archived_url = _archive_identity(request, timestamp_text, prefix=b"")
    origin = str(request.base_url).rstrip("/")
    return _wrapper_response(replay_url(origin + "/replay", timestamp, archived_url), archived_url)


@render_router.get("/replay/render/{timestamp_text}/{original_url:path}")
@render_router.post("/replay/render/{timestamp_text}/{original_url:path}")
async def render_archive(
    timestamp_text: str,
    original_url: str,
    request: Request,
    db: Session = Depends(db_session),
) -> Response:
    timestamp, archived_url = _archive_identity(request, timestamp_text, prefix=b"/replay")
    origin = str(request.base_url).rstrip("/")
    if _is_direct_document_navigation(request):
        if request.method == "GET":
            return RedirectResponse(replay_url(origin, timestamp, archived_url), status_code=307)
        raise HTTPException(status_code=403, detail="replay payload documents must be loaded by the archive wrapper")

    lookup_started = perf_counter()
    try:
        if request.method == "GET":
            selection = capture_lookup.nearest_get_capture(db, archived_url, timestamp)
        else:
            content_type = request.headers.get("content-type")
            if not content_type:
                raise HTTPException(status_code=415, detail="archived POST replay requires Content-Type")
            try:
                identity = normalize_request_identity(
                    content_type,
                    await read_bounded_request_body(
                        request,
                        maximum=MAX_CAPTURE_BODY_BYTES,
                        too_large_detail="replay_post_body_too_large",
                    ),
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            selection = capture_lookup.nearest_post_capture(db, archived_url, identity, timestamp)
        lookup_ms = (perf_counter() - lookup_started) * 1000
        if selection is None:
            raise HTTPException(status_code=404, detail="no archived capture matches this request")
        if selection.capture.error_kind is not None:
            raise HTTPException(status_code=422, detail={
                "reason": "archived_capture_failed",
                "error_kind": selection.capture.error_kind,
                "message": selection.capture.error_message,
                "has_body": selection.artifact is not None,
            })
        payload = capture_lookup.read_decoded_selection_bytes(
            selection, storage=app_resources(request).script_resources.storage,
        )
    except capture_lookup.ReplayStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ContentDecodingError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _payload_response(
        selection=selection,
        payload=payload,
        content_type=selection.response_content_type,
        origin=origin,
        original_url=archived_url,
        lookup_ms=lookup_ms,
    )


def _payload_response(
    *,
    selection: capture_lookup.ReplaySelection,
    payload: bytes,
    content_type: str,
    origin: str,
    original_url: str,
    lookup_ms: float,
) -> Response:
    replay_origin = origin + "/replay"
    base_url = selection.capture.final_url_override or selection.original_url or original_url
    mode = decide_replay_rewrite(content_type, url_kind=selection.capture.url_kind)
    if mode == "html":
        payload = rewrite_replay_html(
            decode_document(payload, content_type).text,
            base_url=base_url,
            parent_timestamp=selection.capture_second,
            replay_origin=replay_origin,
        ).encode("utf-8")
        content_type = "text/html; charset=utf-8"
    elif mode == "css":
        payload = rewrite_replay_css(
            decode_document(payload, content_type).text,
            base_url=base_url,
            parent_timestamp=selection.capture_second,
            replay_origin=replay_origin,
        ).encode("utf-8")
        content_type = "text/css; charset=utf-8"
    elif mode == "js":
        source = decode_document(payload, content_type).text
        rewritten = rewrite_replay_javascript(
            source,
            base_url=base_url,
            parent_timestamp=selection.capture_second,
            replay_origin=replay_origin,
        )
        if rewritten != source:
            payload = rewritten.encode("utf-8")
            content_type = "text/javascript; charset=utf-8"
    headers = {
        **sandbox_headers(origin, forms=True),
        "X-DNS-Prefetch-Control": "off",
        "Server-Timing": f"archive_lookup;dur={lookup_ms:.3f}",
        "X-Archive-Capture-Timestamp": str(selection.capture_second),
        "Content-Type": content_type,
    }
    return Response(
        content=payload,
        status_code=capture_lookup.response_status(selection),
        headers=headers,
    )


def _wrapper_response(payload_url: str, original_url: str) -> HTMLResponse:
    title = html.escape(f"Archived replay: {original_url}")
    escaped_payload = html.escape(payload_url, quote=True)
    document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>html,body,iframe{{border:0;height:100%;margin:0;width:100%}}iframe{{display:block}}</style></head>
<body><iframe id="archive" title="{title}" sandbox="allow-scripts allow-forms" referrerpolicy="no-referrer" data-src="{escaped_payload}"></iframe>
<script>const f=document.getElementById('archive');f.src=f.dataset.src+window.location.hash;</script></body></html>"""
    return HTMLResponse(
        content=document,
        headers={
            "Content-Security-Policy": (
                "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                "frame-src 'self'; base-uri 'none'; object-src 'none'"
            ),
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-DNS-Prefetch-Control": "off",
        },
    )


def _is_direct_document_navigation(request: Request) -> bool:
    return request.headers.get("sec-fetch-dest", "").casefold() == "document"


__all__ = ["archive_wrapper", "render_archive", "render_router"]
