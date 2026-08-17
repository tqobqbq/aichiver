from __future__ import annotations

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.failures import raise_http_failure
from webarchiver.api.keyset import (
    CursorError,
    cursor_http_error,
    cursor_int,
    cursor_text,
    datetime_cursor_value,
    decode_cursor,
    encode_cursor,
)
from webarchiver.capture_identity import capture_finished_at, capture_id_wire
from webarchiver.db.enums import ApexDomainStatus
from webarchiver.db.models import ApexDomain
from webarchiver.replay.capture_lookup import (
    ReplayGraphError,
    domain_capture_selections,
)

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
    query = db.query(ApexDomain)
    if query_text:
        query = query.filter(ApexDomain.apex_hostname.ilike(f"%{query_text}%"))
    if status_filter is not None:
        query = query.filter(ApexDomain.status == status_filter)
    if after is not None:
        hostname, apex_id = after
        query = query.filter(
            sa.or_(
                ApexDomain.apex_hostname > hostname,
                sa.and_(ApexDomain.apex_hostname == hostname, ApexDomain.id > apex_id),
            )
        )
    rows = query.order_by(ApexDomain.apex_hostname.asc(), ApexDomain.id.asc()).limit(limit + 1).all()
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit and page:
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
        "has_more": len(rows) > limit,
        "next_cursor": next_cursor,
    }


@router.post("/{apex_domain_id}/status")
def update_domain_status(
    apex_domain_id: int,
    payload: dict[str, str],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    requested_status = _parse_apex_domain_status(payload.get("status"))
    apex = db.query(ApexDomain).filter(ApexDomain.id == apex_domain_id).one_or_none()
    if apex is None:
        raise HTTPException(status_code=404, detail="apex domain not found")
    apex.status = requested_status
    db.commit()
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
    apex = (
        db.query(ApexDomain)
        .filter(ApexDomain.id == apex_domain_id)
        .one_or_none()
    )
    if apex is None:
        raise HTTPException(status_code=404, detail="apex domain not found")
    filters = {"apex_domain_id": apex_domain_id}
    try:
        key = decode_cursor(cursor, "domain-captures", filters=filters) if cursor else None
        positions = {
            source: cursor_int(key, f"{source}_max_id")
            for source in _CAPTURE_SOURCES
        } if key is not None else {}
    except CursorError as exc:
        raise cursor_http_error(exc) from exc

    candidates: list[tuple[tuple[int, int, int], str, object]] = []
    try:
        for source, kind_order in (("get", 1), ("post", 0)):
            selections = domain_capture_selections(
                db,
                capture_kind=source,
                apex_domain_id=apex_domain_id,
                max_capture_id=positions.get(source),
                limit=limit + 1,
            )
            if source not in positions:
                positions[source] = (
                    int(selections[0].capture.id) if selections else 0
                )
            candidates.extend(
                (
                    _domain_capture_key(selection.capture, kind_order),
                    source,
                    selection,
                )
                for selection in selections
            )
    except ReplayGraphError:
        raise_http_failure(
            503,
            error_kind="storage_error",
            reason="capture_graph_invalid",
            next_action="inspect_logs",
        )
    candidates.sort(key=lambda candidate: candidate[0], reverse=True)
    page = candidates[:limit]
    next_positions = dict(positions)
    for _key, source, selection in page:
        next_positions[source] = min(
            next_positions[source],
            int(selection.capture.id) - 1,
        )

    has_more = len(candidates) > limit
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
            _domain_capture_item(source, selection)
            for _, source, selection in page
        ],
        "has_more": has_more,
        "next_cursor": (
            encode_cursor(
                "domain-captures",
                {f"{source}_max_id": next_positions[source] for source in _CAPTURE_SOURCES},
                filters=filters,
            )
            if has_more and page
            else None
        ),
    }


_CAPTURE_SOURCES = ("get", "post")


def _parse_apex_domain_status(value: object) -> ApexDomainStatus:
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="invalid status")
    try:
        return ApexDomainStatus(value.strip().lower())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid status") from exc


def _domain_capture_key(row: object, kind_order: int) -> tuple[int, int, int]:
    return datetime_cursor_value(capture_finished_at(int(row.id))), kind_order, int(row.id)


def _domain_capture_item(source: str, selection: object) -> dict[str, object]:
    capture = selection.capture
    capture_second = int(selection.capture_second)
    return {
        "kind": source,
        "id": capture_id_wire(int(capture.id)),
        "final_url": capture.final_url_override or selection.original_url,
        "http_status": capture.http_status,
        "occurred_at": capture_second,
        "captured_at": capture_second,
    }
