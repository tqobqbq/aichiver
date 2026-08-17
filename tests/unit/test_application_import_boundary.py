from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_api_composition_mounts_only_fresh_operational_routers() -> None:
    source = _read("src/webarchiver/api/app.py")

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
        assert not (ROOT / "src/webarchiver/api" / f"{removed_module}.py").exists()


def test_archive_write_and_capture_read_boundaries_are_explicit() -> None:
    archive_route = _read("src/webarchiver/api/routes_archive.py")
    captures_route = _read("src/webarchiver/api/routes_captures.py")

    assert "ArchiveService" in archive_route
    assert "service.capture_url(" in archive_route
    assert "ArchiveCaptureService" not in archive_route
    assert 'prefix="/api/archive"' in archive_route
    assert "@router.post(" in archive_route
    assert '"/captures",' in archive_route
    assert 'prefix="/api/captures"' in captures_route
    assert "ArchiveCaptureService" not in captures_route
    assert "execute_with_script" not in archive_route + captures_route


def test_api_runtime_has_no_script_registry_or_legacy_review_services() -> None:
    source = _read("src/webarchiver/api/runtime.py")

    assert "class SiteAiRuntimeManager" in source
    assert "archive_service = ArchiveService" not in source
    assert "FrontierRunner()" not in source
    assert "topic_review_service = TopicReviewService" in source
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


def test_application_modules_do_not_import_removed_root_orchestration() -> None:
    application_files = (
        "src/webarchiver/application/archive_service.py",
        "src/webarchiver/application/frontier.py",
    )
    forbidden_imports = (
        "from webarchiver.service import",
        "from webarchiver.script_service import",
        "from webarchiver.frontier_runner import",
        "from webarchiver.generated_workflow import",
    )

    for relative_path in application_files:
        source = _read(relative_path)
        for forbidden_import in forbidden_imports:
            assert forbidden_import not in source


def test_ai_package_depends_only_on_reviewed_site_ai_substrate() -> None:
    reviewed_substrate = "webarchiver.site_ai.authoring_process_resources"
    for path in (ROOT / "src/webarchiver/ai").rglob("*.py"):
        source = path.read_text(encoding="utf-8").replace(reviewed_substrate, "")
        assert "webarchiver.site_ai" not in source
