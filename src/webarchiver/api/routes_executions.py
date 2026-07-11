from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.db.models import GetCapture, GetUrl, PostCapture, ScriptTrial

router = APIRouter(prefix="/api/executions", tags=["executions"])
service = archive_service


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
    rows = (
        db.query(GetUrl)
        .filter(GetUrl.is_deleted.is_(False), GetUrl.last_attempted_at.is_not(None))
        .order_by(GetUrl.last_attempted_at.desc())
        .limit(50)
        .all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "url_id": row.id,
                "url": row.original_url,
                "last_attempted_at": row.last_attempted_at.isoformat() if row.last_attempted_at else None,
                "last_error_kind": row.last_error_kind,
                "last_capture_id": row.last_capture_id,
                "consecutive_failures": row.consecutive_failures,
                "suppression_reason": row.suppression_reason,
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
