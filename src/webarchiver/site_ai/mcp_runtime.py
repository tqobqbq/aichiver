"""Host-owned runtime wiring for the Site-AI MCP subprocess."""

from __future__ import annotations

import os
from pathlib import Path


BROKER_SOCKET_ENV = "WEBARCHIVER_SITE_AI_MCP_BROKER_SOCKET"
BROKER_TOKEN_ENV = "WEBARCHIVER_SITE_AI_MCP_BROKER_TOKEN"


def site_ai_mcp_pythonpath(*, scripts_root: str | os.PathLike[str] | None = None) -> str:
    """Return absolute import roots for the broker, independent of its cwd.

    Codex starts stdio MCP servers from the agent draft. Relative host values
    such as ``src:.`` therefore resolve inside the draft and can select an
    unrelated editable installation. Keep this value broker-only; the Codex
    adapter excludes every MCP environment name from model shell commands.
    """

    source_root = Path(__file__).resolve(strict=True).parents[2]
    roots = [source_root]
    if scripts_root is not None and str(scripts_root).strip():
        scripts_parent = Path(scripts_root).expanduser().resolve(strict=False).parent
    else:
        scripts_parent = source_root.parent
    if scripts_parent not in roots:
        roots.append(scripts_parent)
    return os.pathsep.join(str(path) for path in roots)


__all__ = ["BROKER_SOCKET_ENV", "BROKER_TOKEN_ENV", "site_ai_mcp_pythonpath"]
