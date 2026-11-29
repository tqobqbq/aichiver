from __future__ import annotations

from pathlib import Path

from aichiver.infra.process.resources import authoring_cgroup_containment
from aichiver.paths import DEFAULT_PROJECT_ROOT

_REASONS = {
    "authoring_cgroup_operational": "the authoring cgroup root cannot contain process trees",
    "run_root_outside_repo": "site-ai run root must be outside the repository",
}


def _cgroup_operational(root: str | Path) -> bool:
    return authoring_cgroup_containment(Path(root)).preflight(owner="p1", timeout=3.0)


def build_site_ai_agent_preflight(
    *,
    authoring_cgroup_root: str | Path,
    run_root: str | Path,
) -> dict[str, object]:
    """Check authoring host resources without selecting a CLI or calling a model."""

    checks = {
        "authoring_cgroup_operational": _cgroup_operational(authoring_cgroup_root),
        "run_root_outside_repo": not Path(run_root).resolve().is_relative_to(DEFAULT_PROJECT_ROOT),
    }
    reasons = [_REASONS[name] for name, ready in checks.items() if not ready]
    return {
        "status": "not_ready" if reasons else "ready",
        "checks": checks,
        "reasons": reasons,
    }
