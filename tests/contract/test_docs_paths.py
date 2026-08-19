from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ACTIVE_DOCS = (
    "README.md",
    "docs/requirements-and-framework.md",
    "docs/architecture.md",
    "docs/persistence-principles.md",
    "docs/repository-structure.md",
    "docs/current-state-and-architecture-debt.md",
)
PATH_PATTERN = re.compile(
    r"(?:src/aichiver|src/aichiver_site_package_sdk|src/site_package_sdk|docs)"
    r"/[A-Za-z0-9_./-]+(?:\.py|\.md|/)?"
)


def test_active_document_paths_exist() -> None:
    missing: list[str] = []
    for relative_document in ACTIVE_DOCS:
        text = (ROOT / relative_document).read_text(encoding="utf-8")
        for reference in sorted(set(PATH_PATTERN.findall(text))):
            normalized = reference.rstrip("/.,;:)")
            if not (ROOT / normalized).exists():
                missing.append(f"{relative_document}: {normalized}")

    assert missing == []

