from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Body, Depends, Request
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.failures import raise_http_failure
from webarchiver.artifact_locator import artifact_id_wire
from webarchiver.capture_identity import capture_id_wire
from webarchiver.time import unix_seconds
from webarchiver.candidate_discovery.fast_feedback_policy import (
    RUNTIME_FAST_FEEDBACK_PROBABILITIES,
)
from webarchiver.db.models import ApexDomain, FullDomain, GetUrl, GetUrlState
from webarchiver.url_identity import reconstruct_persisted_url

router = APIRouter(prefix="/api/frontier", tags=["frontier"])


def _archive_service(request: Request):
    try:
        return request.app.state.site_ai_runtime.require_archive_service()
    except Exception as exc:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=503,
            detail="execution boundary unavailable",
        ) from exc


def _serialize_url(
    item: GetUrl,
    state: GetUrlState,
    full_domain: FullDomain,
    apex: ApexDomain,
) -> dict[str, object]:
    return {
        "id": item.id,
        "url_id": item.id,
        "url": reconstruct_persisted_url(
            apex_hostname=str(apex.apex_hostname),
            subdomain=full_domain.subdomain,
            is_https=bool(item.is_https),
            path=str(item.path),
        ),
        "topic_score": state.topic_score,
        "uncertainty_score": state.uncertainty,
        "priority_score": state.score,
        "suppression_reason": state.suppression_reason,
        "last_attempted_at": unix_seconds(state.last_attempted_at),
        "last_success_at": unix_seconds(state.last_success_at),
        "last_error_kind": (
            str(state.last_error_kind)
            if state.last_error_kind is not None
            else None
        ),
        "consecutive_failures": state.consecutive_failures,
    }


@router.get("/summary")
def frontier_summary(
    db: Session = Depends(db_session),
    service=Depends(_archive_service),
) -> dict[str, object]:
    total = db.query(GetUrl).count()
    suppressed = (
        db.query(GetUrlState)
        .filter(GetUrlState.suppression_reason.is_not(None))
        .count()
    )
    failed = (
        db.query(GetUrlState)
        .filter(GetUrlState.last_error_kind.is_not(None))
        .count()
    )
    return {
        "total_count": total,
        "eligible_count": total - suppressed,
        "suppressed_count": suppressed,
        "failed_count": failed,
        "sweep": service.frontier_runner.runtime_frontier_queue_status(),
    }


@router.get("/fast-feedback-policy")
def fast_feedback_policy() -> dict[str, object]:
    return RUNTIME_FAST_FEEDBACK_PROBABILITIES.snapshot().as_dict()


@router.patch("/fast-feedback-policy")
def update_fast_feedback_policy(
    payload: dict[str, object] = Body(...),
) -> dict[str, object]:
    try:
        return RUNTIME_FAST_FEEDBACK_PROBABILITIES.update(payload).as_dict()
    except (TypeError, ValueError) as exc:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="invalid_fast_feedback_probabilities",
            next_action="fix_request",
            exc=exc,
        )


@router.get("/page")
def frontier_page(
    db: Session = Depends(db_session),
    after_url_id: int | None = None,
    limit: int = 100,
) -> dict[str, object]:
    if limit < 1 or limit > 1000:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="invalid_frontier_page_request",
            next_action="fix_request",
        )
    query = (
        db.query(GetUrl, GetUrlState, FullDomain, ApexDomain)
        .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
    )
    if after_url_id is not None:
        query = query.filter(GetUrl.id > after_url_id)
    rows = query.order_by(GetUrl.id.asc()).limit(limit + 1).all()
    page_rows = rows[:limit]
    return {
        "profile": "sweep-frontier-page-v1",
        "source": "get_urls+get_url_states",
        "ordering": "url_id_keyset",
        "after_url_id": after_url_id,
        "limit": limit,
        "has_more": len(rows) > limit,
        "next_cursor": page_rows[-1][0].id if page_rows else after_url_id,
        "items": [
            _serialize_url(row, state, domain, apex)
            for row, state, domain, apex in page_rows
        ],
    }


@router.post("/run-next")
def run_next_frontier(
    request: Request,
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
    service=Depends(_archive_service),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    result = service.run_next_frontier(
        db,
        proxy_url=_optional_proxy_url(body.get("proxy_url")),
        global_scope=getattr(request.state, "global_execution_scope", None),
    )
    if result is None:
        raise_http_failure(404, error_kind="not_found", reason="no_eligible_frontier_item", next_action="retry_later")
    return _capture_identity_fields_wire(result)


def _capture_identity_fields_wire(value: object) -> object:
    """Serialize an otherwise opaque execution result for the public API.

    The application boundary deliberately keeps Capture ids as Python
    integers and capture instants as datetimes.  JavaScript cannot represent
    every signed BIGINT exactly, so semantically named Capture and Artifact
    identity fields become decimal strings. Datetimes remain the API's usual
    Unix-second numbers; ordinary URL/domain identifiers remain JSON numbers.
    """

    if isinstance(value, list):
        return [_capture_identity_fields_wire(item) for item in value]
    if isinstance(value, tuple):
        return [_capture_identity_fields_wire(item) for item in value]
    if isinstance(value, datetime):
        return unix_seconds(value)
    if not isinstance(value, dict):
        return value
    payload: dict[object, object] = {}
    for key, item in value.items():
        if isinstance(item, int) and not isinstance(item, bool) and key in {
                "capture_id",
                "last_capture_id",
                "from_capture_id",
                "to_capture_id",
            }:
            payload[key] = capture_id_wire(item)
        elif isinstance(item, int) and not isinstance(item, bool) and key in {
            "artifact_id",
            "request_artifact_id",
            "response_artifact_id",
            "request_body_id",
        }:
            payload[key] = artifact_id_wire(item)
        else:
            payload[key] = _capture_identity_fields_wire(item)
    return payload


def _optional_proxy_url(value: object) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise_http_failure(400, error_kind="validation_error", reason="invalid_proxy_url", next_action="fix_request")
    text = value.strip()
    if not text:
        return None
    return text


def _frontier_url_or_404(
    db: Session,
    frontier_id: int,
) -> tuple[GetUrl, GetUrlState, FullDomain, ApexDomain]:
    row = (
        db.query(GetUrl, GetUrlState, FullDomain, ApexDomain)
        .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .filter(GetUrl.id == frontier_id)
        .one_or_none()
    )
    if row is None:
        raise_http_failure(404, error_kind="not_found", reason="frontier_item_not_found", next_action="fix_request")
    return row


@router.post("/{frontier_id}/retry")
def retry_frontier(frontier_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    """Clear the attempt stamp so the current round picks the URL up again."""
    item, state, full_domain, apex = _frontier_url_or_404(db, frontier_id)
    state.last_attempted_at = None
    state.last_http_status = None
    state.last_error_kind = None
    state.consecutive_failures = 0
    state.suppression_reason = None
    db.commit()
    return _serialize_url(item, state, full_domain, apex)


@router.post("/{frontier_id}/suppress")
def suppress_frontier(frontier_id: int, payload: dict[str, object] | None = Body(default=None), db: Session = Depends(db_session)) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    item, state, full_domain, apex = _frontier_url_or_404(db, frontier_id)
    state.suppression_reason = str(body.get("reason") or "operator-suppressed")
    db.commit()
    return _serialize_url(item, state, full_domain, apex)
