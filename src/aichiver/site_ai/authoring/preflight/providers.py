from __future__ import annotations

import os
import shutil
import subprocess

from aichiver.site_ai.authoring.agents.codex.permissions import (
    SITE_AI_CODEX_PERMISSION_PROFILE,
)
from aichiver.site_ai.authoring.agents.codex.stream_budget import (
    site_ai_codex_stream_budget_status,
)
from aichiver.site_ai.authoring.generation.capabilities import (
    DirectAuthoringCapabilities,
)
from aichiver.site_ai.authoring.preflight.codex import (
    _codex_permission_profile_status,
)
from aichiver.site_ai.authoring.preflight.host import (
    _host_authoring_cgroup_root,
)


def build_authoring_provider_status() -> dict[str, object]:
    """Report CLI transport availability without running authoring preflight."""

    provider_name = "codex"
    binary = "codex"
    binary_path = shutil.which(binary)
    return {
        "status": "configured" if binary_path else "not_configured",
        "transport": "cli",
        "provider_name": provider_name,
        "binary": binary,
        "binary_path": binary_path,
        "transport_available": bool(binary_path),
    }


def _provider_status(
    *,
    direct_capabilities: DirectAuthoringCapabilities | None = None,
    runner=subprocess.run,
    authoring_cgroup_root: str | os.PathLike[str] | None = None,
) -> dict[str, object]:
    provider_name = "codex"
    binary = "codex"
    binary_path = shutil.which(binary)
    status: dict[str, object] = {
        "status": "ready" if binary_path else "not_ready",
        "transport": "cli",
        "provider_name": provider_name,
        "binary": binary,
        "binary_path": binary_path,
    }
    if binary_path:
        stream_budget = site_ai_codex_stream_budget_status()
        reported_stream = dict(stream_budget)
        if stream_budget.get("enforcement_mode") == "telemetry_only":
            # Internal accounting defaults size the adapter's bounded audit
            # sample. They are not generation limits and therefore do
            # not belong in the operator-facing time-only preflight receipt.
            reported_stream["limits"] = {}
            reported_stream["selection_sources"] = {}
        status["stream_budget"] = reported_stream
        if stream_budget.get("configured") is not True:
            status["status"] = "not_ready"
            status["reason"] = "codex_stream_budget_unavailable"
        cgroup_root = _host_authoring_cgroup_root(authoring_cgroup_root)
        if cgroup_root is None:
            permission_profile = {
                "status": "not_ready",
                "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
                "reason": "authoring_cgroup_root_unavailable",
            }
        else:
            permission_profile = _codex_permission_profile_status(
                binary_path,
                direct_capabilities=direct_capabilities,
                runner=runner,
                authoring_cgroup_root=cgroup_root,
            )
        status["permission_profile"] = permission_profile
        if permission_profile["status"] != "ready" and status.get("reason") is None:
            status["status"] = "not_ready"
            status["reason"] = "codex_permission_profile_unavailable"
    return status
