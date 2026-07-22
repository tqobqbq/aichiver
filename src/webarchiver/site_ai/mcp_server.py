"""Stdio MCP server exposing the site-AI tools to the CLI agent (codex/claude).

Run as ``python -m webarchiver.site_ai.mcp_server``. The CLI agent registers this as an MCP
server (see :func:`webarchiver.ai.cli_runtime.codex_mcp_config_flags` /
:func:`build_claude_argv`). It serves the autonomous ``build`` surface plus legacy phase surfaces
from :mod:`webarchiver.site_ai.mcp_meta`, reconstructing a scoped :class:`SiteAiToolContext`
from per-run environment variables. The DB session uses whatever ``WEBARCHIVER_DATABASE_URL``
the agent env carries — the low-privilege ``site_ai_agent`` role when provisioned, else a
deliberately-unreachable DSN (queries then fail closed).

The JSON-RPC handling (:func:`handle_request`) is pure and unit-tested; :func:`serve` is the
thin stdin/stdout loop.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Callable

from webarchiver.runtime_safety import disable_sqlalchemy_cext_runtime


# Keep this entry point safe even when invoked outside the Codex launcher.  This
# must run before mcp_meta -> tools imports SQLAlchemy.
disable_sqlalchemy_cext_runtime(os.environ)

from webarchiver.site_ai.mcp_meta import SiteAiMetaTools, dispatch_meta_tool

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "webarchiver-site-ai", "version": "1"}


def handle_request(meta: SiteAiMetaTools, request: dict[str, Any]) -> dict[str, Any] | None:
    """Map one JSON-RPC request to its response (or None for a notification)."""
    method = request.get("method")
    request_id = request.get("id")
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "initialize":
        result = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO}
    elif method == "tools/list":
        result = {"tools": meta.mcp_tool_definitions()}
    elif method == "tools/call":
        params = request.get("params") or {}
        payload = dispatch_meta_tool(meta, str(params.get("name") or ""), params.get("arguments") or {})
        result = {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}
        if payload.get("status") == "error":
            result["isError"] = True
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def serve(meta: SiteAiMetaTools, *, read_line: Callable[[], str] | None = None, write_line: Callable[[str], None] | None = None) -> None:
    """Newline-delimited JSON-RPC loop over stdin/stdout (injectable for tests)."""
    read_line = read_line or sys.stdin.readline
    if write_line is None:
        def write_line(line: str) -> None:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
    while True:
        raw = read_line()
        if not raw:
            return
        raw = raw.strip()
        if not raw:
            continue
        try:
            request = json.loads(raw)
        except json.JSONDecodeError:
            continue
        response = handle_request(meta, request)
        if response is not None:
            write_line(json.dumps(response, ensure_ascii=False))


def build_context_from_env() -> Any:
    """Reconstruct a phase-scoped :class:`SiteAiToolContext` from the per-turn agent env."""
    from webarchiver.application.archive_service import ArchiveService
    from webarchiver.db.session import SessionLocal
    from webarchiver.site_ai.tools import SiteAiToolContext, require_site_ai_tool_phase
    from webarchiver.storage.factory import build_artifact_storage

    phase = require_site_ai_tool_phase(os.environ.get("WEBARCHIVER_SITE_AI_MCP_PHASE"))
    apex_id = int(os.environ.get("WEBARCHIVER_SITE_AI_MCP_APEX_ID", "0") or 0)
    script_tables = tuple(t for t in (os.environ.get("WEBARCHIVER_SITE_AI_MCP_SCRIPT_TABLES", "") or "").split(",") if t.strip())
    return SiteAiToolContext(
        db=SessionLocal(),
        apex_domain_id=apex_id,
        apex_hostname=os.environ.get("WEBARCHIVER_SITE_AI_MCP_APEX_HOSTNAME", ""),
        phase=phase,
        storage=build_artifact_storage(),
        archive_service=ArchiveService(),
        package_path=os.environ.get("WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH") or None,
        reference_root=os.environ.get("WEBARCHIVER_SITE_AI_MCP_REFERENCE_ROOT") or None,
        script_table_names=script_tables,
    )


def main() -> None:  # pragma: no cover - real stdio transport
    serve(SiteAiMetaTools(build_context_from_env()))


if __name__ == "__main__":  # pragma: no cover
    main()
