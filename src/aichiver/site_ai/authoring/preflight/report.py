from __future__ import annotations

import os
import subprocess

from aichiver.site_ai.authoring.preflight.database import _database_status
from aichiver.site_ai.authoring.preflight.paths import (
    _git_status,
    _instruction_ancestry_status,
    _path_status,
)
from aichiver.site_ai.authoring.preflight.mcp import _mcp_status
from aichiver.site_ai.authoring.preflight.providers import _provider_status
from aichiver.site_ai.authoring.process.tree import run_process_tree


def build_site_ai_agent_preflight(
    database_url: str | None,
    *,
    agent_reference_root: str | os.PathLike[str] | None = None,
    agent_reference_sha256: str | None = None,
    runner=subprocess.run,
    authoring_runner=run_process_tree,
    authoring_cgroup_root: str | os.PathLike[str] | None = None,
) -> dict[str, object]:
    provider = _provider_status(
        runner=runner,
        authoring_runner=authoring_runner,
        authoring_cgroup_root=authoring_cgroup_root,
    )
    mcp = _mcp_status(
        runtime_source_root=agent_reference_root,
        runtime_source_sha256=agent_reference_sha256,
    )
    database = _database_status(database_url)
    paths = _path_status()
    git = _git_status(paths["repo_root"], runner=runner)
    instruction_ancestry = _instruction_ancestry_status()
    checks = {
        "cli_provider_ready": provider["status"] == "ready",
        "mcp_server_available": mcp["status"] == "ready",
        "database_url_configured": database["status"] == "ready",
        "draft_root_outside_repo": paths["draft_root_outside_repo"],
        "git_snapshot_available": git["status"] == "ready",
        "instruction_ancestry_clean": instruction_ancestry["status"] == "ready",
    }
    reasons = _missing_reasons(checks)
    return {
        "profile": "aichiver-site-ai-agent-preflight-v1",
        "status": "ready" if not reasons else "not_ready",
        "checks": checks,
        "reasons": reasons or ["site-ai agent generation preflight is ready"],
        "provider": provider,
        "mcp": mcp,
        "database": database,
        "paths": paths,
        "git": git,
        "instruction_ancestry": instruction_ancestry,
    }


def _missing_reasons(checks: dict[str, bool]) -> list[str]:
    messages = {
        "cli_provider_ready": "CLI agent provider is unavailable",
        "mcp_server_available": "site-ai MCP stdio surface is unavailable",
        "database_url_configured": "AICHIVER_DATABASE_URL is not configured",
        "draft_root_outside_repo": "site-ai draft/run root must be outside the repository",
        "git_snapshot_available": "git snapshot is unavailable",
        "instruction_ancestry_clean": "anonymous Codex workspace would inherit project instructions",
    }
    return [message for key, message in messages.items() if not checks[key]]
