from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Request
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.failures import raise_http_failure
from webarchiver.time import unix_seconds
from webarchiver.candidate_discovery.fast_feedback_policy import (
    RUNTIME_FAST_FEEDBACK_PROBABILITIES,
)
from webarchiver.db.models import GetUrl
from webarchiver.scheduler.url_identity import frontier_url_seen_filter_key as build_frontier_url_seen_filter_key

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


def _serialize_url(item: GetUrl) -> dict[str, object]:
    return {
        "id": item.id,
        "url_id": item.id,
        "url": item.original_url,
        "topic_score": item.topic_score,
        "uncertainty_score": item.uncertainty,
        "priority_score": item.score,
        "suppression_reason": item.suppression_reason,
        "last_attempted_at": unix_seconds(item.last_attempted_at),
        "last_success_at": unix_seconds(item.last_success_at),
        "last_error_kind": item.last_error_kind,
        "consecutive_failures": item.consecutive_failures,
    }


@router.get("")
def list_frontier(limit: int = 500, db: Session = Depends(db_session)) -> dict[str, list]:
    rows = (
        db.query(GetUrl)
        .filter(GetUrl.is_deleted.is_(False), GetUrl.suppression_reason.is_(None))
        .order_by(GetUrl.id.asc())
        .limit(max(1, min(limit, 1000)))
        .all()
    )
    return {"items": [_serialize_url(row) for row in rows]}


@router.get("/summary")
def frontier_summary(
    db: Session = Depends(db_session),
    service=Depends(_archive_service),
) -> dict[str, object]:
    total = db.query(GetUrl).filter(GetUrl.is_deleted.is_(False)).count()
    suppressed = (
        db.query(GetUrl)
        .filter(GetUrl.is_deleted.is_(False), GetUrl.suppression_reason.is_not(None))
        .count()
    )
    failed = (
        db.query(GetUrl)
        .filter(GetUrl.is_deleted.is_(False), GetUrl.last_error_kind.is_not(None))
        .count()
    )
    return {
        "total_count": total,
        "eligible_count": total - suppressed,
        "suppressed_count": suppressed,
        "failed_count": failed,
        "sweep": service.frontier_runner.runtime_frontier_queue_status(),
    }


@router.get("/runtime-queue")
def runtime_frontier_queue(
    service=Depends(_archive_service),
) -> dict[str, object]:
    return service.frontier_runner.runtime_frontier_queue_status()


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


@router.get("/seen-filter-key")
def frontier_url_seen_filter_key(url: str, shard_count: int = 1024) -> dict[str, object]:
    try:
        return build_frontier_url_seen_filter_key(url, shard_count=shard_count)
    except ValueError as exc:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="invalid_seen_filter_request",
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
    query = db.query(GetUrl).filter(GetUrl.is_deleted.is_(False))
    if after_url_id is not None:
        query = query.filter(GetUrl.id > after_url_id)
    rows = query.order_by(GetUrl.id.asc()).limit(limit + 1).all()
    page_rows = rows[:limit]
    return {
        "profile": "sweep-frontier-page-v1",
        "source": "get_urls",
        "ordering": "url_id_keyset",
        "after_url_id": after_url_id,
        "limit": limit,
        "has_more": len(rows) > limit,
        "next_cursor": page_rows[-1].id if page_rows else after_url_id,
        "items": [_serialize_url(row) for row in page_rows],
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
    return result


def _optional_proxy_url(value: object) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise_http_failure(400, error_kind="validation_error", reason="invalid_proxy_url", next_action="fix_request")
    text = value.strip()
    if not text:
        return None
    return text


def _frontier_url_or_404(db: Session, frontier_id: int) -> GetUrl:
    item = db.query(GetUrl).filter(GetUrl.id == frontier_id, GetUrl.is_deleted.is_(False)).one_or_none()
    if item is None:
        raise_http_failure(404, error_kind="not_found", reason="frontier_item_not_found", next_action="fix_request")
    return item


@router.post("/{frontier_id}/retry")
def retry_frontier(frontier_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    """Clear the attempt stamp so the current round picks the URL up again."""
    item = _frontier_url_or_404(db, frontier_id)
    item.last_attempted_at = None
    item.last_http_status = None
    item.last_error_kind = None
    item.consecutive_failures = 0
    item.suppression_reason = None
    db.commit()
    return _serialize_url(item)


@router.post("/{frontier_id}/suppress")
def suppress_frontier(frontier_id: int, payload: dict[str, object] | None = Body(default=None), db: Session = Depends(db_session)) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    item = _frontier_url_or_404(db, frontier_id)
    item.suppression_reason = str(body.get("reason") or "operator-suppressed")
    db.commit()
    return _serialize_url(item)
