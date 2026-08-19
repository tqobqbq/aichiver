from __future__ import annotations

import os
import subprocess
from pathlib import Path

from aichiver.site_ai.authoring.agents.codex.native_runtime import (
    site_ai_codex_anonymous_runtime_root,
)
from aichiver.site_ai.authoring.process.resources import (
    agent_repo_root,
    authoring_run_root,
)


def _path_status() -> dict[str, object]:
    repo_root = Path(agent_repo_root()).expanduser().resolve(strict=False)
    run_root = Path(authoring_run_root()).expanduser().resolve(strict=False)
    outside = not _is_relative_to(run_root, repo_root)
    return {
        "repo_root": str(repo_root),
        "run_root": str(run_root),
        "draft_root_outside_repo": outside,
    }


def _git_status(repo_root: object, *, runner) -> dict[str, object]:
    repo = str(repo_root)
    try:
        top = runner(
            ["git", "-C", repo, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        head = runner(
            ["git", "-C", repo, "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "status": "not_ready",
            "error_kind": type(exc).__name__,
            "reason": "git_probe_failed",
        }
    top_level = (getattr(top, "stdout", "") or "").strip()
    commit = (getattr(head, "stdout", "") or "").strip()
    ready = (
        getattr(top, "returncode", 1) == 0
        and bool(top_level)
        and getattr(head, "returncode", 1) == 0
        and bool(commit)
    )
    return {
        "status": "ready" if ready else "not_ready",
        "top_level": top_level or None,
        "head_commit": commit or None,
        "reason": None if ready else "git_toplevel_or_head_missing",
    }


def _instruction_ancestry_status() -> dict[str, object]:
    """Check the future anonymous cwd's existing ancestors for Codex docs."""

    root = site_ai_codex_anonymous_runtime_root()
    current = root
    found = False
    while True:
        if any(
            os.path.lexists(current / name)
            for name in ("AGENTS.md", "AGENTS.override.md")
        ):
            found = True
            break
        parent = current.parent
        if parent == current:
            break
        current = parent
    return {
        "status": "not_ready" if found else "ready",
        "checked": True,
        "instruction_file_found": found,
    }


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True
