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
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from aichiver.runtime_safety import sqlalchemy_cext_disabled_env
from aichiver.site_ai.authoring.tools.broker import AuthoringToolBroker
from aichiver.site_ai.authoring.mcp.runtime import (
    site_ai_mcp_pythonpath,
    validated_site_ai_mcp_runtime_root,
)
from aichiver.site_ai.authoring.mcp.protocol import PROTOCOL_VERSION, SERVER_INFO
from aichiver.site_ai.authoring.review.snapshots import ApprovedKnowledgeSnapshot

_PROFILE = "aichiver-site-ai-mcp-stdio-probe-v1"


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
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {"_meta": {"progressToken": 1}},
            },
            separators=(",", ":"),
        )
        + "\n"
    )


def _expected_tool_names() -> tuple[str, ...]:
    from aichiver.site_ai.authoring.mcp.meta import SiteAiMetaTools

    definitions = SiteAiMetaTools(SimpleNamespace(phase="build")).mcp_tool_definitions()
    return tuple(sorted(str(item.get("name") or "") for item in definitions))


def _parse_responses(stdout: str) -> tuple[str, ...]:
    responses: dict[int, dict[str, Any]] = {}
    for raw_line in str(stdout or "").splitlines():
        try:
            payload = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        response_id = payload.get("id")
        if type(response_id) is not int or response_id not in {1, 2}:
            continue
        if response_id in responses:
            raise ValueError("MCP stdio response repeated a request id")
        responses[response_id] = payload
    if set(responses) != {1, 2}:
        raise ValueError("MCP stdio response omitted initialize or tools/list")

    initialize = responses[1]
    expected_initialize = {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {"tools": {}},
        "serverInfo": dict(SERVER_INFO),
    }
    if (
        initialize.get("jsonrpc") != "2.0"
        or initialize.get("result") != expected_initialize
    ):
        raise ValueError("MCP stdio initialize response does not match")

    tools_response = responses[2]
    result = tools_response.get("result")
    if (
        tools_response.get("jsonrpc") != "2.0"
        or not isinstance(result, dict)
        or not isinstance(result.get("tools"), list)
    ):
        raise ValueError("tools/list response omitted tools")
    tools = [item for item in result["tools"] if isinstance(item, dict)]
    if len(tools) != len(result["tools"]):
        raise ValueError("MCP stdio response omitted tools/list")
    return tuple(sorted(str(item.get("name") or "") for item in tools))


def probe_mcp_stdio(
    *,
    runner: Any = subprocess.run,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float = 30.0,
    runtime_source_root: str | os.PathLike[str] | None = None,
    runtime_source_sha256: str | None = None,
) -> dict[str, object]:
    """Probe the only MCP surface without invoking an LLM."""

    pinned_runtime: Path | None = None
    pinned_sha256: str | None = None
    try:
        if (runtime_source_root is None) != (runtime_source_sha256 is None):
            raise ValueError(
                "MCP runtime source root and digest must be provided together"
            )
        if runtime_source_root is not None and runtime_source_sha256 is not None:
            pinned_runtime = validated_site_ai_mcp_runtime_root(
                runtime_source_root,
                runtime_source_sha256=runtime_source_sha256,
            )
            pinned_sha256 = runtime_source_sha256

        base_env = sqlalchemy_cext_disabled_env(os.environ if env is None else env)
        base_env.pop("PYTHONPYCACHEPREFIX", None)
        base_env["PYTHONDONTWRITEBYTECODE"] = "1"
        base_env["PYTHONPATH"] = site_ai_mcp_pythonpath(
            scripts_root=base_env.get("AICHIVER_SCRIPTS_ROOT"),
            runtime_source_root=pinned_runtime,
        )
        with tempfile.TemporaryDirectory(prefix="aichiver-mcp-stdio-") as probe_root:
            root = Path(probe_root)
            package = root / "candidate"
            reference = root / "reference"
            package.mkdir()
            reference.mkdir()

            @contextmanager
            def no_database_scope():
                raise RuntimeError("the stdio surface probe must not open a DB scope")
                yield  # pragma: no cover

            broker = AuthoringToolBroker(
                session_scope=no_database_scope,
                apex_domain_id=1,
                apex_hostname="stdio-probe.invalid",
                package_path=package,
                reference_root=reference,
                candidate_knowledge_scope_id="job-stdio-probe",
                # The surface probe never executes a knowledge tool. Avoid touching
                # the production knowledge root merely to enumerate MCP metadata.
                approved_knowledge_snapshot=ApprovedKnowledgeSnapshot.empty(),
            )
            probe_env = dict(base_env)
            expected = _expected_tool_names()
            with broker.serve() as capability:
                probe_env.update(capability.environment())
                completed = runner(
                    [sys.executable, "-B", "-m", "aichiver.site_ai.authoring.mcp.server"],
                    input=_requests(),
                    text=True,
                    capture_output=True,
                    timeout=timeout_seconds,
                    env=probe_env,
                    cwd=probe_root,
                )
            if pinned_runtime is not None and pinned_sha256 is not None:
                validated_site_ai_mcp_runtime_root(
                    pinned_runtime,
                    runtime_source_sha256=pinned_sha256,
                )
            actual = _parse_responses(
                str(getattr(completed, "stdout", "") or "")
            )
            returncode = int(getattr(completed, "returncode", 0))
            passed = returncode == 0 and actual == expected
            surface: dict[str, object] = {
                "status": "ok" if passed else "failed",
                "returncode": returncode,
                "initialized": True,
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
        "runtime_source": {
            "pinned": pinned_runtime is not None,
            "sha256": pinned_sha256,
        },
        "surface": surface,
    }


__all__ = ["probe_mcp_stdio"]
