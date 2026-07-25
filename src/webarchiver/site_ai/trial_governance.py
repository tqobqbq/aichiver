from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from sqlalchemy.orm import Session

from webarchiver.application.crawl_plans import pause_plans_with_publication_barrier
from webarchiver.application.failure_payloads import exception_error_kind
from webarchiver.db.models import SiteAiPackage, SiteAiTrialRun
from webarchiver.route_packages.lifecycle import (
    freeze_package,
    trial_failure_decision,
    trial_success_decision,
)
from webarchiver.site_ai.contracts import SiteAiPackageManifest
from webarchiver.site_ai.gitops import package_git_baseline
from webarchiver.site_ai.governance_locks import (
    PackageGovernanceIdentity,
    SiteAiGovernanceConflict,
    TrialGovernanceIdentity,
    lock_expected_production_package_governance,
    lock_expected_running_trial_governance,
)
from webarchiver.site_ai.records import clear_staging_records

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
    template_meta: dict[str, object],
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
        contract_json=dict(template_meta),
        change_plan_json=change_plan,
    )
    db.add(package)
    db.flush()
    package.candidate_git_ref = _git_ref(package_git_baseline(package_path=str(package_dir)))
    trial = _create_trial_run(db, package=package)
    db.flush()
    return package, trial


def staging_package_for_apex(db: Session, apex_domain_id: int) -> SiteAiPackage | None:
    return _latest_package_for_apex(db, apex_domain_id, status="staging")


def candidate_package_for_apex(db: Session, apex_domain_id: int) -> SiteAiPackage | None:
    return _latest_package_for_apex(db, apex_domain_id, status="candidate")


def frozen_package_for_apex(db: Session, apex_domain_id: int) -> SiteAiPackage | None:
    return _latest_package_for_apex(db, apex_domain_id, status="frozen")


def latest_trial_run(db: Session, package: SiteAiPackage) -> SiteAiTrialRun:
    trials = (
        db.query(SiteAiTrialRun)
        .filter(
            SiteAiTrialRun.site_package_id == package.id,
            SiteAiTrialRun.apex_domain_id == package.apex_domain_id,
            SiteAiTrialRun.script_id == package.script_id,
            SiteAiTrialRun.staging_run_id == package.staging_run_id,
        )
        .order_by(SiteAiTrialRun.id.desc())
        .limit(2)
        .all()
    )
    if len(trials) != 1:
        raise SiteAiGovernanceConflict(
            f"site AI package {package.id} has {len(trials)} current trial rows; expected 1"
        )
    return trials[0]


def package_for_script(
    db: Session,
    *,
    apex_domain_id: int,
    script_id: int,
) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == apex_domain_id,
            SiteAiPackage.script_id == script_id,
        )
        .order_by(SiteAiPackage.id.desc())
        .first()
    )


def current_trial_run(db: Session, package: SiteAiPackage) -> SiteAiTrialRun:
    trials = (
        db.query(SiteAiTrialRun)
        .filter(
            SiteAiTrialRun.site_package_id == package.id,
            SiteAiTrialRun.apex_domain_id == package.apex_domain_id,
            SiteAiTrialRun.script_id == package.script_id,
            SiteAiTrialRun.staging_run_id == package.staging_run_id,
            SiteAiTrialRun.status == "running",
        )
        .order_by(SiteAiTrialRun.id.desc())
        .limit(2)
        .all()
    )
    if len(trials) != 1:
        raise SiteAiGovernanceConflict(
            f"site AI package {package.id} has {len(trials)} running trial rows; expected 1"
        )
    return trials[0]


def record_trial_success(
    db: Session,
    *,
    identity: TrialGovernanceIdentity,
) -> SiteAiTrialRun:
    _apex, package, trial = lock_expected_running_trial_governance(
        db,
        identity=identity,
    )
    decision = trial_success_decision(
        current_consecutive_successes=trial.consecutive_successes,
        required_successes=_required_successes(package),
    )
    trial.executed_url_count += 1
    trial.successful_url_count += 1
    trial.consecutive_successes = decision.consecutive_successes
    trial.acceptance_status = decision.acceptance_status
    trial.acceptance_reason = decision.acceptance_reason
    if decision.trial_status is not None:
        trial.status = decision.trial_status
    package.consecutive_successes = decision.consecutive_successes
    if decision.package_status is not None:
        package.status = decision.package_status
    db.flush()
    return trial


def record_trial_failure(
    db: Session,
    *,
    identity: TrialGovernanceIdentity,
    failure: Exception,
) -> SiteAiTrialRun:
    apex, package, trial = lock_expected_running_trial_governance(
        db,
        identity=identity,
    )
    decision = trial_failure_decision()
    trial.executed_url_count += 1
    trial.failed_url_count += 1
    trial.consecutive_successes = decision.consecutive_successes
    trial.status = decision.trial_status
    trial.acceptance_status = decision.acceptance_status
    trial.acceptance_reason = decision.acceptance_reason
    package.consecutive_successes = decision.consecutive_successes
    package.rewrite_failures += 1
    package.status = decision.package_status
    package.failure_summary_json = compact_failure_evidence(failure, rewrite_failures=package.rewrite_failures)
    clear_staging_records(db, package=package)
    apex.status = "paused"
    db.flush()
    return trial


def freeze_package_for_failure(
    db: Session,
    *,
    identity: PackageGovernanceIdentity,
    failure: Exception,
) -> SiteAiPackage:
    apex, package = lock_expected_production_package_governance(
        db,
        identity=identity,
    )
    freeze_package(package, failure_summary=compact_failure_evidence(failure, rewrite_failures=package.rewrite_failures))
    apex.status = "paused"
    if package.script_id is not None:
        pause_plans_with_publication_barrier(
            db,
            route_script_id=int(package.script_id),
            package_dir=Path(package.package_path),
        )
    db.flush()
    return package


def compact_failure_evidence(failure: Exception, *, rewrite_failures: int) -> dict[str, object]:
    evidence = getattr(failure, "evidence", None)
    next_action = "review_failure" if rewrite_failures >= MAX_REWRITE_FAILURES else "regenerate_package"
    error_kind = exception_error_kind(failure)
    payload = {
        "profile": "site-ai-compact-failure-evidence-v1",
        "error_kind": error_kind,
        "reason": "site_ai_trial_failed",
        "next_action": next_action,
        "failure_kind": error_kind,
        "message": str(failure)[:300],
        "rewrite_failures": rewrite_failures,
        "raw_html_included": False,
    }
    payload["action"] = "hold_for_human" if rewrite_failures >= MAX_REWRITE_FAILURES else "freeze_apex_and_request_llm_rewrite"
    if isinstance(evidence, dict):
        payload["evidence"] = _compact_mapping(evidence)
    return payload


def _latest_package_for_apex(db: Session, apex_domain_id: int, *, status: str) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == apex_domain_id,
            SiteAiPackage.status == status,
        )
        .order_by(SiteAiPackage.id.desc())
        .first()
    )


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


def _git_ref(payload: dict[str, object]) -> str | None:
    value = payload.get("commit")
    return str(value) if isinstance(value, str) and value else None


# Evidence keys the repair LLM needs verbatim (U4: all information reaches the LLM).
# Structured drift/capture references must survive compaction byte-for-byte.
_FULL_FIDELITY_KEYS = frozenset({"drift", "drift_total", "drift_ref", "drift_hint", "capture", "residual_breakdown", "quality"})


def _compact_mapping(value: dict[str, object]) -> dict[str, object]:
    compact: dict[str, object] = {}
    for key, item in value.items():
        if key in _FULL_FIDELITY_KEYS:
            compact[key] = item
        elif isinstance(item, str):
            compact[key] = item[:300]
        elif isinstance(item, (int, float, bool)) or item is None:
            compact[key] = item
        elif isinstance(item, list):
            compact[key] = [str(part)[:120] for part in item[:10]]
        elif isinstance(item, dict):
            compact[key] = _compact_mapping(item)
    return compact


__all__ = [
    "MAX_REWRITE_FAILURES",
    "REQUIRED_CONSECUTIVE_SUCCESSES",
    "candidate_package_for_apex",
    "compact_failure_evidence",
    "create_staging_package",
    "current_trial_run",
    "freeze_package_for_failure",
    "frozen_package_for_apex",
    "latest_trial_run",
    "package_for_script",
    "record_trial_failure",
    "record_trial_success",
    "staging_package_for_apex",
]
