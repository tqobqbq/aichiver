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
            dependencies = [
                argument.arg
                for argument in (
                    *function.args.posonlyargs,
                    *function.args.args,
                    *function.args.kwonlyargs,
                )
            ]
            dependencies.extend(
                node.args[0].value
                for node in ast.walk(function)
                if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "request"
                and node.func.attr == "getfixturevalue"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            )
            return any(
                depends_on_postgres(dependency, seen) for dependency in dependencies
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
