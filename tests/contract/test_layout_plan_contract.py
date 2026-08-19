from __future__ import annotations

from tests.contract.repository_structure_support import ROOT


def test_layout_plans_define_the_canonical_ownership_roots() -> None:
    plan = (ROOT / "docs/code-file-relayout-plan.md").read_text(encoding="utf-8")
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
        assert f"`{owner}" in plan or f"{owner}/" in plan
