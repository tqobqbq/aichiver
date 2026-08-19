from __future__ import annotations

import ast

from tests.contract.repository_structure_support import ROOT, parse_python


def test_db_models_and_schema_status_have_one_canonical_layout() -> None:
    db_root = ROOT / "src/aichiver/db"
    assert {path.name for path in db_root.glob("model_*.py")} == set()
    assert (db_root / "models.py").exists() is False
    assert {path.name for path in (db_root / "models").glob("*.py")} == {
        "__init__.py",
        "base.py",
        "captures.py",
        "codes.py",
        "console.py",
        "frontier.py",
        "site_ai.py",
    }
    assert (db_root / "schema_status.py").exists() is False
    assert {path.name for path in (db_root / "schema_status").glob("*.py")} == {
        "__init__.py",
        "constraints.py",
        "fingerprint.py",
        "indexes.py",
        "ownership.py",
        "report.py",
        "reset.py",
        "sequences.py",
        "tables.py",
    }


def test_api_routes_do_not_own_orm_queries_or_transactions() -> None:
    routes_root = ROOT / "src/aichiver/api/routes"
    forbidden_methods = {
        "add",
        "commit",
        "delete",
        "execute",
        "flush",
        "get",
        "query",
        "rollback",
    }
    violations: list[str] = []
    for path in routes_root.rglob("*.py"):
        tree = parse_python(path)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module is not None
                and node.module.startswith("aichiver.db.models")
            ):
                violations.append(f"{path.relative_to(ROOT)} imports {node.module}")
            if not isinstance(node, ast.Call) or not isinstance(
                node.func, ast.Attribute
            ):
                continue
            if (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id == "db"
                and node.func.attr in forbidden_methods
            ):
                violations.append(
                    f"{path.relative_to(ROOT)}:{node.lineno} calls db.{node.func.attr}"
                )

    assert violations == []


def test_api_has_one_canonical_feature_owned_layout() -> None:
    api_root = ROOT / "src/aichiver/api"
    routes_root = api_root / "routes"

    assert {path.name for path in api_root.glob("*.py")} == {
        "__init__.py",
        "app.py",
        "background.py",
        "deps.py",
        "failures.py",
        "inventory.py",
        "lifecycle.py",
        "pagination.py",
        "runtime.py",
    }
    assert {path.name for path in routes_root.glob("*.py")} == {
        "__init__.py",
        "captures.py",
        "crawl_plans.py",
        "domains.py",
        "executions.py",
        "frontend.py",
        "frontier.py",
        "overview.py",
        "package_render.py",
        "readiness.py",
        "replay.py",
        "search.py",
        "settings.py",
    }
    expected_packages = {
        "archive": {
            "__init__.py",
            "history.py",
            "identities.py",
            "routes.py",
            "schemas.py",
        },
        "learning": {"__init__.py", "topic_review.py"},
        "review": {"__init__.py", "human_labels.py"},
        "site_ai": {
            "__init__.py",
            "candidates.py",
            "deletion.py",
            "dependencies.py",
            "jobs.py",
            "packages.py",
            "schemas.py",
        },
        "tables": {
            "__init__.py",
            "filtering.py",
            "routes.py",
            "serialization.py",
        },
    }
    for package, expected in expected_packages.items():
        assert {path.name for path in (routes_root / package).glob("*.py")} == expected

    for removed in (
        "background_maintenance.py",
        "keyset.py",
        "route_inventory.py",
        "routes/archive.py",
        "routes/human_labels.py",
        "routes/site_ai.py",
        "routes/tables.py",
        "routes/topic_review.py",
    ):
        assert not (api_root / removed).exists()
