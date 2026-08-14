from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.db.enums import CrawlPlanStatus
from webarchiver.db.models import CrawlPlan
from webarchiver.time import unix_seconds


router = APIRouter(prefix="/api/crawl-plans", tags=["crawl-plans"])


@router.get("")
def list_crawl_plans(
    after_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    query = db.query(CrawlPlan)
    if after_id is not None:
        query = query.filter(CrawlPlan.id > after_id)
    rows = query.order_by(CrawlPlan.id.asc()).limit(limit + 1).all()
    page = rows[:limit]
    return {
        "items": [_serialize(row) for row in page],
        "has_more": len(rows) > limit,
        "next_cursor": page[-1].id if len(rows) > limit and page else None,
    }


@router.post("/{plan_id}/status")
def update_crawl_plan_status(
    plan_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    row = db.get(CrawlPlan, plan_id)
    if row is None:
        raise HTTPException(status_code=404, detail="crawl plan not found")
    requested = str(payload.get("status") or "").strip().lower()
    if requested not in {
        CrawlPlanStatus.ACTIVE.value,
        CrawlPlanStatus.PAUSED.value,
    }:
        raise HTTPException(status_code=400, detail="status must be active or paused")
    row.status = CrawlPlanStatus(requested)
    db.commit()
    return _serialize(row)


def _serialize(row: CrawlPlan) -> dict[str, object]:
    return {
        "id": row.id,
        "apex_domain_id": row.apex_domain_id,
        "entrypoint": row.entrypoint,
        "interval_seconds": row.interval_seconds,
        "status": str(row.status),
        "next_run_at": unix_seconds(row.next_run_at),
        "last_run_at": unix_seconds(row.last_run_at),
        "consecutive_failures": row.consecutive_failures,
        "last_error": row.last_error,
    }
