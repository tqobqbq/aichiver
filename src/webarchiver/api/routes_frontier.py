from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.db.models import FrontierDecisionAudit, FrontierLease, TopicFrontierState, Url
from webarchiver.domain_stats import current_budget_score

router = APIRouter(prefix="/api/frontier", tags=["frontier"])
service = archive_service
_ACTIVE_FRONTIER_STATUSES = {"queued", "retry", "revisit"}
_STANDARD_FRONTIER_STATUSES = ("queued", "retry", "revisit", "blocked", "suppressed")


def _serialize_reason_tags(reason_tags: tuple[str, ...]) -> str | None:
    if not reason_tags:
        return None
    return ",".join(reason_tags)


def _isoformat_or_none(value: object) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else None


def _frontier_state_fields(item: object) -> dict[str, object]:
    state = getattr(item, "frontier_state", None)
    return {
        "retry_after": _isoformat_or_none(getattr(state, "retry_after", None)),
        "revisit_after": _isoformat_or_none(getattr(state, "revisit_after", None)),
        "last_selected_at": _isoformat_or_none(getattr(state, "last_selected_at", None)),
        "selected_count": getattr(state, "selected_count", 0) if state is not None else 0,
        "success_count": getattr(state, "success_count", 0) if state is not None else 0,
        "failure_count": getattr(state, "failure_count", 0) if state is not None else 0,
    }


def _frontier_status_counts(items: list[object]) -> dict[str, int]:
    counts = {status: 0 for status in _STANDARD_FRONTIER_STATUSES}
    for item in items:
        status = str(getattr(item, "status", "unknown"))
        counts[status] = counts.get(status, 0) + 1
    return counts


def _is_active_frontier_item(item: object) -> bool:
    hints = getattr(item, "hints", None)
    suppression_hint = getattr(hints, "suppression_hint", None)
    return (
        getattr(item, "status", None) in _ACTIVE_FRONTIER_STATUSES
        and bool(getattr(item, "eligible_by_domain", False))
        and suppression_hint is None
    )


def _is_quota_blocked_frontier_item(item: object) -> bool:
    hints = getattr(item, "hints", None)
    reason_tags = tuple(getattr(hints, "reason_tags", ()) or ())
    return getattr(hints, "suppression_hint", None) == "domain-quota-window" or "domain-quota-window" in reason_tags


def _earliest_next_eligible_at(items: list[object]) -> str | None:
    next_times = [item.next_eligible_at for item in items if getattr(item, "next_eligible_at", None) is not None]
    if not next_times:
        return None
    return min(next_times).isoformat()


@router.get("")
def list_frontier(db: Session = Depends(db_session)) -> dict[str, list]:
    items = service.frontier_runner.project_frontier(db, limit=500, include_suppressed=False)
    return {
        "items": [
            {
                "id": item.frontier_id,
                "url_id": item.url.id,
                "status": item.status,
                "depth": 0,
                "suggested_priority": item.hints.priority_hint,
                "reason": _serialize_reason_tags(item.hints.reason_tags),
                "should_render": item.hints.should_render_hint,
                "suppression_hint": item.hints.suppression_hint,
                "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at else None,
                "attempt_count": item.attempt_count,
                "topic_hit_score": getattr(item, "topic_hit_score", 0),
                "topic_uncertainty_score": getattr(item, "topic_uncertainty_score", 100),
                "topic_breakdown": getattr(item, "topic_breakdown", None) or {},
                **_frontier_state_fields(item),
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
        "quota_blocked_count": sum(1 for item in items if _is_quota_blocked_frontier_item(item)),
        "next_eligible_at": _earliest_next_eligible_at(items),
        "status_counts": status_counts,
    }


@router.get("/next-decision")
def next_frontier_decision(db: Session = Depends(db_session)) -> dict[str, object]:
    return service.frontier_runner.next_decision(db)


def _serialize_frontier_decision_audit(row: FrontierDecisionAudit) -> dict[str, object]:
    return {
        "id": row.id,
        "decision_kind": row.decision_kind,
        "status": row.status,
        "reason": row.reason,
        "selected_url_id": row.selected_url_id,
        "selected_url": row.selected_url,
        "selected_status": row.selected_status,
        "decision": row.decision_json,
        "counts": row.counts_json,
        "result": row.result_json,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/decision-audits")
def frontier_decision_audits(db: Session = Depends(db_session)) -> dict[str, list[dict[str, object]]]:
    rows = db.query(FrontierDecisionAudit).order_by(FrontierDecisionAudit.id.desc()).limit(50).all()
    return {"items": [_serialize_frontier_decision_audit(row) for row in rows]}


def _serialize_frontier_lease(row: FrontierLease) -> dict[str, object]:
    return {
        "id": row.id,
        "url_id": row.url_id,
        "url": row.url,
        "lease_token": row.lease_token,
        "status": row.status,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "result": row.result_json,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/leases")
def frontier_leases(db: Session = Depends(db_session)) -> dict[str, list[dict[str, object]]]:
    rows = db.query(FrontierLease).order_by(FrontierLease.id.desc()).limit(50).all()
    return {"items": [_serialize_frontier_lease(row) for row in rows]}


@router.post("/leases/expire-stale")
def expire_stale_frontier_leases(db: Session = Depends(db_session)) -> dict[str, object]:
    rows = service.frontier_runner.expire_stale_leases(db)
    return {
        "expired_count": len(rows),
        "items": [_serialize_frontier_lease(row) for row in rows],
    }


@router.get("/{frontier_id}/diagnose")
def diagnose_frontier(frontier_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    item = service.frontier_runner.get_frontier_item(db, frontier_id)
    if item is None:
        raise HTTPException(status_code=404, detail="frontier item not found")

    return {
        "frontier_id": item.frontier_id,
        "url": item.url.original_url,
        "status": item.status,
        "eligible_by_time": True,
        "eligible_by_domain": item.eligible_by_domain,
        "budget_score": current_budget_score(item.apex_domain),
        "domain": {
            "apex_hostname": item.apex_domain.apex_hostname,
            "success_count": item.apex_domain.success_count,
            "failure_count": item.apex_domain.failure_count,
            "crawl_count": item.apex_domain.crawl_count,
            "cooldown_until": item.apex_domain.cooldown_until.isoformat() if item.apex_domain.cooldown_until else None,
        },
        "full_domain": {
            "id": item.full_domain.id,
            "subdomain": item.full_domain.subdomain,
        },
        "item": {
            "suggested_priority": item.hints.priority_hint,
            "reason": _serialize_reason_tags(item.hints.reason_tags),
            "should_render": item.hints.should_render_hint,
            "suppression_hint": item.hints.suppression_hint,
            "attempt_count": item.attempt_count,
            "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at else None,
            "source_capture_kind": None,
            "source_capture_id": None,
            "topic_hit_score": getattr(item, "topic_hit_score", 0),
            "topic_uncertainty_score": getattr(item, "topic_uncertainty_score", 100),
            "topic_breakdown": getattr(item, "topic_breakdown", None) or {},
            **_frontier_state_fields(item),
        },
        "source_capture": {
            "script_id": None,
            "script_path": None,
            "final_url": None,
        },
    }


@router.post("/run-next")
def run_next_frontier(payload: dict[str, object] | None = Body(default=None), db: Session = Depends(db_session)) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    proxy_id = body.get("proxy_id")
    try:
        parsed_proxy_id = int(proxy_id) if proxy_id not in (None, "", "none") else None
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="proxy_id must be an integer") from exc
    try:
        if parsed_proxy_id is None:
            result = service.run_next_frontier(db)
        else:
            result = service.run_next_frontier(db, proxy_id=parsed_proxy_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="no eligible frontier item")
    return result


@router.post("/{frontier_id}/retry")
def retry_frontier(frontier_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    item = db.query(Url).filter(Url.id == frontier_id, Url.is_deleted.is_(False)).one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="frontier item not found")
    item.last_attempted_at = None
    item.last_http_status = None
    item.last_error_kind = None
    item.consecutive_failures = 0
    frontier_state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == frontier_id).one_or_none()
    if isinstance(frontier_state, TopicFrontierState):
        frontier_state.crawl_status = "queued"
        frontier_state.suppression_reason = None
        frontier_state.retry_after = None
        frontier_state.revisit_after = None
    db.commit()
    projected = service.frontier_runner.get_frontier_item(db, frontier_id)
    return {
        "frontier_id": item.id,
        "status": projected.status if projected is not None else "queued",
    }
