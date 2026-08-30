from __future__ import annotations

import ast
from collections import defaultdict
import shlex
import tomllib
from pathlib import Path

from tests.contract.repository_structure_support import ROOT, parse_python


def test_python_tests_use_one_importlib_collection_rule() -> None:
    tests_root = ROOT / "tests"
    support_modules = {
        "tests/contract/import_graph.py",
        "tests/contract/repository_structure_support.py",
        "tests/helpers/learning_rpc_targets.py",
        "tests/helpers/postgres_learning_worker.py",
        "tests/helpers/process_targets.py",
        "tests/unit/db/schema_support.py",
        "tests/unit/execution_gates/support.py",
        "tests/unit/site_ai/authoring/audit_support.py",
        "tests/unit/site_ai/source/support.py",
        "tests/unit/site_ai/workflow/runner/support.py",
        "tests/unit/site_ai/authoring/agents/codex/support.py",
        "tests/unit/site_ai/authoring/tools/broker/support.py",
        "tests/unit/site_ai/authoring/visibility/audit_contract.py",
        "tests/unit/site_ai/authoring/visibility/rollout_support.py",
        "tests/integration/site_ai/workflow/delete/support.py",
    }
    uncollectable_test_modules: list[str] = []

    for directory in sorted(path for path in tests_root.rglob("*") if path.is_dir()):
        python_files = tuple(directory.glob("*.py"))
        uncollectable_test_modules.extend(
            str(path.relative_to(ROOT))
            for path in python_files
            if path.name not in {"__init__.py", "conftest.py"}
            and str(path.relative_to(ROOT)) not in support_modules
            and not path.name.startswith("test_")
        )

    assert uncollectable_test_modules == []

    # The root is an import anchor for explicit test-support modules. Nested
    # directories rely exclusively on pytest's importlib collection mode.
    assert (tests_root / "__init__.py").is_file()
    assert [
        str(path.relative_to(ROOT))
        for path in tests_root.rglob("__init__.py")
        if path.parent != tests_root
    ] == []

    postgres_fixtures = {
        "postgres_database_name",
        "postgres_engine",
        "postgres_database_engine",
        "postgres_session_factory",
        "postgres_session",
    }
    postgres_fixture_consumers: list[str] = []
    for path in (tests_root / "unit").rglob("*.py"):
        tree = parse_python(path)
        if any(
            argument.arg in postgres_fixtures
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            for argument in (
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
            )
        ):
            postgres_fixture_consumers.append(str(path.relative_to(ROOT)))
    assert postgres_fixture_consumers == []

    mixed_integration_modules: list[str] = []
    for path in (tests_root / "integration").rglob("test*.py"):
        tree = parse_python(path)
        functions = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

        def depends_on_postgres(name: str, seen: set[str]) -> bool:
            if name in postgres_fixtures:
                return True
            if name in seen or name not in functions:
                return False
            seen.add(name)
            function = functions[name]
            return any(
                depends_on_postgres(argument.arg, seen)
                for argument in (
                    *function.args.posonlyargs,
                    *function.args.args,
                    *function.args.kwonlyargs,
                )
            )

        tests = {name for name in functions if name.startswith("test_")}
        postgres_tests = {name for name in tests if depends_on_postgres(name, set())}
        if postgres_tests and postgres_tests != tests:
            mixed_integration_modules.append(str(path.relative_to(ROOT)))

    assert mixed_integration_modules == []

    root_conftest = tests_root / "conftest.py"
    integration_conftest = tests_root / "integration/conftest.py"
    assert integration_conftest.is_file()
    root_tree = parse_python(root_conftest)
    integration_text = integration_conftest.read_text(encoding="utf-8")
    integration_tree = ast.parse(integration_text, filename=str(integration_conftest))
    root_definitions = {
        node.name
        for node in root_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    integration_definitions = {
        node.name
        for node in integration_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert root_definitions.isdisjoint(postgres_fixtures)
    assert postgres_fixtures <= integration_definitions
    assert "pytest.mark.integration" in integration_text

    with (ROOT / "pyproject.toml").open("rb") as pyproject_file:
        pytest_options = tomllib.load(pyproject_file)["tool"]["pytest"]["ini_options"]
    addopts = shlex.split(pytest_options["addopts"])
    assert "--strict-markers" in addopts
    assert "--import-mode=importlib" in addopts


def test_python_test_modules_have_collision_free_import_and_node_ids() -> None:
    """Keep importlib collection deterministic when basenames repeat."""
    tests_root = ROOT / "tests"
    module_paths: dict[str, Path] = {}
    basename_paths: defaultdict[str, list[Path]] = defaultdict(list)
    node_ids: set[str] = set()

    for path in sorted(tests_root.rglob("test_*.py")):
        relative = path.relative_to(ROOT)
        module_name = ".".join(relative.with_suffix("").parts)
        assert module_name not in module_paths, (
            f"duplicate test module import name: {module_name}"
        )
        module_paths[module_name] = path
        basename_paths[path.name].append(path)

        tree = parse_python(path)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test_"):
                continue
            node_id = f"{module_name}::{node.name}"
            assert node_id not in node_ids, f"duplicate pytest node id: {node_id}"
            node_ids.add(node_id)

    # Repeated basenames are valid in importlib mode because the full owned
    # path participates in the module and node identity.
    for basename, paths in basename_paths.items():
        if len(paths) < 2:
            continue
        owned_paths = {str(path.relative_to(tests_root)) for path in paths}
        assert len(owned_paths) == len(paths), f"ambiguous test basename: {basename}"
