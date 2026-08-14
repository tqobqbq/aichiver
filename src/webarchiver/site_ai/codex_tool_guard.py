"""Fail-closed PreToolUse policy for the autonomous Codex build."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from typing import Any

from webarchiver.site_ai.tool_catalog import VALIDATION_REVISION_DIRECT_TOOL_NAMES


SITE_AI_CODEX_TOOL_GUARD_PROFILE = "webarchiver-site-ai-tool-guard-v3"
SITE_AI_CODEX_TOOL_GUARD_FRESH = "fresh"
SITE_AI_CODEX_TOOL_GUARD_VALIDATION = "validation"
# ``web_search`` is Codex's built-in web search tool.  It is allowed only in the
# fresh authoring profile so the model can research the public target site and
# existing reference crawlers before writing package code.  The bounded-repair
# (validation) profile keeps the minimal ``exec`` surface and never reaches the
# network for search.
SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS = frozenset({"exec", "web_search"})
SITE_AI_CODEX_VALIDATION_LOCAL_TOOLS = frozenset({"exec"})
SITE_AI_CODEX_ALLOWED_TOOL_PREFIXES = ("mcp__webarchiver__",)
SITE_AI_CODEX_VALIDATION_MCP_TOOLS = tuple(
    f"mcp__webarchiver__{name}"
    for name in VALIDATION_REVISION_DIRECT_TOOL_NAMES
)
_SITE_AI_CODEX_VALIDATION_MCP_TOOL_SET = frozenset(
    SITE_AI_CODEX_VALIDATION_MCP_TOOLS
)
SITE_AI_CODEX_TOOL_DENIAL_REASON = (
    "This local tool is unavailable; use the webarchiver MCP tools."
)


def codex_tool_guard_result(
    payload: object,
    *,
    profile: str = SITE_AI_CODEX_TOOL_GUARD_FRESH,
) -> dict[str, object]:
    tool_name = (
        str(payload.get("tool_name") or "")
        if isinstance(payload, Mapping)
        else ""
    )
    if profile == SITE_AI_CODEX_TOOL_GUARD_FRESH:
        allowed = (
            tool_name in SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS
            or tool_name.startswith(SITE_AI_CODEX_ALLOWED_TOOL_PREFIXES)
        )
    elif profile == SITE_AI_CODEX_TOOL_GUARD_VALIDATION:
        allowed = (
            tool_name in SITE_AI_CODEX_VALIDATION_LOCAL_TOOLS
            or tool_name in _SITE_AI_CODEX_VALIDATION_MCP_TOOL_SET
        )
    else:
        allowed = False
    if allowed:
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
        codex_tool_guard_result(
            payload,
            profile=(sys.argv[1] if len(sys.argv) == 2 else ""),
        ),
        sys.stdout,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    sys.stdout.write("\n")
    sys.stdout.flush()


if __name__ == "__main__":  # pragma: no cover - exercised by Codex itself
    main()
