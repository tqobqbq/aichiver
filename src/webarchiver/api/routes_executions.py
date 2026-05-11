from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.db.models import GetCapture, PostCapture, ScriptTrial

router = APIRouter(prefix="/api/executions", tags=["executions"])
service = archive_service


def _serialize_reason_tags(reason_tags: tuple[str, ...]) -> str | None:
    if not reason_tags:
        return None
    return ",".join(reason_tags)


@router.get("/recent")
def recent_executions(db: Session = Depends(db_session)) -> dict[str, object]:
    get_rows = db.query(GetCapture).order_by(GetCapture.id.desc()).limit(20).all()
    post_rows = db.query(PostCapture).order_by(PostCapture.id.desc()).limit(20).all()
    trial_rows = db.query(ScriptTrial).order_by(ScriptTrial.id.desc()).limit(20).all()
    return {
        "captures": {
            "get": [
                {
                    "id": row.id,
                    "final_url": row.final_url,
                    "status": row.status.value,
                    "script_id": row.script_id,
                    "captured_at": row.finished_at.isoformat() if row.finished_at else None,
                }
                for row in get_rows
            ],
            "post": [
                {
                    "id": row.id,
                    "final_url": row.final_url,
                    "status": row.status.value,
                    "script_id": row.script_id,
                    "captured_at": row.finished_at.isoformat() if row.finished_at else None,
                }
                for row in post_rows
            ],
        },
        "trials": [
            {
                "id": row.id,
                "script_id": row.script_id,
                "capture_kind": row.capture_kind,
                "capture_id": row.capture_id,
                "success": row.success,
                "self_validation_passed": row.self_validation_passed,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in trial_rows
        ],
    }


@router.get("/frontier-trace")
def frontier_trace(db: Session = Depends(db_session)) -> dict[str, list]:
    rows = service.frontier_runner.project_frontier(db, limit=50, include_suppressed=True)
    return {
        "items": [
            {
                "id": row.frontier_id,
                "url_id": row.url.id,
                "source_capture_kind": None,
                "source_capture_id": None,
                "status": row.status,
                "attempt_count": row.attempt_count,
                "reason": _serialize_reason_tags(row.hints.reason_tags),
                "next_eligible_at": row.next_eligible_at.isoformat() if row.next_eligible_at else None,
            }
            for row in rows
        ]
    }


@router.get("/trace/{capture_kind}/{capture_id}")
def execution_trace(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    if capture_kind == "get":
        capture = db.query(GetCapture).filter(GetCapture.id == capture_id).one_or_none()
    else:
        capture = db.query(PostCapture).filter(PostCapture.id == capture_id).one_or_none()
    return {
        "capture": {
            "id": capture.id if capture else None,
            "kind": capture_kind,
            "script_id": capture.script_id if capture else None,
            "final_url": capture.final_url if capture else None,
            "http_status": capture.http_status if capture else None,
        },
        "frontier_children": [],
    }
