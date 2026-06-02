import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


PRIMARY_ORCHESTRATION_TESTS = {
    "tests/unit/test_service.py": "from webarchiver.application.archive_service import ArchiveService",
    "tests/unit/test_script_service.py": "from webarchiver.application.script_execution import ScriptExecutionService",
    "tests/unit/test_frontier_runner.py": "from webarchiver.application.frontier import FrontierRunner",
    "tests/unit/test_generated_workflow.py": "from webarchiver.site_ai.generated_workflow import GeneratedScriptWorkflow",
    "tests/unit/test_generated_workflow_metadata.py": "from webarchiver.site_ai.generated_workflow import GeneratedScriptWorkflow",
    "tests/unit/test_route_package_e2e.py": "from webarchiver.application.script_execution import ScriptExecutionService",
}

FORBIDDEN_PRIMARY_TEST_IMPORTS = (
    "from webarchiver.service import ArchiveService",
    "from webarchiver.script_service import ScriptExecutionService",
    "from webarchiver.frontier_runner import FrontierRunner",
    "from webarchiver.generated_workflow import GeneratedScriptWorkflow",
)


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_api_route_modules_prefer_shared_api_runtime_and_readiness_uses_application_frontier() -> None:
    assert "from webarchiver.api.runtime import archive_service" in _read(
        "src/webarchiver/api/routes_captures.py"
    )
    assert "from webarchiver.api.runtime import archive_service" in _read(
        "src/webarchiver/api/routes_executions.py"
    )
    assert "from webarchiver.api.runtime import archive_service" in _read(
        "src/webarchiver/api/routes_frontier.py"
    )
    assert "from webarchiver.api.runtime import archive_service" in _read(
        "src/webarchiver/api/routes_overview.py"
    )
    scripts_route = _read("src/webarchiver/api/routes_scripts.py")
    assert "from webarchiver.api.runtime import" in scripts_route
    assert "archive_service" in scripts_route
    assert "script_governance_service" in scripts_route
    assert not (ROOT / "src/webarchiver/api/routes_router.py").exists()
    assert "from webarchiver.api.runtime import review_dashboard_service" in _read(
        "src/webarchiver/api/routes_review_dashboard.py"
    )
    assert "from webarchiver.api.runtime import search_service" in _read(
        "src/webarchiver/api/routes_search.py"
    )
    assert "from webarchiver.api.runtime import script_template_service" in _read(
        "src/webarchiver/api/routes_script_templates.py"
    )
    assert "from webarchiver.api.runtime import route_package_service" in _read(
        "src/webarchiver/api/routes_route_packages.py"
    )
    generated_scripts_route = _read("src/webarchiver/api/routes_generated_scripts.py")
    assert "from webarchiver.api.runtime import" in generated_scripts_route
    assert "generated_script_workflow" in generated_scripts_route
    assert "generated_script_file_service" in generated_scripts_route
    assert "from webarchiver.application.frontier import FrontierRunner" in _read(
        "src/webarchiver/application/readiness.py"
    )
    assert not (ROOT / "src/webarchiver/api/routes_workspaces.py").exists()


def test_primary_orchestration_tests_use_application_imports() -> None:
    for relative_path, expected_import in PRIMARY_ORCHESTRATION_TESTS.items():
        source = _read(relative_path)
        assert expected_import in source, f"{relative_path} should import {expected_import}"
        for forbidden_import in FORBIDDEN_PRIMARY_TEST_IMPORTS:
            assert forbidden_import not in source, (
                f"{relative_path} should not import {forbidden_import}"
            )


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
from webarchiver.application.frontier import FrontierRunner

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


def test_application_modules_do_not_import_root_compatibility_orchestration() -> None:
    application_files = [
        "src/webarchiver/application/archive_service.py",
        "src/webarchiver/application/script_execution.py",
        "src/webarchiver/application/frontier.py",
        "src/webarchiver/site_ai/generated_workflow.py",
    ]
    forbidden_imports = (
        "from webarchiver.service import",
        "from webarchiver.script_service import",
        "from webarchiver.frontier_runner import",
        "from webarchiver.generated_workflow import",
    )
    for relative_path in application_files:
        source = _read(relative_path)
        for forbidden_import in forbidden_imports:
            assert forbidden_import not in source, (
                f"{relative_path} should not import {forbidden_import}"
            )


def test_site_ai_keeps_only_mainline_three_lifecycle_modules() -> None:
    site_ai_files = {path.name for path in (ROOT / "src/webarchiver/site_ai").glob("*.py")}

    assert {
        "base.py",
        "codex_config.py",
        "domain_analysis.py",
        "generated_policy.py",
        "generated_spec.py",
        "prompts.py",
        "script_generator.py",
        "site_structure.py",
    }.isdisjoint(site_ai_files)
    assert not (ROOT / "src/webarchiver/site_ai/providers").exists()


def test_ai_package_does_not_import_site_ai_mainline() -> None:
    for path in (ROOT / "src/webarchiver/ai").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "webarchiver.site_ai" not in source, f"{path} should not import site_ai"


def test_mainline_two_online_model_lives_in_ai_package() -> None:
    assert (ROOT / "src/webarchiver/ai/online_model.py").exists()
    assert not (ROOT / "src/webarchiver/candidate_discovery/online_model.py").exists()
    assert "from webarchiver.ai.online_model import" in _read("src/webarchiver/application/frontier.py")
