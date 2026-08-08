from __future__ import annotations

import os
import subprocess


def agent_run_root() -> str:
    from webarchiver.settings import get_settings

    return get_settings().site_ai_agent_run_root


def agent_repo_root() -> str:
    """Resolve the real git toplevel used as the agent draft boundary."""
    configured = os.environ.get("WEBARCHIVER_LLM_CLI_ROOT", "").strip() or "."
    return git_toplevel(configured) or configured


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
