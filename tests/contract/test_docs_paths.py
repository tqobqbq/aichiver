"""Every repository path named by a contract document has to exist."""

from __future__ import annotations

import re

from tests.contract.repository_structure_support import CONTRACT_DOCS, ROOT

REFERENCE_PATTERN = re.compile(
    r"(?:src/aichiver|src/site_package_sdk|docs)/[A-Za-z0-9_./-]+"
)


def test_contract_documents_exist() -> None:
    assert [doc for doc in CONTRACT_DOCS if not (ROOT / doc).is_file()] == []


def test_contract_documents_name_existing_repository_paths() -> None:
    missing: list[str] = []
    for document in CONTRACT_DOCS:
        text = (ROOT / document).read_text(encoding="utf-8")
        for reference in sorted(set(REFERENCE_PATTERN.findall(text))):
            normalized = reference.rstrip("/.,;:)")
            if not (ROOT / normalized).exists():
                missing.append(f"{document}: {normalized}")

    assert missing == []
