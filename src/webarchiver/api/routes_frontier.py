from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.db.models import Url
from webarchiver.domain_stats import current_budget_score

router = APIRouter(prefix="/api/frontier", tags=["frontier"])
service = archive_service


def _serialize_reason_tags(reason_tags: tuple[str, ...]) -> str | None:
    if not reason_tags:
        return None
    return ",".join(reason_tags)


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
            }
            for item in items
        ]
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
        },
        "source_capture": {
            "script_id": None,
            "script_path": None,
            "final_url": None,
        },
    }


@router.post("/run-next")
def run_next_frontier(db: Session = Depends(db_session)) -> dict[str, object]:
    result = service.run_next_frontier(db)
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
    db.commit()
    projected = service.frontier_runner.get_frontier_item(db, frontier_id)
    return {
        "frontier_id": item.id,
        "status": projected.status if projected is not None else "queued",
    }
