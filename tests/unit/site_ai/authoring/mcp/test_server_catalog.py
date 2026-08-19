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
def test_public_surface_is_exact_and_contains_no_legacy_protocol() -> None:
    definitions = _meta().mcp_tool_definitions()
    names = [str(item["name"]) for item in definitions]

    assert names == [
        *BUILD_DIRECT_PATH_TOOL_NAMES,
        *[str(item["name"]) for item in META_TOOL_DEFINITIONS],
    ]
    assert len(names) == len(set(names))
    assert LEGACY_TOOL_NAMES.isdisjoint(names)
    assert "validate_candidate" in names
    assert BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION["inputSchema"] == {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
    }


def test_direct_definitions_are_catalog_exact_and_defensively_copied() -> None:
    meta = _meta()
    catalog = {str(item["name"]): item for item in site_ai_tool_definitions()}
    first = {str(item["name"]): item for item in meta.mcp_tool_definitions()}

    for name in BUILD_DIRECT_TOOL_NAMES:
        assert first[name]["description"] == catalog[name]["description"]
        assert first[name]["inputSchema"] == catalog[name]["parameters"]

    first["validate_candidate"]["inputSchema"]["properties"]["poison"] = {}
    second = {str(item["name"]): item for item in meta.mcp_tool_definitions()}
    assert second["validate_candidate"]["inputSchema"] == {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
        "required": [],
    }


def test_progressive_meta_tools_expose_only_indirect_catalog_entries() -> None:
    meta = _meta()
    catalog_names = {str(item["name"]) for item in site_ai_tool_definitions()}
    expected = catalog_names - set(BUILD_DIRECT_TOOL_NAMES)
    listing = meta.list_tools()

    assert {str(item["name"]) for item in listing["tools"]} == expected
    assert all(set(item) == {"name", "summary"} for item in listing["tools"])
    assert meta.describe_tool("query_apex_urls")["name"] == "query_apex_urls"
    for optional_tool in (
        "fetch_capture_summary",
        "fetch_artifact_content",
        "list_reference_files",
    ):
        assert optional_tool in expected
        assert meta.describe_tool(optional_tool)["name"] == optional_tool
    assert meta.describe_tool("validate_candidate") == {
        "status": "error",
        "error": "direct_tool_required",
        "tool": "validate_candidate",
    }
    assert meta.call_tool("validate_candidate", {})["error"] == "direct_tool_required"
    unknown = meta.call_tool("secret-tool-name", {})
    assert unknown == {"status": "error", "error": "unknown_tool"}
    assert "secret-tool-name" not in json.dumps(unknown)


def test_direct_and_indirect_calls_share_one_schema_and_executor_boundary() -> None:
    meta = _meta()
    calls: list[tuple[str, dict[str, object]]] = []
    meta._execute = lambda name, arguments: (
        calls.append((name, arguments))
        or {"status": "ok", "tool": name, "arguments": arguments}
    )

    direct = dispatch_meta_tool(meta, "read_generation_guide", {"topic": "index"})
    indirect = dispatch_meta_tool(
        meta,
        "call_tool",
        {"name": "query_apex_urls", "arguments": {"limit": 3}},
    )

    assert direct["tool"] == "read_generation_guide"
    assert indirect["tool"] == "query_apex_urls"
    assert calls == [
        ("read_generation_guide", {"topic": "index"}),
        ("query_apex_urls", {"limit": 3}),
    ]

    bypass = dispatch_meta_tool(
        meta,
        "call_tool",
        {"name": "read_generation_guide", "arguments": {"topic": "index"}},
    )
    assert bypass["error"] == "direct_tool_required"
    assert len(calls) == 2


def test_every_advertised_generation_guide_topic_is_available_during_build() -> None:
    meta = _meta()
    calls: list[str] = []
    meta._execute = lambda name, arguments: (
        calls.append(str(arguments.get("topic")))
        or {"status": "ok", "topic": arguments.get("topic")}
    )

    guide = next(
        item
        for item in site_ai_tool_definitions()
        if item["name"] == "read_generation_guide"
    )
    topics = guide["parameters"]["properties"]["topic"]["enum"]
    for topic in topics:
        assert meta.call_direct_tool("read_generation_guide", {"topic": topic}) == {
            "status": "ok",
            "topic": topic,
        }

    assert calls == topics


def test_live_policy_cannot_be_bypassed_by_direct_or_nested_calls(monkeypatch) -> None:
    meta = _meta()
    calls: list[str] = []
    meta._execute = lambda name, arguments: (
        calls.append(name) or {"status": "ok", "tool": name}
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.tools.live_exploration.live_explore_enabled",
        lambda: False,
    )

    direct = dispatch_meta_tool(meta, "fetch_live_url", {"url": "https://example.com"})
    nested = dispatch_meta_tool(
        meta,
        "call_tool",
        {
            "name": "fetch_live_url",
            "arguments": {"url": "https://example.com"},
        },
    )

    assert direct["error"] == "live_exploration_disabled"
    assert nested["error"] == "direct_tool_required"
    assert calls == []
