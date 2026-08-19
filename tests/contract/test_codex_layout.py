from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODEX_ROOT = ROOT / "src/aichiver/site_ai/authoring/agents/codex"


def test_codex_has_one_canonical_owner_layout() -> None:
    assert (ROOT / "src/aichiver/site_ai/agent_codex.py").exists() is False
    assert {path.name for path in CODEX_ROOT.glob("*.py")} == {
        "__init__.py",
        "errors.py",
        "home.py",
        "native_runtime.py",
        "permissions.py",
        "policy.py",
        "private_storage.py",
        "provider.py",
        "stream_budget.py",
        "telemetry.py",
        "turn.py",
    }


def test_codex_leaves_do_not_import_turn_or_each_other_backwards() -> None:
    for filename in (
        "errors.py",
        "policy.py",
        "private_storage.py",
        "provider.py",
        "native_runtime.py",
        "home.py",
        "permissions.py",
        "stream_budget.py",
        "telemetry.py",
    ):
        module = ast.parse((CODEX_ROOT / filename).read_text(encoding="utf-8"))
        imports = [
            node
            for node in ast.walk(module)
            if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        imported_modules = {
            node.module or "" for node in imports if isinstance(node, ast.ImportFrom)
        }
        imported_names = {
            alias.name
            for node in imports
            for alias in node.names
            if isinstance(node, ast.ImportFrom)
        }
        assert not any(
            module_name.endswith(".turn") for module_name in imported_modules
        )
        assert "turn" not in imported_names


def test_codex_turn_is_orchestration_sized() -> None:
    line_count = len((CODEX_ROOT / "turn.py").read_text(encoding="utf-8").splitlines())
    assert line_count < 1800


def test_atomic_private_write_has_one_canonical_owner() -> None:
    definitions: dict[str, set[str]] = {}
    for path in CODEX_ROOT.glob("*.py"):
        module = ast.parse(path.read_text(encoding="utf-8"))
        definitions[path.name] = {
            node.name
            for node in module.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }

    owners = [
        filename
        for filename, names in definitions.items()
        if "atomic_private_write" in names
    ]
    assert owners == ["private_storage.py"]
    assert all(
        "_atomic_private_write" not in path.read_text(encoding="utf-8")
        for path in CODEX_ROOT.glob("*.py")
    )
