from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_api_composition_mounts_only_fresh_operational_routers() -> None:
    source = _read("src/aichiver/api/app.py")

    for router in (
        "archive_router",
        "captures_router",
        "crawl_plans_router",
        "frontier_router",
        "overview_router",
        "site_ai_router",
    ):
        assert f"app.include_router({router})" in source

    for removed_module in (
        "routes_generated_scripts",
        "routes_llm_jobs",
        "routes_review_dashboard",
        "routes_script_templates",
        "routes_scripts",
    ):
        assert removed_module not in source
        assert not (ROOT / "src/aichiver/api" / f"{removed_module}.py").exists()


def test_archive_write_and_capture_read_boundaries_are_explicit() -> None:
    archive_route = _read("src/aichiver/api/routes/archive/routes.py")
    captures_route = _read("src/aichiver/api/routes/captures.py")

    assert "ArchiveService" in archive_route
    assert "service.capture_url(" in archive_route
    assert "ArchiveCaptureService" not in archive_route
    assert 'prefix="/api/archive"' in archive_route
    assert "@router.post(" in archive_route
    assert '"/captures",' in archive_route
    assert 'prefix="/api/captures"' in captures_route
    assert "ArchiveCaptureService" not in captures_route
    assert "execute_with_script" not in archive_route + captures_route


def test_read_side_routes_delegate_orm_queries_to_application_owners() -> None:
    owners = {
        "src/aichiver/api/routes/archive/identities.py": (
            "aichiver.application.archive",
            "queries",
        ),
        "src/aichiver/api/routes/archive/history.py": (
            "aichiver.application.archive",
            "queries",
        ),
        "src/aichiver/api/routes/overview.py": (
            "aichiver.application.platform.overview",
        ),
        "src/aichiver/api/routes/captures.py": (
            "aichiver.application.archive",
            "queries",
        ),
        "src/aichiver/api/routes/domains.py": (
            "aichiver.application.domains",
            "service",
        ),
    }

    for relative_path, expected_imports in owners.items():
        source = _read(relative_path)
        assert all(name in source for name in expected_imports)
        assert ".query(" not in source
        assert ".execute(" not in source
        assert "sa.select(" not in source


def test_api_composition_has_independent_runtime_slots() -> None:
    source = _read("src/aichiver/composition/api.py")

    assert "class ApiRuntimeManager" in source
    assert "build_disabled_learning_runtime" in source
    assert "build_governance_runtime" in source
    assert "build_authoring_runtime" in source
    assert "build_execution_runtime" not in source
    for removed_name in (
        "generated_script_file_service",
        "review_dashboard_service",
        "script_governance_service",
        "script_template_service",
    ):
        assert removed_name not in source


def test_frontier_submodule_import_does_not_load_archive_storage_dependencies() -> None:
    script = """
import importlib.abc
import sys


class BlockBoto3(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "boto3" or fullname.startswith("boto3."):
            raise AssertionError("frontier import should not load boto3")
        return None


sys.meta_path.insert(0, BlockBoto3())
from aichiver.application.execution.frontier.runner import FrontierRunner

print(FrontierRunner.__name__)
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{ROOT / 'src'}{os.pathsep}{env.get('PYTHONPATH', '')}"

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "FrontierRunner"


def test_application_modules_do_not_import_removed_root_orchestration() -> None:
    application_files = (
        "src/aichiver/application/archive/service.py",
        "src/aichiver/application/execution/frontier/runner.py",
    )
    forbidden_imports = (
        "from aichiver.service import",
        "from aichiver.script_service import",
        "from aichiver.frontier_runner import",
        "from aichiver.generated_workflow import",
    )

    for relative_path in application_files:
        source = _read(relative_path)
        for forbidden_import in forbidden_imports:
            assert forbidden_import not in source


def test_operation_coordinators_depend_only_on_runtime_ports_and_protocol() -> None:
    coordinator_roots = (
        ROOT / "src/aichiver/application/execution",
        ROOT / "src/aichiver/site_ai/workflow/runner",
    )
    forbidden_modules = (
        "aichiver.site_ai.runtime.worker",
        "aichiver.site_ai.runtime.recovery",
        "aichiver.site_ai.runtime.settlement",
    )

    paths = tuple(
        path
        for root in coordinator_roots
        for path in root.rglob("*.py")
    )
    assert paths
    for path in paths:
        source = path.read_text(encoding="utf-8")
        for forbidden_module in forbidden_modules:
            assert forbidden_module not in source, path.relative_to(ROOT)

    frontier = _read("src/aichiver/application/execution/frontier/runner.py")
    periodic = _read("src/aichiver/application/execution/periodic/runner.py")
    assert "operation_executor: OperationExecutor" in frontier
    assert "rollover_fence: ProcessUrlRolloverFence" in frontier
    assert "operation_executor: OperationExecutor" in periodic
    assert "TrustedPackageWorker" not in frontier + periodic


def test_learning_package_does_not_import_site_ai() -> None:
    paths = tuple((ROOT / "src/aichiver/learning").rglob("*.py"))
    assert paths
    for path in paths:
        assert "aichiver.site_ai" not in path.read_text(encoding="utf-8")


def test_execution_gates_do_not_import_learning_implementation() -> None:
    paths = tuple((ROOT / "src/aichiver/execution_gates").rglob("*.py"))
    assert paths
    for path in paths:
        assert "aichiver.learning" not in path.read_text(encoding="utf-8")


def test_platform_readiness_does_not_probe_authoring_dependencies() -> None:
    source = _read("src/aichiver/application/platform/readiness.py")

    assert "aichiver.site_ai.authoring" not in source
    assert "build_sandbox_provider_status" not in source
    assert "build_authoring_provider_status" not in source
    assert "build_ai_provider_status" not in source


def test_readiness_route_uses_the_runtime_authoring_facade() -> None:
    source = _read("src/aichiver/api/routes/readiness.py")

    assert "runtime.authoring_preflight_snapshot()" in source
    assert "build_site_ai_agent_preflight" not in source
    assert "get_settings" not in source


def test_overview_dashboard_consumes_one_aggregated_operator_payload() -> None:
    api_source = _read("frontend/src/features/overview/api.ts")
    dashboard_source = _read("frontend/src/features/overview/OperatorDashboard.tsx")

    assert "'/api/overview/operator'" in api_source
    assert "overviewApi.operator" in dashboard_source
    assert "payload?.execution_readiness" in dashboard_source
    assert "payload?.runtime" in dashboard_source
    assert "payload?.site_ai" in dashboard_source
