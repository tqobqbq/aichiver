from __future__ import annotations

import shutil
from pathlib import Path

from aichiver.infra.process.resources import (
    AuthoringProcessResourceError,
    AuthoringProcessResources,
    cleanup_deadline,
)
from aichiver.paths import DEFAULT_PROJECT_ROOT

_REASONS = {
    "authoring_cgroup_operational": "the authoring cgroup root cannot contain process trees",
    "run_root_outside_repo": "site-ai run root must be outside the repository",
}


def build_site_ai_agent_preflight(
    *,
    adapter: str | None,
    authoring_cgroup_root: str | Path,
    run_root: str | Path,
) -> dict[str, object]:
    """Check host resources and optionally a selected CLI without a model call."""

    command = {"codex": "codex", "claude": "claude1"}.get(adapter)
    checks = {
        **({"cli_available": command is not None and shutil.which(command) is not None} if adapter is not None else {}),
        "authoring_cgroup_operational": _cgroup_operational(Path(authoring_cgroup_root)),
        "run_root_outside_repo": not Path(run_root).resolve().is_relative_to(DEFAULT_PROJECT_ROOT),
    }
    reasons = [
        f"the {command or adapter} CLI is not on PATH" if name == "cli_available" else _REASONS[name]
        for name, ready in checks.items() if not ready
    ]
    return {
        "adapter": adapter,
        "status": "not_ready" if reasons else "ready",
        "checks": checks,
        "reasons": reasons or ["site-ai agent generation preflight is ready"],
    }


def _cgroup_operational(root: Path) -> bool:
    """Create and settle one disposable cgroup before reporting ready."""

    try:
        resources = AuthoringProcessResources.create(root, package_id=1)
    except (OSError, ValueError, AuthoringProcessResourceError):
        return False
    try:
        resources.settle(deadline=cleanup_deadline(3))
    except (OSError, ValueError, AuthoringProcessResourceError):
        return False
    return not resources.path.exists()
