from __future__ import annotations

import subprocess
from pathlib import Path

from aichiver.site_ai.authoring.generation.capabilities import (
    DirectAuthoringCapabilities,
)
from aichiver.site_ai.authoring.preflight.database import _database_status
from aichiver.site_ai.authoring.preflight.paths import (
    _instruction_ancestry_status,
    _path_status,
)
from aichiver.site_ai.authoring.preflight.providers import _provider_status


def build_site_ai_agent_preflight(
    direct_capabilities: DirectAuthoringCapabilities | None,
    *,
    runner=subprocess.run,
    authoring_cgroup_root: str | Path | None = None,
) -> dict[str, object]:
    database_url = (
        direct_capabilities.application_dsn
        if isinstance(direct_capabilities, DirectAuthoringCapabilities)
        else None
    )
    provider = _provider_status(
        direct_capabilities=direct_capabilities,
        runner=runner,
        authoring_cgroup_root=authoring_cgroup_root,
    )
    database = _database_status(database_url)
    paths = _path_status()
    instruction_ancestry = _instruction_ancestry_status()
    permission = provider.get("permission_profile")
    permission_checks = (
        permission.get("checks") if isinstance(permission, dict) else {}
    )
    checks = {
        "cli_provider_ready": provider["status"] == "ready",
        "direct_production_sql": permission_checks.get("direct_production_sql")
        is True,
        "candidate_workspace_writable": permission_checks.get(
            "candidate_workspace_writable"
        )
        is True,
        "direct_network_enabled": permission_checks.get("direct_network_enabled")
        is True,
        "custom_mcp_servers_absent": permission_checks.get(
            "custom_mcp_servers_absent"
        )
        is True,
        "raw_packfile_path_available": permission_checks.get(
            "raw_packfile_path_available"
        )
        is True,
        "run_root_outside_repo": paths["run_root_outside_repo"],
        "instruction_ancestry_clean": instruction_ancestry["status"] == "ready",
    }
    reasons = _missing_reasons(checks)
    return {
        "profile": "aichiver-site-ai-direct-preflight-v1",
        "status": "ready" if not reasons else "not_ready",
        "checks": checks,
        "reasons": reasons or ["site-ai agent generation preflight is ready"],
        "provider": provider,
        "database": database,
        "paths": paths,
        "instruction_ancestry": instruction_ancestry,
    }


def _missing_reasons(checks: dict[str, bool]) -> list[str]:
    messages = {
        "cli_provider_ready": "CLI agent provider is unavailable",
        "direct_production_sql": "application DSN is not usable inside Codex sandbox",
        "candidate_workspace_writable": "candidate workspace-write is unavailable",
        "direct_network_enabled": "direct authoring network is unavailable",
        "custom_mcp_servers_absent": "custom Site-AI MCP surface is present",
        "raw_packfile_path_available": "raw Artifact packfile root is unavailable",
        "run_root_outside_repo": "site-ai run root must be outside the repository",
        "instruction_ancestry_clean": "anonymous Codex workspace would inherit project instructions",
    }
    return [message for key, message in messages.items() if not checks[key]]
