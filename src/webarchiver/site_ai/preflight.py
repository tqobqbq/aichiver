from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

from webarchiver.ai.cli_runtime import AGENT_DATABASE_URL_ENV
from webarchiver.site_ai.agent_generation import _agent_max_drafts, resolve_cli_provider_name
from webarchiver.site_ai.agent_run_config import agent_repo_root, agent_run_root


def build_site_ai_agent_preflight(*, runner=subprocess.run) -> dict[str, object]:
    provider = _provider_status()
    mcp = _mcp_status()
    agent_db = _agent_db_status()
    paths = _path_status()
    git = _git_status(paths["repo_root"], runner=runner)
    quota = _quota_status(paths["run_root"])
    checks = {
        "cli_provider_ready": provider["status"] == "ready",
        "mcp_server_available": mcp["status"] == "ready",
        "low_privilege_db_url_configured": agent_db["status"] == "ready",
        "draft_root_outside_repo": paths["draft_root_outside_repo"],
        "git_snapshot_available": git["status"] == "ready",
        "draft_quota_available": quota["status"] == "ready",
    }
    reasons = _missing_reasons(checks)
    return {
        "profile": "webarchiver-site-ai-agent-preflight-v1",
        "status": "ready" if not reasons else "not_ready",
        "checks": checks,
        "reasons": reasons or ["site-ai agent generation preflight is ready"],
        "provider": provider,
        "mcp": mcp,
        "agent_db": agent_db,
        "paths": paths,
        "git": git,
        "quota": quota,
    }


def _provider_status() -> dict[str, object]:
    provider_name = resolve_cli_provider_name()
    if provider_name not in {"codex", "claude"}:
        return {"status": "not_ready", "provider_name": provider_name, "reason": "unsupported_cli_provider"}
    binary = "claude" if provider_name == "claude" else "codex"
    binary_path = shutil.which(binary)
    return {
        "status": "ready" if binary_path else "not_ready",
        "transport": "cli",
        "provider_name": provider_name,
        "binary": binary,
        "binary_path": binary_path,
    }


def _mcp_status() -> dict[str, object]:
    module = "webarchiver.site_ai.mcp_server"
    spec = importlib.util.find_spec(module)
    return {
        "status": "ready" if spec is not None else "not_ready",
        "module": module,
        "entrypoint": "python -m webarchiver.site_ai.mcp_server",
    }


def _agent_db_status() -> dict[str, object]:
    configured = bool(os.environ.get(AGENT_DATABASE_URL_ENV, "").strip())
    return {
        "status": "ready" if configured else "not_ready",
        "env": AGENT_DATABASE_URL_ENV,
        "configured": configured,
    }


def _path_status() -> dict[str, object]:
    repo_root = Path(agent_repo_root()).expanduser().resolve(strict=False)
    run_root = Path(agent_run_root()).expanduser().resolve(strict=False)
    outside = not _is_relative_to(run_root, repo_root)
    return {
        "repo_root": str(repo_root),
        "run_root": str(run_root),
        "draft_root_outside_repo": outside,
    }


def _git_status(repo_root: object, *, runner) -> dict[str, object]:
    repo = str(repo_root)
    try:
        top = runner(["git", "-C", repo, "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=5, check=False)
        head = runner(["git", "-C", repo, "rev-parse", "--verify", "HEAD"], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "not_ready", "error_kind": type(exc).__name__, "reason": "git_probe_failed"}
    top_level = (getattr(top, "stdout", "") or "").strip()
    commit = (getattr(head, "stdout", "") or "").strip()
    ready = getattr(top, "returncode", 1) == 0 and bool(top_level) and getattr(head, "returncode", 1) == 0 and bool(commit)
    return {
        "status": "ready" if ready else "not_ready",
        "top_level": top_level or None,
        "head_commit": commit or None,
        "reason": None if ready else "git_toplevel_or_head_missing",
    }


def _quota_status(run_root: object) -> dict[str, object]:
    max_drafts = _agent_max_drafts()
    locks_root = Path(str(run_root)) / ".locks"
    active_locks = sum(1 for item in locks_root.iterdir() if item.is_dir()) if locks_root.is_dir() else 0
    return {
        "status": "ready" if active_locks < max_drafts else "not_ready",
        "max_drafts": max_drafts,
        "active_locks": active_locks,
        "available": max(0, max_drafts - active_locks),
    }


def _missing_reasons(checks: dict[str, bool]) -> list[str]:
    messages = {
        "cli_provider_ready": "CLI agent provider is unavailable",
        "mcp_server_available": "site-ai MCP server module is unavailable",
        "low_privilege_db_url_configured": f"{AGENT_DATABASE_URL_ENV} is not configured",
        "draft_root_outside_repo": "site-ai draft/run root must be outside the repository",
        "git_snapshot_available": "git snapshot is unavailable",
        "draft_quota_available": "site-ai draft quota is exhausted",
    }
    return [message for key, message in messages.items() if not checks[key]]


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True
