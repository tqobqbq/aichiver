from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.db.models import ApexDomain, CrawlFrontier, CrawlerScript, GetCapture, PostCapture, ScriptTrial

router = APIRouter(prefix="/api/overview", tags=["overview"])


@router.get("")
def system_overview(db: Session = Depends(db_session)) -> dict[str, object]:
    recent_scripts = db.query(CrawlerScript).order_by(CrawlerScript.id.desc()).limit(10).all()
    recent_domains = db.query(ApexDomain).order_by(ApexDomain.id.desc()).limit(10).all()
    recent_frontier = db.query(CrawlFrontier).order_by(CrawlFrontier.id.desc()).limit(10).all()
    recent_trials = db.query(ScriptTrial).order_by(ScriptTrial.id.desc()).limit(10).all()
    return {
        "counts": {
            "scripts": db.query(CrawlerScript).count(),
            "apex_domains": db.query(ApexDomain).count(),
            "frontier_items": db.query(CrawlFrontier).count(),
            "get_captures": db.query(GetCapture).count(),
            "post_captures": db.query(PostCapture).count(),
        },
        "recent": {
            "scripts": [
                {
                    "id": row.id,
                    "script_path": row.script_path,
                    "status": row.status.value,
                    "is_active": row.is_active,
                }
                for row in recent_scripts
            ],
            "domains": [
                {
                    "id": row.id,
                    "apex_hostname": row.apex_hostname,
                    "success_count": row.success_count,
                    "failure_count": row.failure_count,
                    "cooldown_until": row.cooldown_until.isoformat() if row.cooldown_until else None,
                }
                for row in recent_domains
            ],
            "frontier": [
                {
                    "id": row.id,
                    "url_id": row.url_id,
                    "status": row.status.value,
                    "attempt_count": row.attempt_count,
                    "reason": row.reason,
                }
                for row in recent_frontier
            ],
            "trials": [
                {
                    "id": row.id,
                    "script_id": row.script_id,
                    "capture_kind": row.capture_kind,
                    "success": row.success,
                    "self_validation_passed": row.self_validation_passed,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                }
                for row in recent_trials
            ],
        },
    }
