from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from webarchiver.db.codebooks import content_type_codes, scheme_codes
from webarchiver.db.enums import DdlMode, ScriptStatus
from webarchiver.db.models import CrawlerScript, ScriptTrial, SiteAiPackage


class ScriptHelperError(RuntimeError):
    pass


TRIAL_SUCCESS_THRESHOLD = 10
SCRIPT_METADATA_FIELDS = (
    "extraction_schema",
    "capability_policy",
    "generated_spec_save_policy",
    "generated_spec_browser_action_plan",
    "generated_spec_field_quality_expectations",
)


def get_or_create_scheme_code(db: Session, value: str) -> int:
    return scheme_codes.get_or_create(db, value)


def get_or_create_content_type_code(db: Session, value: str) -> int:
    return content_type_codes.get_or_create(db, value)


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
    commit: bool = True,
) -> ScriptTrial:
    """Persist a trial, optionally joining the caller's transaction.

    Standalone callers retain the historical commit-on-record behavior. A
    capture pipeline passes ``commit=False`` so the trial and capture rows
    share one transaction or nested savepoint.
    """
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
    if commit:
        db.commit()
    else:
        db.flush()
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
    # plans.py is first executed only after package approval, so it cannot
    # accumulate independent capture trials before needing its cursor table.
    # Do not use the basename alone as an authorization signal: an unrelated
    # script named plans.py must still pass the normal trial gate.
    if (
        Path(script.script_path).name == "plans.py"
        and script.status == ScriptStatus.ACTIVE
        and bool(script.is_active)
        and script.reviewed_at is not None
        and _approved_package_declares_plan(db, script)
    ):
        return True
    successful_trials = count_successful_validated_trials(db, script_id)
    return meets_trial_gate(
        successful_validated_trials=successful_trials,
        reviewed_at=script.reviewed_at,
    )


def _approved_package_declares_plan(db: Session, script: CrawlerScript) -> bool:
    """Return whether an active plans.py belongs to an approved plan package.

    ``SiteAiPackage.script_id`` identifies the package's route folder, not the
    separate CrawlerScript row created for plans.py. The exact promoted
    package path plus its persisted manifest therefore form the binding.
    """

    script_path = Path(script.script_path).expanduser().resolve(strict=False)
    package_dir = script_path.parent
    try:
        route_script_id = int(package_dir.name)
    except ValueError:
        return False
    packages = (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.script_id == route_script_id,
            SiteAiPackage.package_path == str(package_dir),
            SiteAiPackage.status.in_(('approved', 'finalized')),
            SiteAiPackage.approved_at.is_not(None),
        )
        .all()
    )
    for package in packages:
        manifest = package.manifest_json if isinstance(package.manifest_json, dict) else {}
        plans = manifest.get('plans')
        if not isinstance(plans, list):
            continue
        for declaration in plans:
            if not isinstance(declaration, dict):
                continue
            entry = declaration.get('entry')
            if not isinstance(entry, str) or ':' not in entry:
                continue
            module_file, _separator, _function = entry.partition(':')
            candidate = (package_dir / module_file).resolve(strict=False)
            if candidate == script_path:
                return True
    return False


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
        "script_metadata": load_script_review_metadata(script.script_path),
    }


def load_script_review_metadata(script_path: str) -> dict[str, object]:
    try:
        tree = ast.parse(Path(script_path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return {}

    metadata: dict[str, object] = {}
    _collect_literal_metadata(tree.body, metadata)
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            _collect_literal_metadata(node.body, metadata)
    return metadata


def _collect_literal_metadata(nodes: list[ast.stmt], metadata: dict[str, object]) -> None:
    for node in nodes:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if not isinstance(target, ast.Name) or target.id not in SCRIPT_METADATA_FIELDS:
                continue
            try:
                value = ast.literal_eval(node.value)
            except (ValueError, TypeError):
                continue
            if isinstance(value, (dict, list)):
                metadata[target.id] = value


def review_script(db: Session, script_id: int, review_note: str | None, activate: bool) -> dict[str, object]:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise ScriptHelperError(f"Unknown script: {script_id}")
    script.reviewed_at = datetime.now(UTC)
    script.review_note = review_note
    script.status = ScriptStatus.ACTIVE if activate else ScriptStatus.VALIDATED
    db.commit()
    return get_script_trial_summary(db, script_id)
