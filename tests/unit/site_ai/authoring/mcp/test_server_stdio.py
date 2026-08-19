from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.agents.claude import build_claude_argv
from aichiver.site_ai.authoring.agents.codex.permissions import codex_mcp_config_flags
from aichiver.site_ai.authoring.mcp import meta as mcp_meta
from aichiver.site_ai.authoring.mcp import server as mcp_server
from aichiver.site_ai.authoring.mcp.meta import (
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION,
    META_TOOL_DEFINITIONS,
    SiteAiMetaTools,
    dispatch_meta_tool,
)
from aichiver.site_ai.authoring.mcp.protocol import handle_request
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.authoring.mcp.server import serve
from aichiver.site_ai.authoring.tools.catalog import (
    BUILD_DIRECT_PATH_TOOL_NAMES,
    BUILD_DIRECT_TOOL_NAMES,
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    site_ai_tool_definitions,
)
from aichiver.site_ai.authoring.tools.context import SiteAiToolContext

LEGACY_TOOL_NAMES = {
    "execute_live_check",
    "execute_plan_check",
    "query_table",
    "validate_draft",
}


def _meta() -> SiteAiMetaTools:
    return SiteAiMetaTools(SimpleNamespace(phase="build"))


def _payload(response: dict[str, object]) -> dict[str, object]:
    result = response["result"]
    assert isinstance(result, dict)
    content = result["content"]
    assert isinstance(content, list)
    text = content[0]["text"]
    assert isinstance(text, str)
    payload = json.loads(text)
    assert isinstance(payload, dict)
    return payload


def _tool_request(
    name: object,
    arguments: object = None,
    *,
    request_id: object = 1,
) -> dict[str, object]:
    params: dict[str, object] = {"name": name}
    if arguments is not None:
        params["arguments"] = arguments
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": params,
    }


def _file_context(root: Path) -> SiteAiToolContext:
    return SiteAiToolContext(
        db=SimpleNamespace(),
        apex_domain_id=1,
        apex_hostname="example.com",
        phase="build",
        package_path=str(root),
        candidate_knowledge_baseline={},
    )
def test_only_initialized_notification_is_accepted_without_dispatch(
    monkeypatch,
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(
        mcp_meta,
        "dispatch_meta_tool",
        lambda *args: calls.append(args) or {"status": "ok"},
    )

    assert (
        handle_request(
            _meta(),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        is None
    )
    notification = _tool_request("list_tools", {})
    notification.pop("id")
    assert handle_request(_meta(), notification) is None
    assert calls == []


def test_serve_survives_malformed_primitive_oversized_and_valid_lines(
    monkeypatch,
) -> None:
    monkeypatch.setattr(mcp_server, "MAX_REQUEST_BYTES", 512)
    lines: list[str | bytes] = [
        "{malformed\n",
        "42\n",
        json.dumps({"padding": "x" * 512}) + "\n",
        json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n",
        b"\xff\n",
        "",
    ]
    output: list[str] = []
    serve(_meta(), read_line=lambda: lines.pop(0), write_line=output.append)

    responses = [json.loads(line) for line in output]
    assert [response.get("error", {}).get("code") for response in responses] == [
        -32700,
        -32600,
        -32600,
        None,
        -32700,
    ]
    assert responses[3] == {"jsonrpc": "2.0", "id": 7, "result": {}}
    assert "x" * 100 not in json.dumps(responses)


def test_stdio_validate_candidate_is_static_without_executing_candidate(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "executed.txt"
    (tmp_path / "router.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n"
        "def route(ctx, url):\n    return object()\n",
        encoding="utf-8",
    )
    (tmp_path / "lifecycle.py").write_text(
        "def prepare(ctx):\n    return None\n" "def trial(ctx):\n    return None\n",
        encoding="utf-8",
    )
    context = _file_context(tmp_path)
    context.candidate_validator = None

    payload = dispatch_meta_tool(
        SiteAiMetaTools(context),
        "validate_candidate",
        {},
    )

    assert payload["status"] == "ok"
    assert payload["validation_scope"] == "static"
    assert not marker.exists()


def test_cli_configuration_registers_only_a_stdio_mcp_process() -> None:
    flags = codex_mcp_config_flags(
        "aichiver",
        command="python",
        args=["-m", "aichiver.site_ai.authoring.mcp.server"],
        env_vars=[BROKER_SOCKET_ENV, BROKER_TOKEN_ENV],
        default_tools_approval_mode="approve",
        required=True,
    )
    joined = " ".join(flags)
    assert "mcp_servers.aichiver.command=python" in joined
    assert (
        'mcp_servers.aichiver.args=["-m", "aichiver.site_ai.authoring.mcp.server"]'
        in joined
    )
    assert "mcp_servers.aichiver.required=true" in joined
    assert "http" not in joined
    assert "socket" not in joined

    argv = build_claude_argv(
        json_schema='{"type":"object"}',
        permission_mode="plan",
        mcp_config_path="/tmp/mcp.json",
        allowed_tools=["mcp__aichiver__list_tools"],
    )
    assert "--mcp-config" in argv
    assert "--strict-mcp-config" in argv
    assert "mcp__aichiver__list_tools" in argv
