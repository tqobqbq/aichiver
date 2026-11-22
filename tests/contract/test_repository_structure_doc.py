"""Documents may only name test files and relative targets that exist."""

from __future__ import annotations

import re

from tests.contract.repository_structure_support import ROOT

TEST_FILE_RE = re.compile(r"test_[A-Za-z0-9_]+\.py")
LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)]+)\)")
OPERATIONAL_DOCS = (
    "docs/architecture.md",
    "docs/g1-single-url-archive.md",
    "docs/g2-topic-frontier-loop.md",
    "docs/g4-integrated-run-topic.md",
    "docs/setup-local.md",
    "docs/rollout.md",
)


def test_operational_docs_only_name_existing_test_files() -> None:
    test_names = {path.name for path in (ROOT / "tests").rglob("test_*.py")}
    missing: list[str] = []
    for doc in OPERATIONAL_DOCS:
        text = (ROOT / doc).read_text(encoding="utf-8")
        for name in TEST_FILE_RE.findall(text):
            if name not in test_names:
                missing.append(f"{doc}: {name}")

    assert missing == []


def test_current_markdown_relative_links_resolve() -> None:
    # Dated reports cite the checkout inspected for that report.
    documents = (ROOT / "README.md", *(path for path in (ROOT / "docs").rglob("*.md")
                                      if not re.match(r"\d{4}-\d{2}-\d{2}-", path.name)))
    missing: list[str] = []

    for document in documents:
        text = document.read_text(encoding="utf-8")
        for match in LINK_RE.finditer(text):
            raw = match.group(1).strip()
            if raw.startswith("<") and raw.endswith(">"):
                raw = raw[1:-1]
            target = raw.split(maxsplit=1)[0]
            if target.startswith(("http://", "https://", "mailto:", "#", "data:")):
                continue
            target = target.split("#", 1)[0]
            if not target:
                continue
            if not (document.parent / target).resolve(strict=False).exists():
                line = text.count("\n", 0, match.start()) + 1
                missing.append(f"{document.relative_to(ROOT)}:{line}: {target}")

    assert missing == []
