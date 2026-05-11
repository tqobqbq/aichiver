from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from webarchiver.codebooks import content_type_codes, request_method_codes, scheme_codes
from webarchiver.db.enums import DdlMode, ScriptStatus
from webarchiver.db.models import CrawlerScript, ScriptTrial


class ScriptHelperError(RuntimeError):
    pass


TRIAL_SUCCESS_THRESHOLD = 10


def get_or_create_scheme_code(db: Session, value: str) -> int:
    return scheme_codes.get_or_create(value)


def get_or_create_method_code(db: Session, value: str) -> int:
    return request_method_codes.get_or_create(value)


def get_or_create_content_type_code(db: Session, value: str) -> int:
    return content_type_codes.get_or_create(value)


def record_script_trial(
    db: Session,
    *,
    script_id: int,
    capture_kind: str,
    capture_id: int | None,
    success: bool,
    self_validation_passed: bool,
    validation_report_json: dict | None,
    ddl_mode: DdlMode = DdlMode.SIMULATE,
) -> ScriptTrial:
    row = ScriptTrial(
        script_id=script_id,
        capture_kind=capture_kind,
        capture_id=capture_id,
        ddl_mode=ddl_mode,
        success=success,
        self_validation_passed=self_validation_passed,
        validation_report_json=validation_report_json,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def count_successful_validated_trials(db: Session, script_id: int) -> int:
    return (
        db.query(func.count(ScriptTrial.id))
        .filter(
            ScriptTrial.script_id == script_id,
            ScriptTrial.success.is_(True),
            ScriptTrial.self_validation_passed.is_(True),
        )
        .scalar()
        or 0
    )


def recent_script_trials(db: Session, script_id: int, limit: int = 10) -> list[dict[str, object]]:
    rows = (
        db.query(ScriptTrial)
        .filter(ScriptTrial.script_id == script_id)
        .order_by(desc(ScriptTrial.id))
        .limit(limit)
        .all()
    )
    return [
        {
            "id": row.id,
            "capture_kind": row.capture_kind,
            "capture_id": row.capture_id,
            "ddl_mode": row.ddl_mode.value,
            "success": row.success,
            "self_validation_passed": row.self_validation_passed,
            "validation_report_json": row.validation_report_json,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]


def meets_trial_gate(*, successful_validated_trials: int, reviewed_at: datetime | None) -> bool:
    return successful_validated_trials >= TRIAL_SUCCESS_THRESHOLD and reviewed_at is not None


def can_enable_real_ddl(db: Session, script_id: int) -> bool:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise ScriptHelperError(f"Unknown script: {script_id}")
    successful_trials = count_successful_validated_trials(db, script_id)
    return meets_trial_gate(
        successful_validated_trials=successful_trials,
        reviewed_at=script.reviewed_at,
    )


def get_script_trial_summary(db: Session, script_id: int) -> dict[str, object]:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise ScriptHelperError(f"Unknown script: {script_id}")
    successful_trials = count_successful_validated_trials(db, script_id)
    return {
        "script_id": script.id,
        "script_path": script.script_path,
        "status": script.status.value,
        "reviewed_at": script.reviewed_at.isoformat() if script.reviewed_at else None,
        "review_note": script.review_note,
        "successful_validated_trials": successful_trials,
        "trial_success_threshold": TRIAL_SUCCESS_THRESHOLD,
        "can_enable_real_ddl": can_enable_real_ddl(db, script_id),
        "recent_trials": recent_script_trials(db, script_id),
    }


def review_script(db: Session, script_id: int, review_note: str | None, activate: bool) -> dict[str, object]:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise ScriptHelperError(f"Unknown script: {script_id}")
    script.reviewed_at = datetime.now(UTC)
    script.review_note = review_note
    script.status = ScriptStatus.ACTIVE if activate else ScriptStatus.VALIDATED
    db.commit()
    return get_script_trial_summary(db, script_id)
