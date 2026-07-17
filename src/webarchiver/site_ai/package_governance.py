from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.application.crawl_plans import (
    pause_plans_with_publication_barrier,
    pause_undeclared_plans,
    register_plan,
)
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage, SiteAiRecordView, SiteAiTrialRun
from webarchiver.route_packages.lifecycle import (
    PRODUCTION_PACKAGE_STATUSES,
    REJECTABLE_PACKAGE_STATUSES,
    approve_package,
    mark_package_rewrite_in_progress,
    production_checkpoint_decision,
    reject_package,
    require_status,
)
from webarchiver.site_ai.gitops import snapshot_candidate_package
from webarchiver.site_ai.historical_acceptance import assert_historical_acceptance
from webarchiver.site_ai.records import STAGING_STAGE, clear_staging_records, promote_staging_records
from webarchiver.site_ai.review_assets import append_review_event

PRODUCTION_FINALIZE_THRESHOLD = 10


def approve_candidate_package(
    db: Session,
    *,
    package_id: int,
    review_note: str | None = None,
    require_git_commit: bool = True,
) -> SiteAiPackage:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    require_status(package_id=package_id, status=package.status, expected={"candidate"}, action="approve")
    if package.script_id is None:
        raise ValueError("site_ai package has no script_id")
    staging_count = (
        db.query(SiteAiRecordView)
        .filter(
            SiteAiRecordView.site_package_id == package.id,
            SiteAiRecordView.stage == STAGING_STAGE,
            SiteAiRecordView.is_deleted.is_(False),
        )
        .count()
    )
    if staging_count <= 0:
        raise ValueError("site_ai package has no staging record_view rows to promote")
    from webarchiver.site_ai.package_promotion import atomic_site_package_promotion

    assert_historical_acceptance(db, package=package)
    with atomic_site_package_promotion(db, package=package):
        from webarchiver.site_ai.package_crawlers import registered_crawler_for_manifest
        from webarchiver.site_ai.package_lineage import load_package_manifest

        apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
        production_manifest = load_package_manifest(Path(package.package_path))
        active_crawlers = [crawler for crawler in production_manifest.crawlers if crawler.active]
        if not active_crawlers:
            raise ValueError("site_ai package manifest has no active crawler")
        scripts = [
            registered_crawler_for_manifest(
                db,
                package_dir=package.package_path,
                crawler=crawler,
            )
            for crawler in active_crawlers
        ]
        promoted_count = promote_staging_records(db, package=package)
        if promoted_count <= 0:
            raise ValueError("site_ai package has no staging record_view rows to promote")
        git_approval = snapshot_candidate_package(
            package_path=package.package_path,
            apex_hostname=package.apex_hostname,
            package_id=package.id,
        )
        if require_git_commit and (not git_approval.get("managed") or not git_approval.get("commit")):
            raise ValueError(f"site_ai package cannot be approved without a Git commit: {git_approval.get('reason') or git_approval.get('error') or 'commit_failed'}")
        now = datetime.now(UTC)
        superseded = (
            db.query(SiteAiPackage)
            .filter(
                SiteAiPackage.apex_domain_id == package.apex_domain_id,
                SiteAiPackage.status.in_(PRODUCTION_PACKAGE_STATUSES),
                SiteAiPackage.id != package.id,
            )
            .all()
        )
        for old in superseded:
            old.status = "frozen"
            if old.script_id is not None and int(old.script_id) != int(package.script_id):
                pause_plans_with_publication_barrier(
                    db,
                    route_script_id=int(old.script_id),
                    package_dir=Path(old.package_path),
                )
        approve_package(package, review_note=review_note, approved_git_commit=_git_commit(git_approval), reviewed_at=now)
        for script in scripts:
            script.reviewed_at = now
            script.review_note = review_note
            script.status = ScriptStatus.ACTIVE
            script.is_active = True
        # Reconcile declarations in place. An unchanged active entry+interval
        # retains its schedule token, allowing an already selected old frame to
        # settle normally. Removed or changed declarations still update the row
        # and therefore make the old frame's final CAS lose to governance.
        _register_manifest_plans(db, package=package, manifest=production_manifest, reviewed_at=now)
        apex.route_script_id = package.script_id
        apex.status = "active"
        db.flush()
    return package


def _register_manifest_plans(db: Session, *, package: SiteAiPackage, manifest, reviewed_at: datetime) -> None:
    """Upsert this package's manifest.plans into the scheduler (approval time).

    The plans.py crawler row is activated alongside the numbered crawlers so
    the review stamp gates its custom-table DDL like any other script.
    """
    declared = {plan.entry for plan in manifest.plans}
    pause_undeclared_plans(
        db,
        route_script_id=int(package.script_id),
        declared_entrypoints=declared,
    )
    plans_path = str(Path(package.package_path) / "plans.py")
    plans_script = db.query(CrawlerScript).filter(CrawlerScript.script_path == plans_path).one_or_none()
    if not manifest.plans:
        if plans_script is not None:
            plans_script.status = ScriptStatus.VALIDATED
            plans_script.is_active = False
        return
    if plans_script is None:
        raise ValueError("site_ai package declares plans but plans.py is not registered")
    _validate_plan_module(plans_path, manifest.plans)
    plans_script.reviewed_at = reviewed_at
    plans_script.status = ScriptStatus.ACTIVE
    plans_script.is_active = True
    from webarchiver.application.plan_process import limits_from_settings
    from webarchiver.settings import get_settings

    settings = get_settings()
    for plan in manifest.plans:
        limits_from_settings(
            settings,
            timeout_seconds=plan.max_run_seconds,
            no_progress_timeout_seconds=plan.no_progress_seconds,
        )
        register_plan(
            db,
            route_script_id=int(package.script_id),
            entrypoint=plan.entry,
            interval_seconds=plan.interval_seconds,
        )


def _validate_plan_module(plans_path: str, registrations) -> None:
    """Reject syntax errors or undeclared functions before scheduling a plan."""

    path = Path(plans_path)
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError) as exc:
        raise ValueError(f"plans.py is not valid Python: {exc}") from exc
    top_level_functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    async_functions = {
        name for name, node in top_level_functions.items() if isinstance(node, ast.AsyncFunctionDef)
    }
    missing = []
    for registration in registrations:
        _module, _separator, function = str(registration.entry).partition(":")
        if function not in top_level_functions:
            missing.append(function)
        elif function in async_functions:
            raise ValueError(f"plans.py entrypoint must be synchronous: {function}")
    if missing:
        raise ValueError(f"plans.py is missing declared function(s): {', '.join(sorted(set(missing)))}")


def reject_candidate_package(db: Session, *, package_id: int, review_note: str | None = None) -> SiteAiPackage:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    require_status(package_id=package_id, status=package.status, expected=REJECTABLE_PACKAGE_STATUSES, action="be rejected")
    clear_staging_records(db, package=package)
    _drop_trial_schemas(db, package=package)
    from webarchiver.site_ai.package_promotion import discard_review_package_files

    discard_review_package_files(package=package)
    reject_package(package, review_note=review_note)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
    if apex is not None:
        apex.status = "active"
    db.flush()
    return package


def record_refused_generation(
    db: Session,
    *,
    apex_domain_id: int,
    apex_hostname: str,
    package_dir: Path,
    generated_spec: dict[str, object] | None,
    refusal: dict[str, object],
) -> SiteAiPackage:
    change_plan = _refusal_change_plan(generated_spec, refusal)
    package = SiteAiPackage(
        apex_domain_id=apex_domain_id,
        apex_hostname=apex_hostname,
        script_id=None,
        package_path=str(package_dir),
        package_version="refused",
        status="refused",
        manifest_json={"status": "refused", "apex_hostname": apex_hostname},
        contract_json=generated_spec or {},
        change_plan_json=change_plan,
        review_note=str(refusal.get("reason") or "LLM refused generation"),
    )
    db.add(package)
    db.flush()
    append_review_event(
        package.package_path,
        event="refuse_generation",
        payload={"profile": "site-ai-refusal-v1", **package.change_plan_json},
    )
    return package


def record_production_success(db: Session, *, package: SiteAiPackage) -> SiteAiPackage:
    package.production_success_count = (package.production_success_count or 0) + 1
    decision = production_checkpoint_decision(
        package_status=package.status,
        production_success_count=package.production_success_count,
        threshold=PRODUCTION_FINALIZE_THRESHOLD,
        checkpoint_action=(package.review_checkpoint_json or {}).get("action"),
    )
    if decision.should_open_review:
        package.review_checkpoint_json = {
            "profile": "site-ai-final-review-checkpoint-v1",
            "threshold": PRODUCTION_FINALIZE_THRESHOLD,
            "production_success_count": package.production_success_count,
            "action": decision.action,
            "raw_html_included": False,
            "created_at": datetime.now(UTC).isoformat(),
        }
    db.flush()
    return package


def mark_package_rewrite_started(db: Session, *, package: SiteAiPackage, rewrite_package_id: int) -> SiteAiPackage:
    if package.script_id is not None:
        pause_plans_with_publication_barrier(
            db,
            route_script_id=int(package.script_id),
            package_dir=Path(package.package_path),
        )
    evidence_cleared = mark_package_rewrite_in_progress(package, rewrite_package_id=rewrite_package_id)
    append_review_event(
        package.package_path,
        event="rewrite_started",
        payload={
            "profile": "site-ai-rewrite-started-v1",
            "rewrite_package_id": rewrite_package_id,
            "failure_evidence_cleared": evidence_cleared,
            "raw_html_included": False,
        },
    )
    db.flush()
    return package


def _drop_trial_schemas(db: Session, *, package: SiteAiPackage) -> None:
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return
    from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging

    staging = RoutePackageTrialStaging()
    trials = db.query(SiteAiTrialRun).filter(SiteAiTrialRun.site_package_id == package.id).all()
    for trial in trials:
        staging.drop_schema_transactionally(
            db,
            staging.schema_name(package.id, trial.id),
        )


def _refusal_change_plan(generated_spec: dict[str, object] | None, refusal: dict[str, object]) -> dict[str, object]:
    if isinstance(generated_spec, dict) and isinstance(generated_spec.get("change_plan"), dict):
        plan = dict(generated_spec["change_plan"])
        plan.setdefault("recommended_action", refusal.get("recommended_action") or "keep_default_capture")
        return plan
    return {
        "decision": "refuse_generation",
        "reason": str(refusal.get("reason") or "LLM refused generation"),
        "change_type": "refusal",
        "recommended_action": refusal.get("recommended_action") or "keep_default_capture",
        "render_impact": "No site AI renderer will be promoted.",
        "rollback_plan": "Continue default capture.",
    }


def _git_commit(payload: dict[str, object]) -> str | None:
    value = payload.get("approved_commit") or payload.get("commit")
    return str(value) if isinstance(value, str) and value else None


__all__ = [
    "PRODUCTION_FINALIZE_THRESHOLD",
    "approve_candidate_package",
    "mark_package_rewrite_started",
    "record_production_success",
    "record_refused_generation",
    "reject_candidate_package",
]
