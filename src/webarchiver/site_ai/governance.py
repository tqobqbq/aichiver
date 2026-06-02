from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage, SiteAiTrialRun
from webarchiver.site_ai.contracts import ExtractionContract, SiteAiPackageManifest
from webarchiver.site_ai.records import clear_staging_records, promote_staging_records

REQUIRED_CONSECUTIVE_SUCCESSES = 10
MAX_REWRITE_FAILURES = 5


def create_staging_package(
    db: Session,
    *,
    apex_domain_id: int,
    apex_hostname: str,
    script_id: int,
    package_dir: Path,
    manifest: SiteAiPackageManifest,
    contract: ExtractionContract,
    change_plan: dict[str, object],
) -> tuple[SiteAiPackage, SiteAiTrialRun]:
    staging_run_id = _new_staging_run_id()
    package = SiteAiPackage(
        apex_domain_id=apex_domain_id,
        apex_hostname=apex_hostname,
        script_id=script_id,
        package_path=str(package_dir),
        package_version=manifest.package_version,
        status="staging",
        staging_run_id=staging_run_id,
        manifest_json=manifest.model_dump(mode="json", exclude_none=True),
        contract_json=contract.model_dump(mode="json", exclude_none=True),
        change_plan_json=change_plan,
    )
    db.add(package)
    db.flush()
    trial = _create_trial_run(db, package=package)
    db.flush()
    return package, trial


def staging_package_for_apex(db: Session, apex_domain_id: int) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == apex_domain_id,
            SiteAiPackage.status == "staging",
        )
        .order_by(SiteAiPackage.id.desc())
        .first()
    )


def candidate_package_for_apex(db: Session, apex_domain_id: int) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == apex_domain_id,
            SiteAiPackage.status == "candidate",
        )
        .order_by(SiteAiPackage.id.desc())
        .first()
    )


def frozen_package_for_apex(db: Session, apex_domain_id: int) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == apex_domain_id,
            SiteAiPackage.status == "frozen",
        )
        .order_by(SiteAiPackage.id.desc())
        .first()
    )


def latest_trial_run(db: Session, package: SiteAiPackage) -> SiteAiTrialRun:
    trial = (
        db.query(SiteAiTrialRun)
        .filter(SiteAiTrialRun.site_package_id == package.id)
        .order_by(SiteAiTrialRun.id.desc())
        .first()
    )
    if trial is not None:
        return trial
    trial = _create_trial_run(db, package=package)
    db.flush()
    return trial


def package_for_script(db: Session, script_id: int) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(SiteAiPackage.script_id == script_id)
        .order_by(SiteAiPackage.id.desc())
        .first()
    )


def current_trial_run(db: Session, package: SiteAiPackage) -> SiteAiTrialRun:
    trial = (
        db.query(SiteAiTrialRun)
        .filter(
            SiteAiTrialRun.site_package_id == package.id,
            SiteAiTrialRun.status == "running",
        )
        .order_by(SiteAiTrialRun.id.desc())
        .first()
    )
    if trial is not None:
        return trial
    trial = _create_trial_run(db, package=package)
    db.flush()
    return trial


def record_trial_success(db: Session, *, package: SiteAiPackage, trial: SiteAiTrialRun) -> SiteAiTrialRun:
    trial.executed_url_count += 1
    trial.successful_url_count += 1
    trial.consecutive_successes += 1
    package.consecutive_successes = trial.consecutive_successes
    required = _required_successes(package)
    if trial.consecutive_successes >= required:
        trial.status = "candidate"
        trial.acceptance_status = "accepted"
        trial.acceptance_reason = "required_consecutive_successes_satisfied"
        package.status = "candidate"
    else:
        trial.acceptance_status = "not_evaluated"
        trial.acceptance_reason = "awaiting_required_consecutive_successes"
    db.flush()
    return trial


def record_trial_failure(
    db: Session,
    *,
    package: SiteAiPackage,
    trial: SiteAiTrialRun,
    failure: Exception,
) -> SiteAiTrialRun:
    trial.executed_url_count += 1
    trial.failed_url_count += 1
    trial.consecutive_successes = 0
    trial.status = "failed"
    trial.acceptance_status = "needs_review"
    trial.acceptance_reason = "trial_assert_or_runtime_failure"
    package.consecutive_successes = 0
    package.rewrite_failures += 1
    package.status = "frozen"
    package.failure_summary_json = compact_failure_evidence(failure, rewrite_failures=package.rewrite_failures)
    clear_staging_records(db, package=package)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
    if apex is not None:
        apex.status = "paused"
    db.flush()
    return trial


def freeze_package_for_failure(
    db: Session,
    *,
    package: SiteAiPackage,
    failure: Exception,
) -> SiteAiPackage:
    package.status = "frozen"
    package.failure_summary_json = compact_failure_evidence(failure, rewrite_failures=package.rewrite_failures)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
    if apex is not None:
        apex.status = "paused"
    db.flush()
    return package


def approve_candidate_package(
    db: Session,
    *,
    package_id: int,
    review_note: str | None = None,
) -> SiteAiPackage:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    if package.status != "candidate":
        raise ValueError(f"site_ai package {package_id} has status {package.status!r}, expected candidate")
    if package.script_id is None:
        raise ValueError("site_ai package has no script_id")
    script = db.query(CrawlerScript).filter(CrawlerScript.id == package.script_id).one()
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    promoted_count = promote_staging_records(db, package=package)
    if promoted_count <= 0:
        raise ValueError("site_ai package has no staging record_view rows to promote")
    now = datetime.now(UTC)
    (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == package.apex_domain_id,
            SiteAiPackage.status.in_(("approved", "autonomous")),
            SiteAiPackage.id != package.id,
        )
        .update({"status": "frozen"}, synchronize_session=False)
    )
    package.status = "approved"
    package.reviewed_at = now
    package.approved_at = now
    package.review_note = review_note
    script.reviewed_at = now
    script.review_note = review_note
    script.status = ScriptStatus.ACTIVE
    script.is_active = True
    apex.route_script_id = script.id
    apex.status = "active"
    db.flush()
    return package


def reject_candidate_package(db: Session, *, package_id: int, review_note: str | None = None) -> SiteAiPackage:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    if package.status not in {"candidate", "staging", "frozen"}:
        raise ValueError(f"site_ai package {package_id} cannot be rejected from status {package.status!r}")
    clear_staging_records(db, package=package)
    package.status = "refused"
    package.reviewed_at = datetime.now(UTC)
    package.review_note = review_note
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
    if apex is not None:
        apex.status = "active"
    db.flush()
    return package


def compact_failure_evidence(failure: Exception, *, rewrite_failures: int) -> dict[str, object]:
    evidence = getattr(failure, "evidence", None)
    payload = {
        "profile": "site-ai-compact-failure-evidence-v1",
        "failure_kind": str(getattr(failure, "failure_kind", type(failure).__name__)),
        "message": str(failure)[:300],
        "rewrite_failures": rewrite_failures,
        "raw_html_included": False,
    }
    if isinstance(evidence, dict):
        payload["evidence"] = _compact_mapping(evidence)
    if rewrite_failures >= MAX_REWRITE_FAILURES:
        payload["action"] = "hold_for_human"
    else:
        payload["action"] = "freeze_apex_and_request_llm_rewrite"
    return payload


def _create_trial_run(db: Session, *, package: SiteAiPackage) -> SiteAiTrialRun:
    staging_run_id = package.staging_run_id or _new_staging_run_id()
    package.staging_run_id = staging_run_id
    trial = SiteAiTrialRun(
        site_package_id=package.id,
        apex_domain_id=package.apex_domain_id,
        script_id=package.script_id,
        staging_run_id=staging_run_id,
        rewrite_attempt=package.rewrite_failures,
    )
    db.add(trial)
    return trial


def _required_successes(package: SiteAiPackage) -> int:
    manifest = package.manifest_json if isinstance(package.manifest_json, dict) else {}
    policy = manifest.get("trial_policy") if isinstance(manifest, dict) else None
    value = policy.get("required_consecutive_successes") if isinstance(policy, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return REQUIRED_CONSECUTIVE_SUCCESSES
    return value


def _new_staging_run_id() -> str:
    return f"staging-{uuid4().hex[:16]}"


def _compact_mapping(value: dict[str, object]) -> dict[str, object]:
    compact: dict[str, object] = {}
    for key, item in value.items():
        if isinstance(item, str):
            compact[key] = item[:300]
        elif isinstance(item, (int, float, bool)) or item is None:
            compact[key] = item
        elif isinstance(item, list):
            compact[key] = [str(part)[:120] for part in item[:10]]
        elif isinstance(item, dict):
            compact[key] = _compact_mapping(item)
    return compact
