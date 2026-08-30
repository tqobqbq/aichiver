from __future__ import annotations

from tests.contract.repository_structure_support import ROOT


def test_repository_structure_defines_the_canonical_ownership_roots() -> None:
    structure = (ROOT / "docs/repository-structure.md").read_text(encoding="utf-8")
    for owner in (
        "api",
        "application",
        "composition",
        "db",
        "capture",
        "replay",
        "execution_gates",
        "learning",
        "site_ai",
        "storage",
    ):
        assert f"`{owner}" in structure or f"{owner}/" in structure
