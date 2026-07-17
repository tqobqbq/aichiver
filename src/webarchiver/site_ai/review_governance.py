from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.application.crawl_plans import pause_plans_with_publication_barrier
from webarchiver.application.failure_payloads import failure_payload
from webarchiver.db.models import ApexDomain, SiteAiPackage
from webarchiver.route_packages.lifecycle import finalize_package, freeze_package
from webarchiver.site_ai.gitops import snapshot_candidate_package
from webarchiver.site_ai.records import clear_staging_records
from webarchiver.site_ai.review_assets import append_review_event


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
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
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
            "created_at": datetime.now(UTC).isoformat(),
        },
    )
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
    if apex is not None:
        apex.status = "paused"
    if package.script_id is not None:
        pause_plans_with_publication_barrier(
            db,
            route_script_id=int(package.script_id),
            package_dir=Path(package.package_path),
        )
    append_review_event(package.package_path, event="human_instruction", payload=package.failure_summary_json)
    db.flush()
    return package


def record_production_review_decision(
    db: Session,
    *,
    package_id: int,
    decision: str,
    reviewer: str | None = None,
    note: str | None = None,
) -> SiteAiPackage:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    normalized = decision.strip().lower()
    if normalized not in {"continue", "finalize", "freeze_and_rewrite", "request_human_review", "update_notes"}:
        raise ValueError("invalid production review decision")
    if normalized == "finalize" and (package.review_checkpoint_json or {}).get("action") != "human_finalize_due":
        raise ValueError("finalize requires a completed LLM production review")
    payload = {
        "profile": "site-ai-production-review-decision-v1",
        "decision": normalized,
        "reviewer": reviewer,
        "note": note,
        "raw_html_included": False,
        "created_at": datetime.now(UTC).isoformat(),
    }
    append_review_event(package.package_path, event="production_review", payload=payload)
    if normalized in {"freeze_and_rewrite", "request_human_review"}:
        freeze_package(package)
        apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
        if apex is not None:
            apex.status = "paused"
        if package.script_id is not None:
            pause_plans_with_publication_barrier(
                db,
                route_script_id=int(package.script_id),
                package_dir=Path(package.package_path),
            )
        payload["git_review_snapshot"] = snapshot_candidate_package(
            package_path=package.package_path,
            apex_hostname=package.apex_hostname,
            package_id=package.id,
        )
    elif package.status in {"approved", "finalized"}:
        if normalized == "finalize":
            finalize_package(package)
            payload["action"] = "finalized"
        elif normalized == "continue":
            payload["action"] = "human_review_continue"
        git_review = snapshot_candidate_package(
            package_path=package.package_path,
            apex_hostname=package.apex_hostname,
            package_id=package.id,
            message=f"Record site AI production review for {package.apex_hostname} #{package.id}",
        )
        payload["git_review_snapshot"] = git_review
        if git_review.get("commit"):
            package.approved_git_commit = _git_commit(git_review)
        else:
            payload["action"] = "review_git_commit_unavailable"
    package.review_checkpoint_json = payload
    db.flush()
    return package


def _git_commit(payload: dict[str, object]) -> str | None:
    value = payload.get("approved_commit") or payload.get("commit")
    return str(value) if isinstance(value, str) and value else None


__all__ = ["record_human_instruction", "record_production_review_decision"]
