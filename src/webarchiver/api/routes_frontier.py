from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.db.enums import FrontierStatus
from webarchiver.db.models import ApexDomain, CrawlFrontier, CrawlerScript, FullDomain, GetCapture, PostCapture, Url
from webarchiver.domain_stats import current_budget_score
from webarchiver.service import ArchiveService

router = APIRouter(prefix="/api/frontier", tags=["frontier"])
service = ArchiveService()


@router.get("")
def list_frontier(db: Session = Depends(db_session)) -> dict[str, list]:
    items = (
        db.query(CrawlFrontier)
        .filter(CrawlFrontier.is_deleted.is_(False))
        .order_by(CrawlFrontier.id.asc())
        .limit(500)
        .all()
    )
    return {
        "items": [
            {
                "id": item.id,
                "url_id": item.url_id,
                "status": item.status.value,
                "depth": item.depth,
                "suggested_priority": item.suggested_priority,
                "reason": item.reason,
                "should_render": item.should_render,
                "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at else None,
                "attempt_count": item.attempt_count,
            }
            for item in items
        ]
    }


@router.get("/{frontier_id}/diagnose")
def diagnose_frontier(frontier_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    now = datetime.now(UTC)
    row = (
        db.query(CrawlFrontier, Url, FullDomain, ApexDomain)
        .join(Url, Url.id == CrawlFrontier.url_id)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .filter(CrawlFrontier.id == frontier_id, CrawlFrontier.is_deleted.is_(False))
        .one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="frontier item not found")
    item, url_row, full_domain, apex_domain = row
    eligible_by_time = item.next_eligible_at is None or item.next_eligible_at <= now
    eligible_by_domain = apex_domain.cooldown_until is None or apex_domain.cooldown_until <= now

    source_capture = None
    if item.source_capture_kind == "get" and item.source_capture_id:
        source_capture = db.query(GetCapture).filter(GetCapture.id == item.source_capture_id).one_or_none()
    elif item.source_capture_kind == "post" and item.source_capture_id:
        source_capture = db.query(PostCapture).filter(PostCapture.id == item.source_capture_id).one_or_none()
    source_script = None
    if source_capture is not None:
        source_script = db.query(CrawlerScript).filter(CrawlerScript.id == source_capture.script_id).one_or_none()

    return {
        "frontier_id": item.id,
        "url": url_row.original_url,
        "status": item.status.value,
        "eligible_by_time": eligible_by_time,
        "eligible_by_domain": eligible_by_domain,
        "budget_score": current_budget_score(apex_domain),
        "domain": {
            "apex_hostname": apex_domain.apex_hostname,
            "success_count": apex_domain.success_count,
            "failure_count": apex_domain.failure_count,
            "crawl_count": apex_domain.crawl_count,
            "cooldown_until": apex_domain.cooldown_until.isoformat() if apex_domain.cooldown_until else None,
        },
        "full_domain": {
            "id": full_domain.id,
            "subdomain": full_domain.subdomain,
        },
        "item": {
            "suggested_priority": item.suggested_priority,
            "reason": item.reason,
            "should_render": item.should_render,
            "attempt_count": item.attempt_count,
            "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at else None,
            "source_capture_kind": item.source_capture_kind,
            "source_capture_id": item.source_capture_id,
        },
        "source_capture": {
            "script_id": source_capture.script_id if source_capture else None,
            "script_path": source_script.script_path if source_script else None,
            "final_url": source_capture.final_url if source_capture else None,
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
    item = db.query(CrawlFrontier).filter(CrawlFrontier.id == frontier_id, CrawlFrontier.is_deleted.is_(False)).one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="frontier item not found")
    item.status = FrontierStatus.QUEUED
    item.next_eligible_at = None
    db.commit()
    return {"frontier_id": item.id, "status": item.status.value}
