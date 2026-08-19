from __future__ import annotations

import ast
from pathlib import Path

from tests.contract.import_graph import import_edges
from tests.contract.repository_structure_support import ROOT, parse_python


SITE_AI_ROOT_DEBT: set[str] = set()


def test_site_ai_root_debt_is_exact_and_cannot_grow() -> None:
    root = ROOT / "src/aichiver/site_ai"
    actual = {path.name for path in root.glob("*.py") if path.name != "__init__.py"}

    assert actual == SITE_AI_ROOT_DEBT

    init_tree = parse_python(root / "__init__.py")
    assert len(init_tree.body) == 1
    assert ast.get_docstring(init_tree) is not None


def test_site_ai_workflow_and_console_have_one_canonical_layout() -> None:
    site_ai_root = ROOT / "src/aichiver/site_ai"
    for old_path in (
        "console_service.py",
        "delete_intent.py",
        "validation_feedback_codec.py",
        "workflow/delete.py",
        "workflow_state.py",
    ):
        assert (site_ai_root / old_path).exists() is False

    assert {path.name for path in (site_ai_root / "workflow/delete").glob("*.py")} == {
        "__init__.py",
        "assets.py",
        "coordinator.py",
        "models.py",
        "store.py",
    }
    assert {path.name for path in (site_ai_root / "console").glob("*.py")} == {
        "__init__.py",
        "contracts.py",
        "errors.py",
        "payloads.py",
        "queries.py",
        "service.py",
    }

    edges = import_edges()
    console_root = "aichiver.site_ai.console"
    service = f"{console_root}.service"
    queries = f"{console_root}.queries"
    payloads = f"{console_root}.payloads"
    assert {queries, payloads} <= edges[service]
    assert service not in edges[queries]
    assert service not in edges[payloads]
    assert queries not in edges[payloads]
    assert payloads not in edges[queries]
    assert (site_ai_root / "workflow/state.py").is_file()
    assert (site_ai_root / "workflow/feedback.py").is_file()


def test_site_ai_workflow_store_and_runner_have_one_canonical_layout() -> None:
    workflow_root = ROOT / "src/aichiver/site_ai/workflow"
    store_root = workflow_root / "store"
    runner_root = workflow_root / "runner"

    assert (workflow_root / "store.py").exists() is False
    assert (workflow_root / "workflow_store.py").exists() is False
    assert (store_root / "facade.py").exists() is False
    assert {path.name for path in store_root.glob("*.py")} == {
        "__init__.py",
        "claims.py",
        "models.py",
        "observations.py",
        "store.py",
        "transitions.py",
    }

    assert (runner_root / "facade.py").exists() is False
    assert {path.name for path in runner_root.glob("*.py")} == {
        "__init__.py",
        "claims.py",
        "cleanup.py",
        "generation.py",
        "models.py",
        "publication.py",
        "recovery.py",
        "reconciler.py",
        "runner.py",
        "validation.py",
    }


def test_site_ai_package_primitives_have_one_canonical_home() -> None:
    package_root = ROOT / "src/aichiver/site_ai/package"
    assert {path.name for path in package_root.glob("*.py")} == {
        "__init__.py",
        "asset_lock.py",
        "contract.py",
        "durability.py",
        "errors.py",
        "layout.py",
        "path_safety.py",
        "tree.py",
    }


def test_site_ai_source_stores_have_one_canonical_owned_layout() -> None:
    expected_layouts = {
        "candidates": {
            "__init__.py",
            "files.py",
            "lock.py",
            "maintenance.py",
            "metadata.py",
            "models.py",
            "publication.py",
            "reviews.py",
            "store.py",
            "workspace.py",
        },
        "releases": {
            "__init__.py",
            "files.py",
            "materialization.py",
            "models.py",
            "pointers.py",
            "store.py",
        },
        "repository": {
            "__init__.py",
            "errors.py",
            "lock.py",
            "maintenance.py",
            "models.py",
            "process.py",
            "publication.py",
            "refs.py",
            "store.py",
            "trees.py",
        },
    }
    source_root = ROOT / "src/aichiver/site_ai/source"
    assert {path.name for path in source_root.glob("*.py")} == {
        "__init__.py",
        "accepted.py",
        "contracts.py",
        "current.py",
        "errors.py",
        "release_integrity.py",
    }

    edges = import_edges()
    for package, expected_files in expected_layouts.items():
        package_root = source_root / package
        actual_files = {path.name for path in package_root.glob("*.py")}
        assert actual_files == expected_files, package

        module_root = f"aichiver.site_ai.source.{package}"
        store_module = f"{module_root}.store"
        leaf_modules = {
            f"{module_root}.{Path(filename).stem}"
            for filename in expected_files - {"__init__.py", "store.py"}
        }
        store_back_edges = sorted(
            module for module in leaf_modules if store_module in edges[module]
        )
        assert store_back_edges == []

    release_init = parse_python(source_root / "releases/__init__.py")
    imports = [node for node in release_init.body if isinstance(node, ast.ImportFrom)]
    assert len(imports) == 1
    assert imports[0].level == 1
    assert imports[0].module == "store"
    assert {alias.name for alias in imports[0].names} == {
        "PackageRelease",
        "PackageReleaseStore",
    }
