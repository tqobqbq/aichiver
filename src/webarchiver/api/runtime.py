from __future__ import annotations

"""API composition root.

The heavy service adapters live in focused runtime_* modules; this file only wires
shared singletons so route modules keep a single import boundary.
"""

from webarchiver.api.runtime_review import ReviewDashboardService
from webarchiver.api.runtime_scripts import (
    GeneratedScriptFileService,
    ScriptGovernanceError,
    ScriptGovernanceService,
    ScriptTemplateService,
)
from webarchiver.api.runtime_search import SearchService
from webarchiver.api.runtime_site_ai import SiteAiReviewService
from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.topic_review import TopicReviewService


def _frontier_runner_from_env() -> FrontierRunner:
    return FrontierRunner()


def refresh_restart_bound_services() -> None:
    """Rebuild construction-time services after startup settings activation."""

    archive_service.frontier_runner = _frontier_runner_from_env()


archive_service = ArchiveService(frontier_runner=_frontier_runner_from_env())
generated_script_file_service = GeneratedScriptFileService()
review_dashboard_service = ReviewDashboardService()
search_service = SearchService()
script_governance_service = ScriptGovernanceService()
script_template_service = ScriptTemplateService()
site_ai_review_service = SiteAiReviewService()
topic_review_service = TopicReviewService()

__all__ = [
    "archive_service",
    "generated_script_file_service",
    "review_dashboard_service",
    "refresh_restart_bound_services",
    "search_service",
    "ScriptGovernanceError",
    "script_governance_service",
    "script_template_service",
    "site_ai_review_service",
    "topic_review_service",
]
