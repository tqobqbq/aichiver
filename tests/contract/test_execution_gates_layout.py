from __future__ import annotations

from tests.contract.repository_structure_support import ROOT


def test_execution_gates_have_one_canonical_layout() -> None:
    route_root = ROOT / "src/aichiver/execution_gates"
    assert {path.name for path in route_root.glob("*.py")} == {
        "__init__.py",
        "context.py",
        "models.py",
    }
    assert {path.name for path in (route_root / "admission").glob("*.py")} == {
        "__init__.py",
        "controller.py",
        "scope.py",
        "selection.py",
    }
    assert {path.name for path in (route_root / "gates").glob("*.py")} == {
        "__init__.py",
        "contracts.py",
        "models.py",
        "quarantine.py",
    }
    assert {path.name for path in (route_root / "gates/postgres").glob("*.py")} == {
        "__init__.py",
        "backend.py",
        "connection.py",
        "latch.py",
        "lease.py",
        "models.py",
        "transaction_fence.py",
    }
    for old_leaf in (
        "execution_context.py",
        "gates.py",
        "gates/memory.py",
        "routing.py",
        "postgres_gates.py",
        "url_policy.py",
    ):
        assert (route_root / old_leaf).exists() is False


def test_new_source_modules_use_owned_names() -> None:
    forbidden_names = {"common.py", "helpers.py", "manager.py", "misc.py", "utils.py"}
    violations = [
        str(path.relative_to(ROOT))
        for path in (ROOT / "src").rglob("*.py")
        if path.name in forbidden_names
    ]

    assert violations == []
