from __future__ import annotations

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
    authoring_cgroup_root: str | Path,
    run_root: str | Path,
) -> dict[str, object]:
    """Check authoring host resources without selecting a CLI or calling a model."""

    checks = {
        "authoring_cgroup_operational": _cgroup_operational(Path(authoring_cgroup_root)),
        "run_root_outside_repo": not Path(run_root).resolve().is_relative_to(DEFAULT_PROJECT_ROOT),
    }
    reasons = [_REASONS[name] for name, ready in checks.items() if not ready]
    return {
        "status": "not_ready" if reasons else "ready",
        "checks": checks,
        "reasons": reasons,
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
