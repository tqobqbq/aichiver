"""Deterministic stdio smoke probe for the Site-AI MCP server.

This probe starts the project's MCP process directly and performs only the JSON-RPC
handshake plus ``tools/list``.  It never invokes an LLM or a mutating tool and does
not expose the inherited environment in its result.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from webarchiver.runtime_safety import sqlalchemy_cext_disabled_env
from webarchiver.site_ai.mcp_runtime import site_ai_mcp_pythonpath

_PROFILE = "webarchiver-site-ai-mcp-stdio-probe-v1"


def _requests() -> str:
    return (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "site-ai-stdio-probe", "version": "1"},
                },
            },
            separators=(",", ":"),
        )
        + "\n"
        + json.dumps(
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            separators=(",", ":"),
        )
        + "\n"
        + json.dumps(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            separators=(",", ":"),
        )
        + "\n"
    )


def _expected_tool_names() -> tuple[str, ...]:
    from webarchiver.site_ai.mcp_meta import SiteAiMetaTools

    definitions = SiteAiMetaTools(SimpleNamespace(phase="build")).mcp_tool_definitions()
    return tuple(sorted(str(item.get("name") or "") for item in definitions))


def _parse_tools(stdout: str) -> tuple[str, ...]:
    tools: list[dict[str, Any]] | None = None
    for raw_line in str(stdout or "").splitlines():
        try:
            payload = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if payload.get("id") != 2:
            continue
        result = payload.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            raise ValueError("tools/list response omitted tools")
        tools = [item for item in result["tools"] if isinstance(item, dict)]
        break
    if tools is None:
        raise ValueError("MCP stdio response omitted tools/list")
    return tuple(sorted(str(item.get("name") or "") for item in tools))


def probe_mcp_stdio(
    *,
    runner: Any = subprocess.run,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float = 30.0,
) -> dict[str, object]:
    """Probe the only MCP surface without invoking an LLM."""

    base_env = sqlalchemy_cext_disabled_env(env or os.environ)
    base_env.setdefault("WEBARCHIVER_DATABASE_URL", "sqlite:///:memory:")
    base_env["PYTHONPATH"] = site_ai_mcp_pythonpath(
        scripts_root=base_env.get("WEBARCHIVER_SCRIPTS_ROOT")
    )
    # The MCP context initializes artifact storage even for tools/list. Keep that
    # implementation detail outside the caller's workspace so preflight is read-only.
    with tempfile.TemporaryDirectory(prefix="webarchiver-mcp-stdio-") as probe_root:
        probe_env = dict(base_env)
        probe_env.update(
            {
                "WEBARCHIVER_LOCAL_ARTIFACT_ROOT": probe_root,
                "WEBARCHIVER_SITE_AI_MCP_APEX_ID": "1",
                "WEBARCHIVER_SITE_AI_MCP_APEX_HOSTNAME": "stdio-probe.invalid",
            }
        )
        probe_env.pop("WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH", None)
        expected = _expected_tool_names()
        try:
            completed = runner(
                [sys.executable, "-m", "webarchiver.site_ai.mcp_server"],
                input=_requests(),
                text=True,
                capture_output=True,
                timeout=timeout_seconds,
                env=probe_env,
                cwd=probe_root,
            )
            actual = _parse_tools(str(getattr(completed, "stdout", "") or ""))
            returncode = int(getattr(completed, "returncode", 0))
            passed = returncode == 0 and actual == expected
            surface: dict[str, object] = {
                "status": "ok" if passed else "failed",
                "returncode": returncode,
                "tool_count": len(actual),
                "tool_names": list(actual),
                "expected_tool_names": list(expected),
                "exact_surface": actual == expected,
            }
        except subprocess.TimeoutExpired:
            surface = {"status": "failed", "error": "timeout"}
        except Exception as exc:
            surface = {"status": "failed", "error": type(exc).__name__}

    return {
        "profile": _PROFILE,
        "status": surface["status"],
        "uses_real_llm": False,
        "transport": "stdio",
        "surface": surface,
    }


__all__ = ["probe_mcp_stdio"]
