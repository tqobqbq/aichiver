from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import select

from aichiver.api.deps import db_session
from aichiver.api.failures import raise_http_failure
from aichiver.api.packages.dependencies import console_errors, console_service
from aichiver.packages.console.service import SiteAiConsoleService
from aichiver.db.models import ApexBlacklistEntry, ApexDomain
from aichiver.api.pagination import (
    CursorError,
    cursor_http_error,
    cursor_int,
    cursor_text,
    decode_cursor,
    encode_cursor,
)
from aichiver.application.domains.models import DomainCaptureView, DomainStatus, DomainView
from aichiver.application.domains.discovery import search_apexes
from aichiver.application.domains.service import (
    domain_capture_page,
    list_domains,
    update_domain_status as set_domain_status,
)
from aichiver.capture_identity import capture_id_wire
from aichiver.archive.replay.capture_lookup import ReplayGraphError
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN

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
                minimum=SIGNED_INT32_MIN,
                maximum=SIGNED_INT32_MAX,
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
        "items": [_domain_item(item) for item in page],
        "has_more": has_more,
        "next_cursor": next_cursor,
    }


@router.get("/search")
def search_authoring_domains(
    q: str = Query(min_length=1, max_length=255),
    limit: int = Query(default=20, ge=1, le=32),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_apexes(db, query=q, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/blacklist")
def list_blacklisted_domains(db: Session = Depends(db_session)) -> dict[str, object]:
    rows = db.execute(select(ApexDomain.id, ApexDomain.apex_hostname, ApexDomain.site_ai_package_id)
                      .join(ApexBlacklistEntry, ApexBlacklistEntry.apex_domain_id == ApexDomain.id)
                      .order_by(ApexDomain.apex_hostname))
    return {"items": [dict(row._mapping) for row in rows]}


@router.post("/{apex_domain_id}/blacklist")
def blacklist_domain(
    apex_domain_id: int,
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        return service.workflow.blacklist_apex(apex_domain_id)


@router.delete("/{apex_domain_id}/blacklist")
def unblacklist_domain(apex_domain_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    if db.get(ApexDomain, apex_domain_id) is None:
        raise HTTPException(status_code=404, detail="apex domain not found")
    entry = db.get(ApexBlacklistEntry, apex_domain_id)
    if entry is not None:
        db.delete(entry)
    db.commit()
    return {"id": apex_domain_id, "blacklisted": False}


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
        "domain": _domain_item(apex),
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


def _domain_item(domain: DomainView) -> dict[str, object]:
    return {
        "id": domain.id,
        "apex_hostname": domain.apex_hostname,
        "status": domain.status.value,
        "site_ai_package_id": domain.site_ai_package_id,
        "pending_site_ai_package_id": domain.pending_site_ai_package_id,
        "site_ai_package_waiting": domain.site_ai_package_waiting,
        "route_state": domain.route_state,
        "success_count": domain.success_count,
        "failure_count": domain.failure_count,
        "automatic_authoring_count": domain.automatic_authoring_count,
        "score": domain.score,
        "next_threshold": domain.next_threshold,
    }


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
        "captured_at": entry.capture_second,
    }
