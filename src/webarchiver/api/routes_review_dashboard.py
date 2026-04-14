from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.db.models import CrawlerScript
from webarchiver.router_admin import get_router_map, relative_script_path
from webarchiver.script_helpers import get_script_trial_summary

router = APIRouter(prefix="/api/review-dashboard", tags=["review-dashboard"])


@router.get("/{script_id}")
def review_dashboard(script_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise HTTPException(status_code=404, detail="script not found")
    router_map = get_router_map()
    rel = relative_script_path(script.script_path)
    mapped_domains = [domain for domain, target in router_map.items() if target == rel]
    source = Path(script.script_path).read_text(encoding='utf-8') if Path(script.script_path).exists() else None
    logic_summary = {
        "thread_bias": bool(source and ('/thread/' in source or '/topic/' in source)),
        "article_bias": bool(source and ('/post/' in source or '/article/' in source)),
        "tag_bias": bool(source and '/tag/' in source),
        "archive_bias": bool(source and '/archive/' in source),
    }
    trial_summary = get_script_trial_summary(db, script_id)
    return {
        "script": {
            "id": script.id,
            "script_path": script.script_path,
            "status": script.status.value,
            "is_active": script.is_active,
            "reviewed_at": script.reviewed_at.isoformat() if script.reviewed_at else None,
            "review_note": script.review_note,
        },
        "router": {
            "mapped_domains": mapped_domains,
            "mapped_domain_count": len(mapped_domains),
        },
        "logic_summary": logic_summary,
        "trial_summary": trial_summary,
        "review_surface": {
            "has_source_file": bool(source),
            "has_specialized_bias": any(logic_summary.values()),
            "ready_for_review": trial_summary["successful_validated_trials"] > 0,
            "ready_for_ddl_enable": trial_summary["can_enable_real_ddl"],
        },
    }
