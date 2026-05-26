from __future__ import annotations

"""Shared API-layer runtime singletons.

Route modules should import orchestration objects from here so the HTTP layer
shares one composition point instead of instantiating its own service objects.
"""

import os
from pathlib import Path

from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.generated_benchmarks import GeneratedScriptBenchmarkDatasetService
from webarchiver.application.generated_runs import GeneratedScriptRunService
from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService
from webarchiver.application.generated_workflow import GeneratedScriptWorkflow
from webarchiver.db.models import CrawlerScript
from webarchiver.route_packages.service import RoutePackageService
from webarchiver.router_admin import get_router_map, relative_script_path
from webarchiver.search.service import search_captures, summarize_search_facets
from webarchiver.topic_learning import TopicLearningService
from webarchiver.topic_review import TopicReviewService
from webarchiver.application.script_generation import (
    generate_script_file,
    get_generated_scripts_dir,
    register_generated_script,
)
from webarchiver.script_helpers import ScriptHelperError, can_enable_real_ddl, get_script_trial_summary, review_script
from webarchiver.script_loader import load_script_module


class RouterService:
    def get_router_map(self) -> dict[str, str]:
        return get_router_map()

    def preview_router_mapping(self, apex_domain: str) -> dict[str, object]:
        mapping = self.get_router_map()
        normalized = apex_domain.strip().lower()
        return {"apex_domain": normalized, "script_path": mapping.get(normalized), "mapped": normalized in mapping}


class SearchService:
    def search_captures(self, db, *, query_text: str, **kwargs) -> list[dict]:
        return search_captures(db, query_text=query_text, **kwargs)

    def summarize_search_facets(self, items: list[dict]) -> dict[str, list[dict[str, object]]]:
        return summarize_search_facets(items)


class ScriptTemplateService:
    def create_script_template(self, db, *, name: str, module_capture_transport: str, script_tables: list[str] | None) -> dict[str, object]:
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

    def get_router_map(self) -> dict[str, str]:
        return get_router_map()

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
        router_map = get_router_map()
        rel = relative_script_path(str(path))
        mapped_domains = [domain for domain, target in router_map.items() if target == rel]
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
            "relative_script_path": rel,
            "mapped_domains": mapped_domains,
            "source": source,
            "logic_summary": logic_summary,
            "review_summary": {
                "mapped_domain_count": len(mapped_domains),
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
    def relative_script_path(self, script_path: str) -> str:
        return relative_script_path(script_path)

    def get_router_map(self) -> dict[str, str]:
        return get_router_map()

    def get_script_trial_summary(self, db, script_id: int) -> dict[str, object]:
        return get_script_trial_summary(db, script_id)

    def build_review_dashboard(self, db, script_id: int) -> dict[str, object]:
        script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
        if script is None:
            raise LookupError("script not found")
        router_map = self.get_router_map()
        rel = self.relative_script_path(script.script_path)
        mapped_domains = [domain for domain, target in router_map.items() if target == rel]
        source = Path(script.script_path).read_text(encoding="utf-8") if Path(script.script_path).exists() else None
        logic_summary = {
            "thread_bias": bool(source and ("/thread/" in source or "/topic/" in source)),
            "article_bias": bool(source and ("/post/" in source or "/article/" in source)),
            "tag_bias": bool(source and "/tag/" in source),
            "archive_bias": bool(source and "/archive/" in source),
        }
        trial_summary = self.get_script_trial_summary(db, script_id)
        return {
            "script": {
                "id": script.id,
                "script_path": script.script_path,
                "status": script.status.value,
                "is_active": script.is_active,
                "reviewed_at": script.reviewed_at.isoformat() if script.reviewed_at else None,
                "review_note": script.review_note,
            },
            "router": {
                "mapped_domains": mapped_domains,
                "mapped_domain_count": len(mapped_domains),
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


def _env_bool(name: str, *, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def _frontier_runner_from_env() -> FrontierRunner:
    return FrontierRunner(
        allow_runtime_projection_fallback=_env_bool(
            "WEBARCHIVER_FRONTIER_RUN_NEXT_ALLOW_RUNTIME_PROJECTION_FALLBACK",
            default=False,
        )
    )


archive_service = ArchiveService(frontier_runner=_frontier_runner_from_env())
generated_script_benchmark_dataset_service = GeneratedScriptBenchmarkDatasetService()
generated_script_file_service = GeneratedScriptFileService()
generated_script_run_service = GeneratedScriptRunService()
generated_site_crawler_service = GeneratedSiteCrawlerService()
generated_script_workflow = GeneratedScriptWorkflow(
    archive_service=archive_service,
    benchmark_dataset_service=generated_script_benchmark_dataset_service,
)
route_package_service = RoutePackageService()
router_service = RouterService()
review_dashboard_service = ReviewDashboardService()
search_service = SearchService()
script_governance_service = ScriptGovernanceService()
script_template_service = ScriptTemplateService()
topic_review_service = TopicReviewService()
topic_learning_service = TopicLearningService()
ScriptGovernanceError = ScriptHelperError

__all__ = [
    "archive_service",
    "generated_script_benchmark_dataset_service",
    "generated_script_file_service",
    "generated_script_run_service",
    "generated_site_crawler_service",
    "generated_script_workflow",
    "review_dashboard_service",
    "route_package_service",
    "router_service",
    "search_service",
    "ScriptGovernanceError",
    "script_governance_service",
    "script_template_service",
    "topic_learning_service",
    "topic_review_service",
]
