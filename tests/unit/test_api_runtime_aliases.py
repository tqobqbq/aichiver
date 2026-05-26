from pathlib import Path

from webarchiver.api import runtime
from webarchiver.api import (
    routes_captures,
    routes_executions,
    routes_frontier,
    routes_generated_scripts,
    routes_overview,
    routes_review_dashboard,
    routes_route_packages,
    routes_router,
    routes_script_templates,
    routes_scripts,
    routes_search,
)


ROOT = Path(__file__).resolve().parents[2]


def test_route_modules_share_api_runtime_archive_service() -> None:
    assert routes_captures.service is runtime.archive_service
    assert routes_executions.service is runtime.archive_service
    assert routes_frontier.service is runtime.archive_service
    assert routes_overview.service is runtime.archive_service
    assert routes_scripts.service is runtime.archive_service
    assert routes_scripts.governance_service is runtime.script_governance_service


def test_frontier_runner_from_env_disables_runtime_projection_fallback_by_default(
    monkeypatch,
) -> None:
    monkeypatch.delenv(
        "WEBARCHIVER_FRONTIER_RUN_NEXT_ALLOW_RUNTIME_PROJECTION_FALLBACK",
        raising=False,
    )

    runner = runtime._frontier_runner_from_env()

    assert runner.allow_runtime_projection_fallback is False


def test_frontier_runner_from_env_can_enable_runtime_projection_fallback_for_legacy_compatibility(
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_FRONTIER_RUN_NEXT_ALLOW_RUNTIME_PROJECTION_FALLBACK",
        "true",
    )

    runner = runtime._frontier_runner_from_env()

    assert runner.allow_runtime_projection_fallback is True


def test_generated_scripts_route_shares_api_runtime_workflow() -> None:
    assert routes_generated_scripts.workflow is runtime.generated_script_workflow
    assert routes_generated_scripts.file_service is runtime.generated_script_file_service
    assert routes_generated_scripts.run_service is runtime.generated_script_run_service


def test_generated_script_workflow_shares_api_runtime_archive_service() -> None:
    assert runtime.generated_script_workflow.archive_service is runtime.archive_service


def test_search_route_shares_api_runtime_search_service() -> None:
    assert routes_search.service is runtime.search_service


def test_script_templates_route_shares_api_runtime_script_template_service() -> None:
    assert routes_script_templates.service is runtime.script_template_service


def test_route_packages_route_shares_api_runtime_route_package_service() -> None:
    assert routes_route_packages.service is runtime.route_package_service


def test_router_route_shares_api_runtime_router_service() -> None:
    assert routes_router.service is runtime.router_service


def test_review_dashboard_route_shares_api_runtime_review_dashboard_service() -> None:
    assert routes_review_dashboard.service is runtime.review_dashboard_service


def test_workspace_route_module_is_removed() -> None:
    assert not (ROOT / "src/webarchiver/api/routes_workspaces.py").exists()
