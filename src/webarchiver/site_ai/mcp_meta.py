"""Progressive-disclosure meta-tools over the full site-AI tool surface.

Neither codex nor Claude Code does runtime tool discovery, so we expose exactly three MCP tools
— ``list_tools`` (cheap menu), ``describe_tool`` (full parameter schema on demand), ``call_tool``
(invoke by name) — backed by the existing :mod:`webarchiver.site_ai.tools` surface. The agent
drills in only as far as it needs, keeping its context small. Pure logic; the stdio transport
lives in :mod:`webarchiver.site_ai.mcp_server`.
"""

from __future__ import annotations

from typing import Any

from webarchiver.site_ai.tool_catalog import site_ai_tool_definitions
from webarchiver.site_ai.tools import SiteAiToolContext, build_site_ai_tool_executor


META_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_tools",
        "description": "List the site-AI tools (name + one-line summary). Call describe_tool for full parameters.",
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
    {
        "name": "describe_tool",
        "description": "Return the full JSON-Schema parameters for one site-AI tool.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "call_tool",
        "description": "Invoke a site-AI tool by name with an arguments object.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"name": {"type": "string"}, "arguments": {"type": "object"}},
            "required": ["name"],
        },
    },
]


def _one_line(text: str) -> str:
    stripped = str(text or "").strip()
    return stripped.splitlines()[0][:200] if stripped else ""


class SiteAiMetaTools:
    """The three meta-tools bound to one :class:`SiteAiToolContext`."""

    def __init__(self, context: SiteAiToolContext | None) -> None:
        self._defs = {str(d["name"]): d for d in site_ai_tool_definitions()}
        self._execute = build_site_ai_tool_executor(context)

    def list_tools(self) -> dict[str, Any]:
        return {"tools": [{"name": d["name"], "summary": _one_line(d.get("description", ""))} for d in self._defs.values()]}

    def describe_tool(self, name: str) -> dict[str, Any]:
        definition = self._defs.get(name)
        if definition is None:
            return {"status": "error", "error": "unknown_tool", "name": name}
        return {"name": definition["name"], "description": definition.get("description", ""), "parameters": definition.get("parameters", {})}

    def call_tool(self, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
        if name not in self._defs:
            return {"status": "error", "error": "unknown_tool", "name": name}
        if self._execute is None:
            return {"status": "error", "error": "tools_unavailable", "name": name}
        return self._execute(name, dict(arguments or {}))


def dispatch_meta_tool(meta: SiteAiMetaTools, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    args = dict(arguments or {})
    if name == "list_tools":
        return meta.list_tools()
    if name == "describe_tool":
        return meta.describe_tool(str(args.get("name") or ""))
    if name == "call_tool":
        nested = args.get("arguments")
        return meta.call_tool(str(args.get("name") or ""), nested if isinstance(nested, dict) else {})
    return {"status": "error", "error": "unknown_meta_tool", "name": name}
