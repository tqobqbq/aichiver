from __future__ import annotations

from datetime import datetime
import os
import re
import subprocess
from pathlib import Path
from uuid import uuid4

from webarchiver.site_ai.path_safety import PathSafetyError, resolve_under


def agent_run_root() -> str:
    configured = os.environ.get("WEBARCHIVER_SITE_AI_RUN_ROOT", "").strip()
    if configured:
        return configured
    repo = Path(agent_repo_root()).expanduser().resolve(strict=False)
    return str(repo.parent / ".webarchiver-site-ai" / "runs")


def agent_repo_root() -> str:
    """Resolve the real git toplevel used as the agent draft boundary."""
    configured = os.environ.get("WEBARCHIVER_LLM_CLI_ROOT", "").strip() or "."
    return git_toplevel(configured) or configured


def agent_reference_root() -> str | None:
    configured = os.environ.get(
        "WEBARCHIVER_SITE_AI_AGENT_REFERENCE_ROOT",
        "",
    ).strip()
    return configured or None


def git_toplevel(start: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", start, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    top = result.stdout.strip()
    return top if result.returncode == 0 and top else None


def agent_run_id(apex: object, now: datetime) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (getattr(apex, "apex_hostname", None) or "apex").lower()).strip("-") or "apex"
    return f"wa-siteai-{slug}-build-{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8]}"


def agent_max_switches() -> int:
    return positive_env_int("WEBARCHIVER_SITE_AI_AGENT_MAX_SWITCHES", default=3)


def agent_max_draft_bytes() -> int:
    return positive_env_int("WEBARCHIVER_SITE_AI_AGENT_MAX_DRAFT_BYTES", default=10_485_760)


def positive_env_int(name: str, *, default: int) -> int:
    try:
        value = int(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return value if value > 0 else default


def agent_review_package_root(generation_result: dict[str, object]) -> Path | None:
    lease = generation_result.get("lease")
    if not isinstance(lease, dict):
        return None
    draft_root = lease.get("draft_root")
    if not isinstance(draft_root, str) or not draft_root.strip():
        return None
    try:
        return resolve_under(draft_root, "site_package", label="agent review package root")
    except PathSafetyError as exc:
        raise RuntimeError(str(exc)) from exc
