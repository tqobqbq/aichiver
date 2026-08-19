from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.failures import raise_http_failure
from aichiver.api.pagination import (
    CursorError,
    cursor_http_error,
    cursor_int,
    cursor_text,
    decode_cursor,
    encode_cursor,
)
from aichiver.application.domains.models import DomainCaptureView, DomainStatus
from aichiver.application.domains.service import (
    domain_capture_page,
    list_domains,
    update_domain_status as set_domain_status,
)
from aichiver.capture_identity import capture_id_wire
from aichiver.replay.capture_lookup import ReplayGraphError

router = APIRouter(prefix="/api/domains", tags=["domains"])


@router.get("")
def list_apex_domains(
    q: str = Query(default="", max_length=255),
    status: str | None = Query(default=None, max_length=50),
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    query_text = q.strip()
    status_filter = (
        _parse_apex_domain_status(status)
        if status is not None and status.strip()
        else None
    )
    filters = {
        "q": query_text,
        "status": status_filter.value if status_filter is not None else None,
    }
    try:
        key = decode_cursor(cursor, "apex-domains", filters=filters) if cursor else None
        after = (
            cursor_text(key, "hostname", maximum=255),
            cursor_int(
                key,
                "id",
                minimum=-(1 << 31),
                maximum=(1 << 31) - 1,
            ),
        ) if key is not None else None
    except CursorError as exc:
        raise cursor_http_error(exc) from exc
    page, has_more = list_domains(
        db,
        query_text=query_text,
        status=status_filter,
        after=after,
        limit=limit,
    )
    next_cursor = None
    if has_more and page:
        next_cursor = encode_cursor(
            "apex-domains",
            {"hostname": page[-1].apex_hostname, "id": page[-1].id},
            filters=filters,
        )
    return {
        "items": [
            {
                "id": item.id,
                "apex_hostname": item.apex_hostname,
                "status": item.status.value,
                "seen_http": item.seen_http,
                "seen_https": item.seen_https,
                "crawl_count": item.crawl_count,
                "success_count": item.success_count,
                "failure_count": item.failure_count,
                "site_ai_package_id": item.site_ai_package_id,
                "pending_site_ai_package_id": item.pending_site_ai_package_id,
                "site_ai_package_waiting": item.site_ai_package_waiting,
            }
            for item in page
        ],
        "has_more": has_more,
        "next_cursor": next_cursor,
    }


@router.post("/{apex_domain_id}/status")
def update_domain_status(
    apex_domain_id: int,
    payload: dict[str, str],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    requested_status = _parse_apex_domain_status(payload.get("status"))
    apex = set_domain_status(db, apex_domain_id, requested_status)
    if apex is None:
        raise HTTPException(status_code=404, detail="apex domain not found")
    return {
        "id": apex.id,
        "apex_hostname": apex.apex_hostname,
        "status": requested_status.value,
    }


@router.get("/{apex_domain_id}/captures")
def list_domain_captures(
    apex_domain_id: int,
    cursor: str | None = None,
    limit: int = Query(default=30, ge=1, le=100),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    filters = {"apex_domain_id": apex_domain_id}
    try:
        key = decode_cursor(cursor, "domain-captures", filters=filters) if cursor else None
        positions = {
            source: cursor_int(key, f"{source}_max_id")
            for source in _CAPTURE_SOURCES
        } if key is not None else {}
    except CursorError as exc:
        raise cursor_http_error(exc) from exc

    try:
        page = domain_capture_page(
            db,
            apex_domain_id=apex_domain_id,
            positions=positions,
            limit=limit,
        )
    except ReplayGraphError:
        raise_http_failure(
            503,
            error_kind="storage_error",
            reason="capture_graph_invalid",
            next_action="inspect_logs",
        )
    if page is None:
        raise HTTPException(status_code=404, detail="apex domain not found")
    apex = page.domain
    return {
        "domain": {
            "id": apex.id,
            "apex_hostname": apex.apex_hostname,
            "status": apex.status.value,
            "crawl_count": apex.crawl_count,
            "success_count": apex.success_count,
            "failure_count": apex.failure_count,
            "site_ai_package_id": apex.site_ai_package_id,
            "pending_site_ai_package_id": apex.pending_site_ai_package_id,
            "site_ai_package_waiting": apex.site_ai_package_waiting,
        },
        "items": [
            _domain_capture_item(entry)
            for entry in page.entries
        ],
        "has_more": page.has_more,
        "next_cursor": (
            encode_cursor(
                "domain-captures",
                {
                    f"{source}_max_id": page.next_positions[source]
                    for source in _CAPTURE_SOURCES
                },
                filters=filters,
            )
            if page.has_more and page.entries
            else None
        ),
    }


_CAPTURE_SOURCES = ("get", "post")


def _parse_apex_domain_status(value: object) -> DomainStatus:
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="invalid status")
    try:
        return DomainStatus(value.strip().lower())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid status") from exc


def _domain_capture_item(entry: DomainCaptureView) -> dict[str, object]:
    return {
        "kind": entry.source,
        "id": capture_id_wire(entry.capture_id),
        "final_url": entry.final_url,
        "http_status": entry.http_status,
        "occurred_at": entry.capture_second,
        "captured_at": entry.capture_second,
    }
