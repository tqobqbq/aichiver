"""The fixed files of a package source."""

from __future__ import annotations

import json
from pathlib import Path

from aichiver.packages.contracts import PackageContractError
from aichiver.packages.frontend.materialize import FrontendRegistrationIdentity, check_frontend

REQUIRED_FILES = ("router.py", "lifecycle.py")
SITE_NOTES_FILENAME = "SITE_NOTES.md"


def check_site_notes(root: Path, package_id: int) -> bool:
    present = (root / SITE_NOTES_FILENAME).is_file()
    if package_id != 0 and not present:
        raise PackageContractError(f"{SITE_NOTES_FILENAME} is required at the candidate root")
    return present


def read_frontend_registration(root: Path) -> FrontendRegistrationIdentity | None:
    """Parse the optional ``frontend.json``; its absence registers no frontend."""

    manifest = root / "frontend.json"
    if not manifest.exists():
        return None
    try:
        value = json.loads(manifest.read_text(encoding="utf-8"))
        return FrontendRegistrationIdentity(value["name"], value["static_root"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PackageContractError(f"frontend.json is invalid: {exc}") from exc


def check_package_structure(root: Path) -> FrontendRegistrationIdentity | None:
    """Check fixed release files, SDK call signatures and assets without importing package code."""
    from aichiver.packages.sdk_checks import check_sdk_calls

    for name in REQUIRED_FILES:
        if not (root / name).is_file():
            raise PackageContractError(f"package {name} is missing")
    check_sdk_calls(root)
    frontend = read_frontend_registration(root)
    if frontend is not None:
        check_frontend(root, frontend)
    return frontend


__all__ = ["REQUIRED_FILES", "SITE_NOTES_FILENAME", "check_package_structure", "check_site_notes", "read_frontend_registration"]
