from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN_MODULE_PATHS = (
    "web" + "archiver",
    "WEB" + "ARCHIVER_",
    "aichiver." + "ai",
    "aichiver." + "scoring",
    "aichiver." + "candidate_discovery",
    "aichiver." + "route_packages",
    "aichiver.api." + "routes_",
    "aichiver.api." + "background_maintenance",
    "aichiver.api." + "keyset",
    "aichiver.api." + "route_inventory",
    "routes_" + "plugin",
    "aichiver.application." + "archive_capture",
    "aichiver.application." + "archive_service",
    "aichiver.application." + "capture_manifest",
    "aichiver.application." + "crawl_pool",
    "aichiver.application." + "frontier",
    "aichiver.application." + "readiness",
    "aichiver.application." + "routed_execution",
    "aichiver.application." + "runtime_settings",
    "aichiver.site_ai." + "agent_",
    "aichiver.site_ai." + "errors",
    "aichiver.site_ai." + "package_layout",
    "aichiver.site_ai." + "package_repository",
    "aichiver.site_ai." + "tool_",
    "aichiver.site_ai." + "mcp_",
    "aichiver.site_ai." + "package_tree",
    "aichiver.site_ai." + "workflow_state",
    "aichiver.site_ai.runtime." + "direct_",
    "aichiver.site_ai.runtime." + "production_entrypoint",
)


def test_production_tests_and_scripts_have_no_legacy_module_paths() -> None:
    this_file = Path(__file__).resolve()
    violations: list[str] = []
    for source_root in (ROOT / "src", ROOT / "tests", ROOT / "scripts"):
        for path in source_root.rglob("*.py"):
            if path.resolve() == this_file:
                continue
            text = path.read_text(encoding="utf-8")
            for marker in FORBIDDEN_MODULE_PATHS:
                if marker in text:
                    violations.append(f"{path.relative_to(ROOT)}: {marker}")

    assert violations == []


def test_active_docs_have_no_legacy_module_paths() -> None:
    migration_history = {
        ROOT / "docs/code-file-relayout-plan.md",
        ROOT / "docs/code-file-relayout-execution-plan.md",
        ROOT / "docs/code-file-relayout-execution-log.md",
    }
    documents = (ROOT / "README.md", *(ROOT / "docs").rglob("*.md"))
    violations: list[str] = []
    for path in documents:
        if path in migration_history:
            continue
        text = path.read_text(encoding="utf-8")
        for marker in FORBIDDEN_MODULE_PATHS:
            if marker in text:
                violations.append(f"{path.relative_to(ROOT)}: {marker}")

    assert violations == []


def test_removed_packages_and_large_module_leaves_do_not_exist() -> None:
    removed = (
        "site_ai",
        "src/web" + "archiver",
        "src/aichiver/ai",
        "src/aichiver/scoring",
        "src/aichiver/candidate_discovery",
        "src/aichiver/route_packages",
        "src/aichiver/site_ai/runtime/operations.py",
        "src/aichiver/site_ai/runtime/settlement.py",
        "src/aichiver/site_ai/runtime/frontend.py",
        "src/aichiver/site_ai/runtime/production_entrypoint.py",
        "src/aichiver/site_ai/authoring/tools/broker/service.py",
        "src/aichiver/site_ai/authoring/tools/broker/capabilities.py",
        "src/aichiver/site_ai/workflow/delete/service.py",
    )

    assert [path for path in removed if (ROOT / path).exists()] == []
