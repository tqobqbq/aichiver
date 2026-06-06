from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.db.models import (
    ApexDomain,
    CrawlerScript,
    GetCapture,
    PostCapture,
    ScriptTrial,
)

router = APIRouter(prefix="/api/overview", tags=["overview"])
service = archive_service

_SCRIPT_STATUSES = ("trial", "validated", "active")


def _serialize_reason_tags(reason_tags: tuple[str, ...]) -> str | None:
    if not reason_tags:
        return None
    return ",".join(reason_tags)


def _isoformat(value: object) -> str | None:
    return value.isoformat() if value else None


def _status_value(value: object) -> str:
    return getattr(value, "value", value)


def _status_counts(rows: list[object], statuses: tuple[str, ...]) -> dict[str, int]:
    counts = {status: 0 for status in statuses}
    for row in rows:
        status = _status_value(row.status)
        if status in counts:
            counts[status] += 1
    return counts


def _script_status_counts(rows: list[object]) -> dict[str, int]:
    return _status_counts(rows, _SCRIPT_STATUSES)


@router.get("")
def system_overview(db: Session = Depends(db_session)) -> dict[str, object]:
    all_scripts = db.query(CrawlerScript).all()
    recent_scripts = db.query(CrawlerScript).order_by(CrawlerScript.id.desc()).limit(10).all()
    recent_domains = db.query(ApexDomain).order_by(ApexDomain.id.desc()).limit(10).all()
    recent_frontier = service.frontier_runner.project_frontier(db, limit=10, include_suppressed=False)
    recent_trials = db.query(ScriptTrial).order_by(ScriptTrial.id.desc()).limit(10).all()
    governance = {
        "active_script_count": sum(1 for row in all_scripts if row.is_active),
        "status_counts": _script_status_counts(all_scripts),
    }
    return {
        "counts": {
            "scripts": db.query(CrawlerScript).count(),
            "apex_domains": db.query(ApexDomain).count(),
            "frontier_items": len(recent_frontier),
            "get_captures": db.query(GetCapture).count(),
            "post_captures": db.query(PostCapture).count(),
        },
        "recent": {
            "scripts": [
                {
                    "id": row.id,
                    "script_path": row.script_path,
                    "status": _status_value(row.status),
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
                }
                for row in recent_domains
            ],
            "frontier": [
                {
                    "id": row.frontier_id,
                    "url_id": row.url.id,
                    "status": row.status,
                    "attempt_count": row.attempt_count,
                    "reason": _serialize_reason_tags(row.hints.reason_tags),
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
                    "created_at": _isoformat(row.created_at),
                }
                for row in recent_trials
            ],
        },
        "governance": governance,
    }
