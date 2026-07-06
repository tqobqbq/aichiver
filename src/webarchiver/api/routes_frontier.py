from __future__ import annotations

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.failures import raise_http_failure
from webarchiver.api.runtime import archive_service
from webarchiver.db.models import Url
from webarchiver.scheduler.url_identity import frontier_url_seen_filter_key as build_frontier_url_seen_filter_key

router = APIRouter(prefix="/api/frontier", tags=["frontier"])
service = archive_service
_ACTIVE_FRONTIER_STATUSES = {"queued", "retry", "revisit"}
_STANDARD_FRONTIER_STATUSES = ("queued", "retry", "revisit", "blocked", "suppressed")


def _serialize_reason_tags(reason_tags: tuple[str, ...]) -> str | None:
    return ",".join(reason_tags) if reason_tags else None


def _frontier_status_counts(items: list[object]) -> dict[str, int]:
    counts = {status: 0 for status in _STANDARD_FRONTIER_STATUSES}
    for item in items:
        status = str(getattr(item, "status", "unknown"))
        counts[status] = counts.get(status, 0) + 1
    return counts


def _is_active_frontier_item(item: object) -> bool:
    hints = getattr(item, "hints", None)
    return (
        getattr(item, "status", None) in _ACTIVE_FRONTIER_STATUSES
        and bool(getattr(item, "eligible_by_domain", False))
        and getattr(hints, "suppression_hint", None) is None
    )


@router.get("")
def list_frontier(db: Session = Depends(db_session)) -> dict[str, list]:
    items = service.frontier_runner.project_frontier(db, limit=500, include_suppressed=False)
    return {
        "items": [
            {
                "id": item.frontier_id,
                "url_id": item.url.id,
                "status": item.status,
                "state": item.url.state,
                "suggested_priority": item.hints.priority_hint,
                "reason": _serialize_reason_tags(item.hints.reason_tags),
                "should_render": item.hints.should_render_hint,
                "suppression_hint": item.hints.suppression_hint,
                "consecutive_failures": item.url.consecutive_failures,
                "topic_hit_score": item.topic_hit_score,
                "topic_uncertainty_score": item.topic_uncertainty_score,
            }
            for item in items
        ]
    }


@router.get("/summary")
def frontier_summary(db: Session = Depends(db_session)) -> dict[str, object]:
    items = service.frontier_runner.project_frontier(db, limit=500, include_suppressed=True)
    status_counts = _frontier_status_counts(items)
    return {
        "total_count": len(items),
        "eligible_count": sum(1 for item in items if _is_active_frontier_item(item)),
        "blocked_count": status_counts.get("blocked", 0),
        "suppressed_count": status_counts.get("suppressed", 0),
        "status_counts": status_counts,
    }


@router.get("/next-decision")
def next_frontier_decision(db: Session = Depends(db_session)) -> dict[str, object]:
    return service.frontier_runner.next_decision(db)


@router.get("/runtime-queue")
def runtime_frontier_queue() -> dict[str, object]:
    return service.frontier_runner.runtime_frontier_queue_status()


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
    include_suppressed: bool = True,
) -> dict[str, object]:
    try:
        return service.frontier_runner.project_frontier_page(
            db,
            after_url_id=after_url_id,
            limit=limit,
            include_suppressed=include_suppressed,
        )
    except ValueError as exc:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="invalid_frontier_page_request",
            next_action="fix_request",
            exc=exc,
        )


@router.get("/{frontier_id}/diagnose")
def diagnose_frontier(frontier_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    item = service.frontier_runner.get_frontier_item(db, frontier_id)
    if item is None:
        raise_http_failure(404, error_kind="not_found", reason="frontier_item_not_found", next_action="fix_request")
    return {
        "frontier_id": item.frontier_id,
        "url": item.url.original_url,
        "status": item.status,
        "state": item.url.state,
        "eligible_by_domain": item.eligible_by_domain,
        "domain": {
            "apex_hostname": item.apex_domain.apex_hostname,
            "success_count": item.apex_domain.success_count,
            "failure_count": item.apex_domain.failure_count,
            "crawl_count": item.apex_domain.crawl_count,
        },
        "full_domain": {"id": item.full_domain.id, "subdomain": item.full_domain.subdomain},
        "item": {
            "suggested_priority": item.hints.priority_hint,
            "reason": _serialize_reason_tags(item.hints.reason_tags),
            "should_render": item.hints.should_render_hint,
            "suppression_hint": item.hints.suppression_hint,
            "consecutive_failures": item.url.consecutive_failures,
            "topic_hit_score": item.topic_hit_score,
            "topic_uncertainty_score": item.topic_uncertainty_score,
        },
    }


@router.post("/run-next")
def run_next_frontier(payload: dict[str, object] | None = Body(default=None), db: Session = Depends(db_session)) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    result = service.run_next_frontier(db, proxy_url=_optional_proxy_url(body.get("proxy_url")))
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


def _frontier_url_or_404(db: Session, frontier_id: int) -> Url:
    item = db.query(Url).filter(Url.id == frontier_id, Url.is_deleted.is_(False)).one_or_none()
    if item is None:
        raise_http_failure(404, error_kind="not_found", reason="frontier_item_not_found", next_action="fix_request")
    return item


def _frontier_control_payload(item: Url) -> dict[str, object]:
    return {"frontier_id": item.id, "state": item.state, "suppression_reason": item.suppression_reason}


@router.post("/{frontier_id}/retry")
def retry_frontier(frontier_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    item = _frontier_url_or_404(db, frontier_id)
    item.last_attempted_at = None
    item.last_http_status = None
    item.last_error_kind = None
    item.consecutive_failures = 0
    item.state = "queued"
    item.suppression_reason = None
    db.commit()
    projected = service.frontier_runner.get_frontier_item(db, frontier_id)
    return {"frontier_id": item.id, "status": projected.status if projected is not None else "queued"}


@router.post("/{frontier_id}/revisit")
def revisit_frontier(frontier_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    item = _frontier_url_or_404(db, frontier_id)
    item.state = "queued"
    item.suppression_reason = None
    item.last_attempted_at = None
    db.commit()
    return _frontier_control_payload(item)


@router.post("/{frontier_id}/retire")
def retire_frontier(frontier_id: int, payload: dict[str, object] | None = Body(default=None), db: Session = Depends(db_session)) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    item = _frontier_url_or_404(db, frontier_id)
    item.state = "retired"
    item.suppression_reason = str(body.get("reason") or "operator-retired")
    db.commit()
    return _frontier_control_payload(item)


@router.post("/{frontier_id}/suppress")
def suppress_frontier(frontier_id: int, payload: dict[str, object] | None = Body(default=None), db: Session = Depends(db_session)) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    item = _frontier_url_or_404(db, frontier_id)
    item.state = "suppressed"
    item.suppression_reason = str(body.get("reason") or "operator-suppressed")
    db.commit()
    return _frontier_control_payload(item)
