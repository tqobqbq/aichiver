from __future__ import annotations

import ast
from pathlib import Path

import aichiver_site_package_sdk
import site_package_sdk


ROOT = Path(__file__).resolve().parents[2]


def test_public_facade_matches_the_stable_implementation_surface() -> None:
    assert tuple(site_package_sdk.__all__) == tuple(aichiver_site_package_sdk.__all__)
    for name in site_package_sdk.__all__:
        assert getattr(site_package_sdk, name) is getattr(aichiver_site_package_sdk, name)


def test_public_facade_only_imports_the_sdk_implementation_package() -> None:
    path = ROOT / "src/site_package_sdk/__init__.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imported_roots = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }

    assert imported_roots == {"aichiver_site_package_sdk"}

