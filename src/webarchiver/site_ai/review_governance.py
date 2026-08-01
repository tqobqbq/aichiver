from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.application.crawl_plans import pause_plans_with_publication_barrier
from webarchiver.application.failure_payloads import failure_payload
from webarchiver.db.models import SiteAiPackage
from webarchiver.route_packages.lifecycle import finalize_package, freeze_package
from webarchiver.site_ai.audit_settlement import ReviewGitSnapshot, schedule_review_event
from webarchiver.site_ai.governance_locks import (
    lock_current_package_trial_governance,
    lock_production_package_governance,
)
from webarchiver.site_ai.records import clear_staging_records
from webarchiver.time import unix_seconds


def record_human_instruction(
    db: Session,
    *,
    package_id: int,
    instruction: str,
    reviewer: str | None = None,
) -> SiteAiPackage:
    text = instruction.strip()
    if not text:
        raise ValueError("instruction is required")
    now = datetime.now(UTC)
    apex, package, trial = lock_current_package_trial_governance(
        db,
        package_id=package_id,
    )
    prior_status = package.status
    clear_staging_records(db, package=package)
    freeze_package(package)
    package.consecutive_successes = 0
    package.review_note = text
    package.failure_summary_json = failure_payload(
        status="failed",
        error_kind="conflict",
        reason="human_rewrite_requested",
        next_action="regenerate_package",
        extras={
            "profile": "site-ai-human-rewrite-instruction-v1",
            "action": "freeze_apex_and_request_llm_rewrite",
            "instruction": text[:1000],
            "reviewer": reviewer,
            "raw_html_included": False,
            "created_at": unix_seconds(now),
        },
    )
    if prior_status in {"staging", "candidate"}:
        trial.status = "failed"
        trial.consecutive_successes = 0
        trial.acceptance_status = "needs_review"
        trial.acceptance_reason = "human_rewrite_requested"
        trial.review_note = text
        trial.rejected_at = now
    apex.status = "paused"
    if package.script_id is not None:
        pause_plans_with_publication_barrier(
            db,
            route_script_id=int(package.script_id),
            package_dir=Path(package.package_path),
        )
    db.flush()
    schedule_review_event(
        db,
        package.package_path,
        event_name="human_instruction",
        payload=package.failure_summary_json,
    )
    return package


def record_production_review_decision(
    db: Session,
    *,
    package_id: int,
    decision: str,
    reviewer: str | None = None,
    note: str | None = None,
) -> SiteAiPackage:
    normalized = decision.strip().lower()
    if normalized not in {"continue", "finalize", "freeze_and_rewrite", "request_human_review", "update_notes"}:
        raise ValueError("invalid production review decision")
    apex, package = lock_production_package_governance(
        db,
        package_id=package_id,
    )
    if normalized == "finalize" and (package.review_checkpoint_json or {}).get("action") != "human_finalize_due":
        raise ValueError("finalize requires a completed LLM production review")
    payload = {
        "profile": "site-ai-production-review-decision-v1",
        "decision": normalized,
        "reviewer": reviewer,
        "note": note,
        "raw_html_included": False,
        "created_at": unix_seconds(datetime.now(UTC)),
    }
    if normalized in {"freeze_and_rewrite", "request_human_review"}:
        freeze_package(package)
        apex.status = "paused"
        if package.script_id is not None:
            pause_plans_with_publication_barrier(
                db,
                route_script_id=int(package.script_id),
                package_dir=Path(package.package_path),
            )
    elif package.status in {"approved", "finalized"}:
        if normalized == "finalize":
            finalize_package(package)
            payload["action"] = "finalized"
        elif normalized == "continue":
            payload["action"] = "human_review_continue"
    package.review_checkpoint_json = payload
    db.flush()
    schedule_review_event(
        db,
        package.package_path,
        event_name="production_review",
        payload=payload,
        git_snapshot=ReviewGitSnapshot(
            apex_hostname=package.apex_hostname,
            package_id=int(package.id),
            message=f"Record site AI production review for {package.apex_hostname} #{package.id}",
        ),
    )
    return package


__all__ = ["record_human_instruction", "record_production_review_decision"]
