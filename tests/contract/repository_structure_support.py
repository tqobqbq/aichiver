from __future__ import annotations

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CONTRACT_DOCS = (
    "README.md",
    "docs/requirements-and-framework.md",
    "docs/architecture.md",
    "docs/site-ai-package-runtime-contract.md",
    "docs/persistence-principles.md",
    "docs/repository-structure.md",
    "docs/current-state-and-architecture-debt.md",
)


def parse_python(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
