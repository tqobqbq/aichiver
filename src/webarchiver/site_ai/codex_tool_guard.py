"""Fail-closed PreToolUse policy for the autonomous Codex build."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from typing import Any


SITE_AI_CODEX_TOOL_GUARD_PROFILE = "webarchiver-site-ai-tool-guard-v1"
SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS = frozenset({"exec"})
SITE_AI_CODEX_ALLOWED_TOOL_PREFIXES = ("mcp__webarchiver__",)
SITE_AI_CODEX_TOOL_DENIAL_REASON = (
    "This local tool is unavailable; use the webarchiver MCP tools."
)


def codex_tool_guard_result(payload: object) -> dict[str, object]:
    tool_name = (
        str(payload.get("tool_name") or "")
        if isinstance(payload, Mapping)
        else ""
    )
    if tool_name in SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS or tool_name.startswith(
        SITE_AI_CODEX_ALLOWED_TOOL_PREFIXES
    ):
        return {}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": SITE_AI_CODEX_TOOL_DENIAL_REASON,
        }
    }


def main() -> None:
    try:
        payload: Any = json.load(sys.stdin)
    except (OSError, TypeError, ValueError):
        payload = None
    json.dump(
        codex_tool_guard_result(payload),
        sys.stdout,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    sys.stdout.write("\n")
    sys.stdout.flush()


if __name__ == "__main__":  # pragma: no cover - exercised by Codex itself
    main()
