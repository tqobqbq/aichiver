from __future__ import annotations

import ast
import shlex
import tomllib

from tests.contract.repository_structure_support import ROOT, parse_python


def test_unit_and_integration_service_boundaries() -> None:
    tests_root = ROOT / "tests"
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
