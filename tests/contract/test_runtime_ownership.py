"""Static completion gates for the runtime's product ownership boundaries."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_runtime_is_owned_by_serve_or_disposable_authoring_checks() -> None:
    constructors = []
    for path in (ROOT / "src/aichiver").rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "PackageRuntime":
                constructors.append(path.relative_to(ROOT).as_posix())
    assert sorted(constructors) == [
        "src/aichiver/app.py",
        "src/aichiver/authoring/candidate_validation.py",
        "src/aichiver/authoring/testing.py",
    ]


def test_capture_writer_is_owned_by_package_context_and_failure_receipts() -> None:
    consumers = []
    for path in (ROOT / "src/aichiver").rglob("*.py"):
        tree = ast.parse(path.read_text())
        if any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "CaptureWriter" for node in ast.walk(tree)):
            consumers.append(path.relative_to(ROOT).as_posix())
    assert sorted(consumers) == [
        "src/aichiver/packages/context/archive.py",
        "src/aichiver/packages/failure_receipts.py",
    ]


def test_live_cli_does_not_construct_or_import_an_application_runtime() -> None:
    for path in (ROOT / "src/aichiver/cli").rglob("*.py"):
        source = path.read_text()
        for forbidden in ("PackageRuntime", "build_app_resources", "build_execution_runtime", "build_coordinator_runtime"):
            assert forbidden not in source, path
