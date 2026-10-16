"""The fixed files of a package source."""

from __future__ import annotations

import json
from pathlib import Path

from aichiver.packages.contracts import PackageContractError
from aichiver.packages.frontend.materialize import FrontendRegistrationIdentity

REQUIRED_FILES = ("router.py", "lifecycle.py")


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


__all__ = ["REQUIRED_FILES", "read_frontend_registration"]
