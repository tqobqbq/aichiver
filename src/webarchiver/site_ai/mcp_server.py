"""Stdio MCP server exposing the site-AI tools to the CLI agent (codex/claude).

Run as ``python -m webarchiver.site_ai.mcp_server``. The CLI agent registers this as an MCP
server (see :func:`webarchiver.ai.cli_runtime.codex_mcp_config_flags` /
:func:`build_claude_argv`). It serves one autonomous build surface from
:mod:`webarchiver.site_ai.mcp_meta`, reconstructing a scoped :class:`SiteAiToolContext`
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
from collections.abc import Mapping
from typing import Any, Callable

from webarchiver.runtime_safety import disable_sqlalchemy_cext_runtime


# Keep this entry point safe even when invoked outside the Codex launcher.  This
# must run before mcp_meta -> tools imports SQLAlchemy.
disable_sqlalchemy_cext_runtime(os.environ)

from webarchiver.site_ai.mcp_meta import SiteAiMetaTools, dispatch_meta_tool

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "webarchiver-site-ai", "version": "1"}
LEGACY_MCP_PHASE_ENV = "WEBARCHIVER_SITE_AI_MCP_PHASE"


def validate_mcp_environment(environ: Mapping[str, str]) -> None:
    """Reject the removed staged-phase protocol instead of silently widening it."""
    if LEGACY_MCP_PHASE_ENV in environ:
        raise ValueError(
            f"{LEGACY_MCP_PHASE_ENV} is no longer supported; the MCP surface is build-only"
        )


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
        payload = dispatch_meta_tool(
            meta,
            str(params.get("name") or ""),
            params.get("arguments", {}),
        )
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
    """Reconstruct the scoped autonomous :class:`SiteAiToolContext`."""
    validate_mcp_environment(os.environ)
    from webarchiver.application.archive_service import ArchiveService
    from webarchiver.db.session import SessionLocal
    from webarchiver.site_ai.tools import SiteAiToolContext
    from webarchiver.site_ai.induction_state import (
        INDUCTION_STATE_ENV,
        read_induction_state,
    )
    from webarchiver.site_ai.review_assets import CANDIDATE_KNOWLEDGE_BASELINE_ENV
    from webarchiver.storage.factory import build_artifact_storage

    apex_id = int(os.environ.get("WEBARCHIVER_SITE_AI_MCP_APEX_ID", "0") or 0)
    script_tables = tuple(t for t in (os.environ.get("WEBARCHIVER_SITE_AI_MCP_SCRIPT_TABLES", "") or "").split(",") if t.strip())
    raw_candidate_baseline = os.environ.get(CANDIDATE_KNOWLEDGE_BASELINE_ENV)
    candidate_baseline = None
    if raw_candidate_baseline is not None:
        parsed_baseline = json.loads(raw_candidate_baseline)
        if not isinstance(parsed_baseline, dict):
            raise ValueError("candidate knowledge baseline must be a JSON object")
        candidate_baseline = {
            str(path): str(digest)
            for path, digest in parsed_baseline.items()
        }
    induction_state_path = os.environ.get(INDUCTION_STATE_ENV) or None
    induction_state = read_induction_state(induction_state_path)
    raw_evidence = induction_state["evidence"]
    raw_certifications = induction_state["certifications"]
    if not isinstance(raw_evidence, dict) or not isinstance(
        raw_certifications, dict
    ):  # pragma: no cover - strict state loader guarantees both mappings
        raise ValueError("invalid induction state")
    return SiteAiToolContext(
        db=SessionLocal(),
        apex_domain_id=apex_id,
        apex_hostname=os.environ.get("WEBARCHIVER_SITE_AI_MCP_APEX_HOSTNAME", ""),
        phase="build",
        storage=build_artifact_storage(),
        archive_service=ArchiveService(),
        package_path=os.environ.get("WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH") or None,
        reference_root=os.environ.get("WEBARCHIVER_SITE_AI_MCP_REFERENCE_ROOT") or None,
        script_table_names=script_tables,
        candidate_knowledge_baseline=candidate_baseline,
        codec_induction_evidence={
            str(path): tuple(dict(group) for group in groups)
            for path, groups in raw_evidence.items()
        },
        codec_induction_certifications={
            str(path): {str(key): str(value) for key, value in certification.items()}
            for path, certification in raw_certifications.items()
        },
        induction_state_path=induction_state_path,
    )


def main() -> None:  # pragma: no cover - real stdio transport
    serve(SiteAiMetaTools(build_context_from_env()))


if __name__ == "__main__":  # pragma: no cover
    main()
