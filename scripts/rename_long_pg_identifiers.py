#!/usr/bin/env python3
"""One-shot rename: shorten PG identifiers > 63 chars in migrations/models/tests.

Strategy: each long ix_/uq_ name follows pattern ix_<long_table_name>_<cols>.
Replace the table-name portion with an abbreviation. Table names themselves
stay full (ORM mapping unchanged).
"""
from __future__ import annotations
import pathlib
import re
import sys

# Mapping: full table-name portion -> abbreviation
RENAMES: dict[str, str] = {
    "generated_site_crawler_payload_similarity_verifications": "gscpsv",
    "generated_site_crawler_payload_extraction_worker_leases": "gscpewl",
    "generated_site_crawler_selector_repair_approvals": "gscsra",
    "generated_site_crawler_selector_update_proposals": "gscsup",
    "generated_site_crawler_selector_materialization_requests": "gscsmr",
    "generated_site_crawler_selector_patch_artifacts": "gscspa",
    "generated_site_crawler_payload_quality_alert_notifications": "gscpqan",
    "generated_ai_provider_billing_reconciliations": "gapbrec",
    "generated_prompt_model_offline_replay_work_items": "gpmorwi",
    "generated_learning_snapshot_export_work_items": "glsewi",
}


def rename_identifier(name: str) -> str:
    """Apply substitutions to an identifier string."""
    for full, short in RENAMES.items():
        # Only rewrite if it appears after ix_/uq_/fk_/ck_/pk_ prefix
        for prefix in ("ix_", "uq_", "fk_", "ck_", "pk_"):
            target = prefix + full
            if name.startswith(target):
                return prefix + short + name[len(target):]
    return name


def rewrite_file(path: pathlib.Path) -> int:
    txt = path.read_text()
    out = txt
    changes = 0
    # Pattern: quoted identifier that starts with ix_/uq_/fk_/ck_/pk_
    pattern = re.compile(r'"((?:ix|uq|fk|ck|pk)_[A-Za-z0-9_]+)"')

    def sub(m: re.Match[str]) -> str:
        nonlocal changes
        original = m.group(1)
        renamed = rename_identifier(original)
        if renamed != original:
            changes += 1
        return f'"{renamed}"'

    out = pattern.sub(sub, out)
    if changes:
        path.write_text(out)
    return changes


def main() -> int:
    root = pathlib.Path(__file__).resolve().parents[1]
    targets: list[pathlib.Path] = []
    targets.extend((root / "migrations" / "versions").glob("*.py"))
    targets.append(root / "src" / "webarchiver" / "db" / "models.py")
    for p in (root / "tests").rglob("*.py"):
        targets.append(p)

    total = 0
    files_changed = 0
    for p in sorted(targets):
        if not p.is_file():
            continue
        n = rewrite_file(p)
        if n:
            print(f"{p.relative_to(root)}: {n} renames")
            files_changed += 1
            total += n
    print(f"---\n{files_changed} files changed, {total} identifiers renamed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
