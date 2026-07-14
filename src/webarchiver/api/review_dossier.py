from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlPlan, SiteAiPackage, SiteAiRecordView, SiteAiTrialRun
from webarchiver.site_ai.gitops import package_diff_summary
from webarchiver.site_ai.package_runtime import render_url as render_site_package_url
from webarchiver.site_ai.production_review import codec_contracts_summary
from webarchiver.site_ai.records import PRODUCTION_STAGE, STAGING_STAGE, records_for_package, render_records
from webarchiver.site_ai.review_assets import read_global_assets, read_package_assets


def package_review_payload(db: Session, *, package: SiteAiPackage, url: str | None) -> dict[str, object]:
    stage = _review_stage(package)
    rows = _records_for_review(db, package=package, stage=stage, url=url)
    return {
        "package": package_summary(db, package),
        "trial": _latest_trial_payload(db, package),
        "stage": stage,
        "manifest": package.manifest_json or {},
        "codec_contracts": codec_contracts_summary(package),
        "change_plan": package.change_plan_json or {},
        "refusal": _refusal_payload(package),
        "failure_summary": package.failure_summary_json or {},
        "notes": read_package_assets(package.package_path),
        "global_assets": read_global_assets(),
        "records": [_record_payload(row) for row in rows],
        "render_preview": _render_preview(db, package=package, stage=stage, url=url, rows=rows),
        "script_behavior_summary": _script_behavior_summary(package),
        "crawl_plans": _crawl_plans_payload(db, package),
        "git": _git_review_payload(db, package),
        "human_instruction": {
            "accepted_inputs": [
                "rewrite_instruction",
                "approve",
                "reject",
                "artifact_policy_change",
            ],
            "status": "ready" if package.status == "candidate" else "trial_or_hold",
        },
    }


def package_summary(db: Session, package: SiteAiPackage) -> dict[str, object]:
    return {
        "id": package.id,
        "apex_domain_id": package.apex_domain_id,
        "apex_hostname": package.apex_hostname,
        "script_id": package.script_id,
        "package_path": package.package_path,
        "package_version": package.package_version,
        "status": package.status,
        "staging_run_id": package.staging_run_id,
        "consecutive_successes": package.consecutive_successes,
        "rewrite_failures": package.rewrite_failures,
        "reviewed_at": package.reviewed_at.isoformat() if package.reviewed_at else None,
        "approved_at": package.approved_at.isoformat() if package.approved_at else None,
        "review_note": package.review_note,
        "candidate_git_ref": package.candidate_git_ref,
        "approved_git_commit": package.approved_git_commit,
        "production_success_count": package.production_success_count,
        "review_checkpoint": package.review_checkpoint_json or {},
        "trial": _latest_trial_payload(db, package),
    }


def bounded_limit(value: int) -> int:
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return 50
    return max(1, min(limit, 200))


def _latest_trial_payload(db: Session, package: SiteAiPackage) -> dict[str, object] | None:
    trial = (
        db.query(SiteAiTrialRun)
        .filter(SiteAiTrialRun.site_package_id == package.id)
        .order_by(SiteAiTrialRun.id.desc())
        .first()
    )
    if trial is None:
        return None
    return {
        "id": trial.id,
        "status": trial.status,
        "executed_url_count": trial.executed_url_count,
        "successful_url_count": trial.successful_url_count,
        "failed_url_count": trial.failed_url_count,
        "consecutive_successes": trial.consecutive_successes,
        "acceptance_status": trial.acceptance_status,
        "acceptance_reason": trial.acceptance_reason,
        "review_note": trial.review_note,
    }


def _records_for_review(
    db: Session,
    *,
    package: SiteAiPackage,
    stage: str,
    url: str | None,
) -> list[SiteAiRecordView]:
    if url:
        return (
            db.query(SiteAiRecordView)
            .filter(
                SiteAiRecordView.site_package_id == package.id,
                SiteAiRecordView.stage == stage,
                SiteAiRecordView.source_url == url,
                SiteAiRecordView.is_deleted.is_(False),
            )
            .order_by(SiteAiRecordView.id.asc())
            .all()
        )
    return records_for_package(db, package=package, stage=stage, limit=10)


def _render_preview(
    db: Session,
    *,
    package: SiteAiPackage,
    stage: str,
    url: str | None,
    rows: list[SiteAiRecordView],
) -> dict[str, object]:
    if url:
        try:
            rendered = render_site_package_url(package.package_path, url, db=db, stage=stage)
            return rendered.model_dump(mode="json", exclude_none=True)
        except Exception as exc:
            return {
                "html": "<main><p>Render preview failed.</p></main>",
                "record_keys": [],
                "warnings": [str(exc)[:200]],
            }
    return render_records(
        [dict(row.record_json or {}) for row in rows],
        record_type=rows[0].record_type if rows else "record",
        script_version=package.package_version,
    )


def _crawl_plans_payload(db: Session, package: SiteAiPackage) -> list[dict[str, object]]:
    """Registered active-crawl plans for this package's route script.

    ``status='degraded'`` rows are the repair signal the rewrite flow consumes.
    """
    if package.script_id is None:
        return []
    rows = (
        db.query(CrawlPlan)
        .filter(CrawlPlan.route_script_id == int(package.script_id))
        .order_by(CrawlPlan.entrypoint.asc())
        .all()
    )
    return [
        {
            "entrypoint": row.entrypoint,
            "interval_seconds": row.interval_seconds,
            "status": row.status,
            "next_run_at": row.next_run_at.isoformat() if row.next_run_at else None,
            "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
            "consecutive_failures": row.consecutive_failures,
            "last_error": row.last_error,
        }
        for row in rows
    ]


def _git_review_payload(db: Session, package: SiteAiPackage) -> dict[str, object]:
    previous = (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == package.apex_domain_id,
            SiteAiPackage.status.in_(("approved", "finalized", "frozen")),
            SiteAiPackage.approved_git_commit.isnot(None),
            SiteAiPackage.id != package.id,
        )
        .order_by(SiteAiPackage.approved_at.desc(), SiteAiPackage.id.desc())
        .first()
    )
    base_ref = previous.approved_git_commit if previous is not None else package.approved_git_commit
    return {
        "candidate_git_ref": package.candidate_git_ref,
        "approved_git_commit": package.approved_git_commit,
        "diff": package_diff_summary(package_path=package.package_path, base_ref=base_ref),
    }


def _record_payload(row: SiteAiRecordView) -> dict[str, object]:
    return {
        "id": row.id,
        "source_url": row.source_url,
        "record_key": row.record_key,
        "record_type": row.record_type,
        "stage": row.stage,
        "staging_run_id": row.staging_run_id,
        "record": row.record_json or {},
        "artifact_refs": row.artifact_refs_json or {},
    }


def _refusal_payload(package: SiteAiPackage) -> dict[str, object] | None:
    if package.status != "refused":
        return None
    plan = package.change_plan_json if isinstance(package.change_plan_json, dict) else {}
    decision = str(plan.get("decision") or "")
    if decision not in {"refuse", "refuse_generation"}:
        return None
    return {
        "decision": decision,
        "reason": plan.get("reason") or package.review_note,
        "recommended_action": plan.get("recommended_action") or "keep_default_capture",
    }


def _review_stage(package: SiteAiPackage) -> str:
    return PRODUCTION_STAGE if package.status in {"approved", "finalized"} else STAGING_STAGE


def _script_behavior_summary(package: SiteAiPackage) -> dict[str, object]:
    manifest = package.manifest_json if isinstance(package.manifest_json, dict) else {}
    storage_policy = manifest.get("storage_policy") if isinstance(manifest.get("storage_policy"), dict) else {}
    return {
        "uses_global_url_table": bool(storage_policy.get("use_global_url_table", True)),
        "uses_capture_artifact_path": bool(storage_policy.get("use_global_capture_artifact_path", False)),
        "uses_custom_tables": bool(storage_policy.get("use_custom_tables", False)),
        "custom_tables": storage_policy.get("custom_tables")
        if isinstance(storage_policy.get("custom_tables"), list)
        else [],
        "stores_artifacts": storage_policy.get("store_artifacts")
        if isinstance(storage_policy.get("store_artifacts"), list)
        else [],
        "autonomy": manifest.get("autonomy") if isinstance(manifest.get("autonomy"), dict) else {},
        "crawler_artifacts": _crawler_artifacts(manifest),
        "trial_required_consecutive_successes": _trial_success_requirement(manifest),
        "change_plan": package.change_plan_json or {},
    }


def _crawler_artifacts(manifest: dict[str, object]) -> list[dict[str, object]]:
    crawlers = manifest.get("crawlers")
    if not isinstance(crawlers, list):
        return []
    out: list[dict[str, object]] = []
    for crawler in crawlers:
        if not isinstance(crawler, dict):
            continue
        row = {
            "script_id": crawler.get("script_id"),
            "script": crawler.get("script"),
            "codec": crawler.get("codec"),
            "active": crawler.get("active", True),
        }
        if crawler.get("supersedes") is not None:
            row["supersedes"] = crawler.get("supersedes")
        out.append(row)
    return out


def _trial_success_requirement(manifest: dict[str, object]) -> int:
    trial_policy = manifest.get("trial_policy")
    if not isinstance(trial_policy, dict):
        return 10
    value = trial_policy.get("required_consecutive_successes", 10)
    return value if isinstance(value, int) and not isinstance(value, bool) else 10

