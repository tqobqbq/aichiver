from __future__ import annotations

"""Shared API-layer runtime singletons.

Route modules should import orchestration objects from here so the HTTP layer
shares one composition point instead of instantiating its own service objects.
"""

from sqlalchemy.orm import Session

from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.topic_learning import TopicLearningService
from webarchiver.application.topic_review import TopicReviewService
from webarchiver.db.models import CrawlerScript, SiteAiPackage, SiteAiRecordView, SiteAiTrialRun
from webarchiver.route_packages.service import RoutePackageService
from webarchiver.search.service import search_captures, summarize_search_facets
from webarchiver.site_ai.generated_workflow import GeneratedScriptWorkflow
from webarchiver.site_ai.gitops import package_diff_summary
from webarchiver.site_ai.autonomy import autonomy_resource_plan, apply_autonomy_resources, enforce_autonomy_storage_limit, run_autonomous_once
from webarchiver.site_ai.governance import (
    approve_autonomy as approve_autonomous_package,
    approve_candidate_package,
    package_for_script,
    record_production_review_decision,
    record_human_instruction,
    reject_candidate_package,
)
from webarchiver.site_ai.package_runtime import render_url as render_site_package_url
from webarchiver.site_ai.records import PRODUCTION_STAGE, STAGING_STAGE, records_for_package, render_records
from webarchiver.site_ai.review_assets import (
    read_global_assets,
    read_package_assets,
    write_global_asset,
    write_package_asset,
)
from webarchiver.site_ai.runtime_guard import assert_approved_package_runtime
from webarchiver.site_ai.service import SiteAiCrawlerGenerationService
from webarchiver.site_ai.script_generation import (
    generate_script_file,
    get_generated_scripts_dir,
    register_generated_script,
)
from webarchiver.script_runtime.helpers import (
    ScriptHelperError,
    can_enable_real_ddl,
    get_script_trial_summary,
    review_script,
)
from webarchiver.script_runtime.loader import load_script_module


class SearchService:
    def search_captures(self, db, *, query_text: str, **kwargs) -> list[dict]:
        return search_captures(db, query_text=query_text, **kwargs)

    def summarize_search_facets(self, items: list[dict]) -> dict[str, list[dict[str, object]]]:
        return summarize_search_facets(items)


class ScriptTemplateService:
    def create_script_template(
        self,
        db,
        *,
        name: str,
        module_capture_transport: str,
        script_tables: list[str] | None,
    ) -> dict[str, object]:
        file_path = generate_script_file(
            name=name,
            module_capture_transport=module_capture_transport,
            script_tables=script_tables,
        )
        script = register_generated_script(db, file_path)
        return {"file_path": file_path, "script_id": script.id, "status": script.status.value}


class ScriptGovernanceService:
    def get_script_trial_summary(self, db, script_id: int) -> dict[str, object]:
        return get_script_trial_summary(db, script_id)

    def review_script(self, db, *, script_id: int, review_note: str | None, activate: bool) -> dict[str, object]:
        return review_script(db, script_id=script_id, review_note=review_note, activate=activate)

    def can_enable_real_ddl(self, db, script_id: int) -> bool:
        return can_enable_real_ddl(db, script_id)

    def load_script_module(self, script_path: str):
        return load_script_module(script_path)


class GeneratedScriptFileService:
    def list_generated_scripts(self) -> dict[str, list[str]]:
        files = sorted(path.name for path in get_generated_scripts_dir().glob("*.py"))
        return {"files": files}

    def preview_generated_script(self, script_name: str) -> dict[str, object]:
        path = get_generated_scripts_dir() / f"{script_name}.py"
        if not path.exists():
            raise FileNotFoundError("generated script not found")
        source = path.read_text(encoding="utf-8")
        logic_summary = {
            "thread_bias": "/thread/" in source or "/topic/" in source,
            "article_bias": "/post/" in source or "/article/" in source,
            "tag_bias": "/tag/" in source,
            "archive_bias": "/archive/" in source,
        }
        return {
            "script_name": script_name,
            "script_path": str(path),
            "source": source,
            "logic_summary": logic_summary,
            "review_summary": {
                "has_specialized_bias": any(logic_summary.values()),
                "has_source": True,
            },
        }

    def diff_generated_scripts(self, script_name: str, other_script_name: str) -> dict[str, object]:
        first = get_generated_scripts_dir() / f"{script_name}.py"
        second = get_generated_scripts_dir() / f"{other_script_name}.py"
        if not first.exists() or not second.exists():
            raise FileNotFoundError("one or both generated scripts not found")
        first_source = first.read_text(encoding="utf-8")
        second_source = second.read_text(encoding="utf-8")
        return {
            "script_name": script_name,
            "other_script_name": other_script_name,
            "same_source": first_source == second_source,
            "first_size": len(first_source),
            "second_size": len(second_source),
        }


class ReviewDashboardService:
    def get_script_trial_summary(self, db, script_id: int) -> dict[str, object]:
        return get_script_trial_summary(db, script_id)

    def build_review_dashboard(self, db, script_id: int) -> dict[str, object]:
        script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
        if script is None:
            raise LookupError("script not found")
        from pathlib import Path

        source = Path(script.script_path).read_text(encoding="utf-8") if Path(script.script_path).exists() else None
        logic_summary = {
            "thread_bias": bool(source and ("/thread/" in source or "/topic/" in source)),
            "article_bias": bool(source and ("/post/" in source or "/article/" in source)),
            "tag_bias": bool(source and "/tag/" in source),
            "archive_bias": bool(source and "/archive/" in source),
        }
        trial_summary = self.get_script_trial_summary(db, script_id)
        site_ai_package = package_for_script(db, script.id) if isinstance(db, Session) else None
        payload = {
            "script": {
                "id": script.id,
                "script_path": script.script_path,
                "status": script.status.value,
                "is_active": script.is_active,
                "reviewed_at": script.reviewed_at.isoformat() if script.reviewed_at else None,
                "review_note": script.review_note,
            },
            "logic_summary": logic_summary,
            "trial_summary": trial_summary,
            "review_surface": {
                "has_source_file": bool(source),
                "has_specialized_bias": any(logic_summary.values()),
                "ready_for_review": trial_summary["successful_validated_trials"] > 0,
                "ready_for_ddl_enable": trial_summary["can_enable_real_ddl"],
            },
        }
        if site_ai_package is not None:
            payload["site_ai_package"] = {
                "id": site_ai_package.id,
                "status": site_ai_package.status,
                "apex_hostname": site_ai_package.apex_hostname,
                "consecutive_successes": site_ai_package.consecutive_successes,
                "rewrite_failures": site_ai_package.rewrite_failures,
                "change_plan": site_ai_package.change_plan_json or {},
            }
            payload["review_surface"]["site_ai_ready_for_review"] = site_ai_package.status == "candidate"
        return payload


class SiteAiReviewService:
    def __init__(self, *, generation_service: SiteAiCrawlerGenerationService | None = None) -> None:
        self.generation_service = generation_service or SiteAiCrawlerGenerationService()

    def list_packages(self, db, *, status: str | None = None, limit: int = 50) -> dict[str, object]:
        query = db.query(SiteAiPackage)
        if status:
            query = query.filter(SiteAiPackage.status == status)
        rows = query.order_by(SiteAiPackage.id.desc()).limit(_bounded_limit(limit)).all()
        return {"items": [self._package_summary(db, package) for package in rows]}

    def request_generation(
        self,
        db,
        *,
        apex_domain_id: int | None = None,
        apex_hostname: str | None = None,
    ) -> dict[str, object]:
        return self.generation_service.request_generation_for_apex(
            db,
            apex_domain_id=apex_domain_id,
            apex_hostname=apex_hostname,
        )

    def package_review(self, db, *, package_id: int, url: str | None = None) -> dict[str, object]:
        package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
        if package is None:
            raise LookupError("site AI package not found")
        stage = _review_stage(package)
        rows = self._records_for_review(db, package=package, stage=stage, url=url)
        records = [_record_payload(row) for row in rows]
        return {
            "package": self._package_summary(db, package),
            "trial": self._latest_trial_payload(db, package),
            "stage": stage,
            "manifest": package.manifest_json or {},
            "contract": package.contract_json or {},
            "change_plan": package.change_plan_json or {},
            "refusal": _refusal_payload(package),
            "failure_summary": package.failure_summary_json or {},
            "notes": read_package_assets(package.package_path),
            "global_assets": read_global_assets(),
            "records": records,
            "render_preview": self._render_preview(db, package=package, stage=stage, url=url, rows=rows),
            "script_behavior_summary": _script_behavior_summary(package),
            "autonomy_resource_plan": autonomy_resource_plan(package).review_payload(),
            "git": self._git_review_payload(db, package),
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

    def approve_package(self, db, *, package_id: int, review_note: str | None = None) -> dict[str, object]:
        package = approve_candidate_package(db, package_id=package_id, review_note=review_note)
        db.commit()
        return self.package_review(db, package_id=package.id)

    def reject_package(self, db, *, package_id: int, review_note: str | None = None) -> dict[str, object]:
        package = reject_candidate_package(db, package_id=package_id, review_note=review_note)
        db.commit()
        return self.package_review(db, package_id=package.id)

    def record_instruction(
        self,
        db,
        *,
        package_id: int,
        instruction: str,
        reviewer: str | None = None,
    ) -> dict[str, object]:
        package = record_human_instruction(
            db,
            package_id=package_id,
            instruction=instruction,
            reviewer=reviewer,
        )
        db.commit()
        return self.package_review(db, package_id=package.id)

    def rewrite_package(
        self,
        db,
        *,
        package_id: int,
        instruction: str | None = None,
    ) -> dict[str, object]:
        result = self.generation_service.rewrite_frozen_package(db, package_id=package_id, instruction=instruction)
        new_package_id = result.get("site_package_id")
        if isinstance(new_package_id, int):
            result["review"] = self.package_review(db, package_id=new_package_id)
        return result

    def update_asset(
        self,
        db,
        *,
        package_id: int | None,
        key: str,
        content: str,
        scope: str,
    ) -> dict[str, object]:
        text = str(content)
        if scope == "global":
            path = write_global_asset(key, text)
            return {"scope": scope, "key": key, "path": path, "content": text}
        if scope != "package" or package_id is None:
            raise ValueError("package asset updates require package_id")
        package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
        if package is None:
            raise LookupError("site AI package not found")
        path = write_package_asset(package.package_path, key, text)
        return {"scope": scope, "key": key, "path": path, "content": text}

    def record_production_review(
        self,
        db,
        *,
        package_id: int,
        decision: str,
        reviewer: str | None = None,
        note: str | None = None,
    ) -> dict[str, object]:
        package = record_production_review_decision(
            db,
            package_id=package_id,
            decision=decision,
            reviewer=reviewer,
            note=note,
        )
        db.commit()
        return self.package_review(db, package_id=package.id)

    def approve_autonomy(self, db, *, package_id: int, review_note: str | None = None) -> dict[str, object]:
        package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
        if package is None:
            raise LookupError("site AI package not found")
        resource_apply = apply_autonomy_resources(db, package=package)
        package = approve_autonomous_package(db, package_id=package_id, review_note=review_note, resource_apply=resource_apply)
        db.commit()
        review = self.package_review(db, package_id=package.id)
        review["autonomy_resource_apply"] = resource_apply
        return review

    def check_autonomy_storage(self, db, *, package_id: int) -> dict[str, object]:
        package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
        if package is None:
            raise LookupError("site AI package not found")
        result = enforce_autonomy_storage_limit(db, package=package)
        db.commit()
        return result

    def run_autonomy_once(self, db, *, package_id: int) -> dict[str, object]:
        package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
        if package is None:
            raise LookupError("site AI package not found")
        result = run_autonomous_once(db, package=package)
        db.commit()
        return result

    def _package_summary(self, db, package: SiteAiPackage) -> dict[str, object]:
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
            "approved_git_tag": package.approved_git_tag,
            "approved_git_commit": package.approved_git_commit,
            "production_success_count": package.production_success_count,
            "next_review_milestone": package.next_review_milestone,
            "review_checkpoint": package.review_checkpoint_json or {},
            "trial": self._latest_trial_payload(db, package),
        }

    def _latest_trial_payload(self, db, package: SiteAiPackage) -> dict[str, object] | None:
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
        self,
        db,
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
        self,
        db,
        *,
        package: SiteAiPackage,
        stage: str,
        url: str | None,
        rows: list[SiteAiRecordView],
    ) -> dict[str, object]:
        if url:
            try:
                if stage == PRODUCTION_STAGE:
                    assert_approved_package_runtime(package)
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

    def _git_review_payload(self, db, package: SiteAiPackage) -> dict[str, object]:
        previous = (
            db.query(SiteAiPackage)
            .filter(
                SiteAiPackage.apex_domain_id == package.apex_domain_id,
                SiteAiPackage.status.in_(("approved", "autonomous", "frozen")),
                SiteAiPackage.approved_git_tag.isnot(None),
                SiteAiPackage.id != package.id,
            )
            .order_by(SiteAiPackage.approved_at.desc(), SiteAiPackage.id.desc())
            .first()
        )
        base_ref = previous.approved_git_tag if previous is not None else package.approved_git_tag
        return {
            "candidate_git_ref": package.candidate_git_ref,
            "approved_git_tag": package.approved_git_tag,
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
    return PRODUCTION_STAGE if package.status in {"approved", "autonomous"} else STAGING_STAGE


def _script_behavior_summary(package: SiteAiPackage) -> dict[str, object]:
    manifest = package.manifest_json if isinstance(package.manifest_json, dict) else {}
    contract = package.contract_json if isinstance(package.contract_json, dict) else {}
    storage_policy = manifest.get("storage_policy") if isinstance(manifest.get("storage_policy"), dict) else {}
    routes = contract.get("routes") if isinstance(contract.get("routes"), list) else []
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
        "route_names": [str(route.get("name")) for route in routes if isinstance(route, dict) and route.get("name")],
        "route_patterns": [
            pattern
            for route in routes
            if isinstance(route, dict)
            for pattern in route.get("url_patterns", [])
            if isinstance(pattern, str)
        ],
        "trial_required_consecutive_successes": _trial_success_requirement(manifest),
        "change_plan": package.change_plan_json or {},
    }


def _bounded_limit(value: int) -> int:
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return 50
    return max(1, min(limit, 200))


def _trial_success_requirement(manifest: dict[str, object]) -> int:
    trial_policy = manifest.get("trial_policy")
    if not isinstance(trial_policy, dict):
        return 10
    value = trial_policy.get("required_consecutive_successes", 10)
    return value if isinstance(value, int) and not isinstance(value, bool) else 10


def _frontier_runner_from_env() -> FrontierRunner:
    return FrontierRunner()


archive_service = ArchiveService(frontier_runner=_frontier_runner_from_env())
generated_script_file_service = GeneratedScriptFileService()
generated_script_workflow = GeneratedScriptWorkflow(
    archive_service=archive_service,
)
route_package_service = RoutePackageService()
review_dashboard_service = ReviewDashboardService()
search_service = SearchService()
script_governance_service = ScriptGovernanceService()
script_template_service = ScriptTemplateService()
site_ai_review_service = SiteAiReviewService()
topic_review_service = TopicReviewService()
topic_learning_service = TopicLearningService()
ScriptGovernanceError = ScriptHelperError

__all__ = [
    "archive_service",
    "generated_script_file_service",
    "generated_script_workflow",
    "review_dashboard_service",
    "route_package_service",
    "search_service",
    "ScriptGovernanceError",
    "script_governance_service",
    "script_template_service",
    "site_ai_review_service",
    "topic_learning_service",
    "topic_review_service",
]
