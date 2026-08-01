from __future__ import annotations

import ast
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.application.crawl_plans import (
    pause_plans_with_publication_barrier,
    pause_undeclared_plans,
    register_plan,
)
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript, SiteAiPackage, SiteAiRecordView, SiteAiTrialRun
from webarchiver.db.session import fail_closed_savepoint
from webarchiver.route_packages.lifecycle import (
    PRODUCTION_PACKAGE_STATUSES,
    REJECTABLE_PACKAGE_STATUSES,
    approve_package,
    mark_package_rewrite_in_progress,
    production_checkpoint_decision,
    reject_package,
    require_status,
)
from webarchiver.site_ai.audit_settlement import schedule_review_event
from webarchiver.site_ai.git_settlement import schedule_approval_git_publication
from webarchiver.site_ai.gitops import (
    PackageGitError,
    prepare_approval_package_commit,
)
from webarchiver.site_ai.governance_locks import (
    PackageGovernanceIdentity,
    SiteAiGovernanceConflict,
    lock_current_package_trial_governance,
    lock_expected_production_package_governance,
    lock_package_governance,
)
from webarchiver.site_ai.historical_acceptance import assert_historical_acceptance
from webarchiver.site_ai.records import STAGING_STAGE, clear_staging_records, promote_staging_records
from webarchiver.time import unix_seconds

PRODUCTION_FINALIZE_THRESHOLD = 10


@contextmanager
def _candidate_approval_transaction(
    db: Session,
    *,
    package: SiteAiPackage,
) -> Iterator[None]:
    """Fail closed when publication or SAVEPOINT settlement is uncertain."""

    from webarchiver.site_ai.package_promotion import atomic_site_package_promotion

    try:
        # The savepoint exits first. A failed RELEASE therefore restores the
        # file snapshot before the root rollback makes every DB outcome inert.
        with atomic_site_package_promotion(db, package=package), fail_closed_savepoint(db):
            yield
    except BaseException:
        # RELEASE may have succeeded server-side before the client observed an
        # error. Only a root rollback can then prevent a later caller commit
        # from publishing the already-merged approval mutations.
        db.rollback()
        raise


def approve_candidate_package(
    db: Session,
    *,
    package_id: int,
    review_note: str | None = None,
    require_git_commit: bool = True,
) -> SiteAiPackage:
    apex, package = lock_package_governance(db, package_id=package_id)
    require_status(package_id=package_id, status=package.status, expected={"candidate"}, action="approve")
    if package.script_id is None:
        raise ValueError("site_ai package has no script_id")
    staging_run_id = str(package.staging_run_id or "").strip()
    if not staging_run_id:
        raise ValueError("site_ai package has no staging_run_id")
    superseded = (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == package.apex_domain_id,
            SiteAiPackage.status.in_(PRODUCTION_PACKAGE_STATUSES),
            SiteAiPackage.id != package.id,
        )
        .order_by(SiteAiPackage.id.asc())
        .with_for_update()
        .all()
    )
    accepted_trials = (
        db.query(SiteAiTrialRun)
        .filter(
            SiteAiTrialRun.site_package_id == package.id,
            SiteAiTrialRun.apex_domain_id == package.apex_domain_id,
            SiteAiTrialRun.script_id == package.script_id,
            SiteAiTrialRun.staging_run_id == staging_run_id,
            SiteAiTrialRun.status == "candidate",
            SiteAiTrialRun.acceptance_status == "accepted",
            SiteAiTrialRun.promoted_at.is_(None),
        )
        .order_by(SiteAiTrialRun.id.asc())
        .with_for_update()
        .limit(2)
        .all()
    )
    if len(accepted_trials) != 1:
        raise ValueError(
            "site_ai package does not have exactly one accepted current trial run"
        )
    accepted_trial = accepted_trials[0]
    staging_exists = (
        db.query(SiteAiRecordView)
        .with_entities(SiteAiRecordView.id)
        .filter(
            SiteAiRecordView.site_package_id == package.id,
            SiteAiRecordView.stage == STAGING_STAGE,
            SiteAiRecordView.staging_run_id == staging_run_id,
            SiteAiRecordView.is_deleted.is_(False),
        )
        .first()
    )
    if staging_exists is None:
        raise ValueError("site_ai package has no staging record_view rows to promote")

    assert_historical_acceptance(db, package=package)
    with _candidate_approval_transaction(db, package=package):
        from webarchiver.site_ai.package_crawlers import registered_crawler_for_manifest
        from webarchiver.site_ai.package_lineage import load_package_manifest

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
        try:
            prepared_git = prepare_approval_package_commit(
                package_path=package.package_path,
                apex_hostname=package.apex_hostname,
                package_id=package.id,
            )
        except PackageGitError as exc:
            if require_git_commit:
                raise ValueError(
                    f"site_ai package cannot be approved without a Git commit: {exc}"
                ) from exc
            prepared_git = None
        if require_git_commit and prepared_git is None:
            raise ValueError(
                "site_ai package cannot be approved without a Git commit: "
                "not_in_git_worktree"
            )
        now = datetime.now(UTC)
        accepted_trial.promoted_at = now
        for old in superseded:
            old.status = "frozen"
            if old.script_id is not None and int(old.script_id) != int(package.script_id):
                pause_plans_with_publication_barrier(
                    db,
                    route_script_id=int(old.script_id),
                    package_dir=Path(old.package_path),
                )
        approve_package(
            package,
            review_note=review_note,
            approved_git_commit=(
                prepared_git.commit if prepared_git is not None else None
            ),
            reviewed_at=now,
        )
        if prepared_git is not None:
            schedule_approval_git_publication(db, prepared_git)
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
    apex, package, trial = lock_current_package_trial_governance(
        db,
        package_id=package_id,
    )
    require_status(package_id=package_id, status=package.status, expected=REJECTABLE_PACKAGE_STATUSES, action="be rejected")
    clear_staging_records(db, package=package)
    _drop_trial_schemas(db, package=package)
    from webarchiver.site_ai.package_promotion import (
        schedule_review_package_files_discard,
    )

    schedule_review_package_files_discard(db, package=package)
    reject_package(package, review_note=review_note)
    trial.status = "failed"
    trial.consecutive_successes = 0
    trial.acceptance_status = "needs_review"
    trial.acceptance_reason = "package_rejected"
    trial.review_note = review_note
    trial.rejected_at = datetime.now(UTC)
    if (
        trial.promoted_at is not None
        and package.script_id is not None
        and int(apex.route_script_id) == int(package.script_id)
    ):
        apex.route_script_id = 0
        script = (
            db.query(CrawlerScript)
            .filter(CrawlerScript.id == package.script_id)
            .with_for_update()
            .one_or_none()
        )
        if script is not None:
            script.status = ScriptStatus.VALIDATED
            script.is_active = False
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
    predecessor_package_id: int | None = None,
) -> SiteAiPackage:
    from webarchiver.site_ai.package_paths import site_packages_root
    from webarchiver.site_ai.path_safety import path_is_under

    refusal_root = Path(package_dir).expanduser().resolve(strict=False)
    production_root = site_packages_root().expanduser().resolve(strict=False)
    if path_is_under(refusal_root, production_root):
        raise ValueError(
            "refused generation audit must not use a production package directory"
        )
    normalized_refusal = dict(refusal)
    normalized_refusal["recommended_action"] = (
        "human_review_required"
        if predecessor_package_id is not None
        else "keep_default_capture"
    )
    change_plan = _refusal_change_plan(generated_spec, normalized_refusal)
    if predecessor_package_id is not None:
        if (
            isinstance(predecessor_package_id, bool)
            or int(predecessor_package_id) <= 0
        ):
            raise ValueError("predecessor_package_id must be a positive integer")
        change_plan["predecessor_package_id"] = int(predecessor_package_id)
    manifest: dict[str, object] = {
        "profile": "site-ai-refused-package-v1",
        "status": "refused",
        "apex_hostname": apex_hostname,
        "review_only": True,
        "production_eligible": False,
    }
    if predecessor_package_id is not None:
        manifest["predecessor_package_id"] = int(predecessor_package_id)
    package = SiteAiPackage(
        apex_domain_id=apex_domain_id,
        apex_hostname=apex_hostname,
        script_id=None,
        package_path=str(refusal_root),
        package_version="refused",
        status="refused",
        manifest_json=manifest,
        contract_json=generated_spec or {},
        change_plan_json=change_plan,
        review_note=str(
            normalized_refusal.get("reason") or "LLM refused generation"
        ),
    )
    db.add(package)
    db.flush()
    schedule_review_event(
        db,
        package.package_path,
        event_name="refuse_generation",
        payload={"profile": "site-ai-refusal-v1", **package.change_plan_json},
    )
    return package


def record_production_success(
    db: Session,
    *,
    identity: PackageGovernanceIdentity,
) -> SiteAiPackage:
    _apex, package = lock_expected_production_package_governance(
        db,
        identity=identity,
    )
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
            "created_at": unix_seconds(datetime.now(UTC)),
        }
    db.flush()
    return package


def mark_package_rewrite_started(db: Session, *, package: SiteAiPackage, rewrite_package_id: int) -> SiteAiPackage:
    _apex, package = lock_package_governance(db, package_id=int(package.id))
    if package.status != "frozen":
        raise SiteAiGovernanceConflict(
            f"site AI package {package.id} is no longer frozen for rewrite"
        )
    if package.script_id is not None:
        pause_plans_with_publication_barrier(
            db,
            route_script_id=int(package.script_id),
            package_dir=Path(package.package_path),
        )
    evidence_cleared = mark_package_rewrite_in_progress(package, rewrite_package_id=rewrite_package_id)
    schedule_review_event(
        db,
        package.package_path,
        event_name="rewrite_started",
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
    reason = str(refusal.get("reason") or "LLM refused generation")
    if isinstance(generated_spec, dict) and isinstance(generated_spec.get("change_plan"), dict):
        plan = dict(generated_spec["change_plan"])
    else:
        plan = {}
    plan.update(
        {
            "decision": "refuse_generation",
            "reason": reason,
            "change_type": "refusal",
            "recommended_action": (
                refusal.get("recommended_action") or "keep_default_capture"
            ),
        }
    )
    plan.setdefault("render_impact", "No site AI renderer will be promoted.")
    plan["rollback_plan"] = (
        "Keep the apex paused and the predecessor frozen pending human review."
        if plan["recommended_action"] == "human_review_required"
        else "Continue default capture."
    )
    return plan


__all__ = [
    "PRODUCTION_FINALIZE_THRESHOLD",
    "approve_candidate_package",
    "mark_package_rewrite_started",
    "record_production_success",
    "record_refused_generation",
    "reject_candidate_package",
]
