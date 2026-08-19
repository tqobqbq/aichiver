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
def test_handle_request_initializes_lists_and_calls_exact_surface() -> None:
    meta = _meta()
    initialized = handle_request(
        meta,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        },
    )
    assert initialized["result"]["serverInfo"]["name"] == "aichiver-site-ai"

    listed = handle_request(
        meta,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {"_meta": {"client": "codex"}},
        },
    )
    assert [item["name"] for item in listed["result"]["tools"]] == [
        *BUILD_DIRECT_PATH_TOOL_NAMES,
        *[item["name"] for item in META_TOOL_DEFINITIONS],
    ]

    called = handle_request(meta, _tool_request("list_tools", {}, request_id=3))
    assert "tools" in _payload(called)


def test_tools_list_accepts_cursor_and_rejects_unknown_or_oversized_metadata() -> None:
    meta = _meta()
    cursor = handle_request(
        meta,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/list",
            "params": {"cursor": "opaque-cursor", "_meta": {}},
        },
    )
    assert cursor["result"]["tools"]

    unknown = handle_request(
        meta,
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/list",
            "params": {"unexpected": "value"},
        },
    )
    assert unknown["error"]["code"] == -32602

    oversized = handle_request(
        meta,
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/list",
            "params": {"_meta": {"value": "x" * (64 * 1024)}},
        },
    )
    assert oversized["error"]["code"] == -32602


def test_tools_call_and_ping_accept_standard_request_metadata() -> None:
    tool_request = _tool_request("list_tools", {})
    tool_request["params"]["_meta"] = {"progressToken": 2}

    called = handle_request(_meta(), tool_request)
    pinged = handle_request(
        _meta(),
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "ping",
            "params": {"_meta": {"progressToken": "ping-1"}},
        },
    )

    assert "tools" in _payload(called)
    assert pinged == {"jsonrpc": "2.0", "id": 7, "result": {}}


@pytest.mark.parametrize(
    "envelope",
    [
        None,
        [],
        {"id": 1, "method": "ping"},
        {"jsonrpc": "1.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "id": 1},
        {"jsonrpc": "2.0", "id": True, "method": "ping"},
        {"jsonrpc": "2.0", "id": 1.5, "method": "ping"},
    ],
)
def test_handle_request_rejects_invalid_jsonrpc_envelopes(envelope: object) -> None:
    response = handle_request(_meta(), envelope)
    assert response == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": "invalid request"},
    }


@pytest.mark.parametrize(
    "envelope",
    [
        {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": []},
        _tool_request(7, {}),
        _tool_request("list_tools", []),
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "list_tools",
                "arguments": {},
                "secret-extra": "secret-param-value",
            },
        },
    ],
)
def test_handle_request_rejects_invalid_params_without_echo(envelope: object) -> None:
    response = handle_request(_meta(), envelope)
    rendered = json.dumps(response)
    assert response["error"]["code"] == -32602
    assert "secret-param-value" not in rendered


def test_unknown_method_and_dispatch_exception_do_not_echo_values(
    monkeypatch,
    caplog,
    capsys,
) -> None:
    unknown = handle_request(
        _meta(),
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "secret/method/value",
        },
    )
    assert unknown["error"]["code"] == -32601
    assert "secret/method/value" not in json.dumps(unknown)

    def explode(meta: object, name: str, arguments: object) -> dict[str, object]:
        raise RuntimeError("secret-dispatch-value")

    monkeypatch.setattr(mcp_meta, "dispatch_meta_tool", explode)
    caplog.set_level(logging.ERROR)
    failed = handle_request(
        _meta(),
        _tool_request("list_tools", {"secret": "secret-argument-value"}),
    )
    rendered = json.dumps(failed)
    assert failed["error"]["code"] == -32603
    assert "secret-dispatch-value" not in rendered
    assert "secret-argument-value" not in rendered
    assert caplog.records == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_non_ok_tool_status_is_an_mcp_error(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_meta,
        "dispatch_meta_tool",
        lambda *args: {"status": "fetch_failed", "reason": "upstream"},
    )

    response = handle_request(_meta(), _tool_request("fetch_live_url", {}))

    assert response["result"]["isError"] is True


@pytest.mark.parametrize(
    "arguments",
    (
        {},
        {
            "url": "https://example.test",
            "response_handle": "live:opaque",
        },
        {
            "url": "https://example.test",
            "body_query": "one",
            "body_queries": ["two"],
        },
    ),
)
def test_live_fetch_schema_rejects_ambiguous_request_shapes_before_dispatch(
    arguments: dict[str, object],
) -> None:
    response = handle_request(_meta(), _tool_request("fetch_live_url", arguments))

    assert response["result"]["isError"] is True
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["status"] == "error"
    assert payload["error"] == "invalid_tool_arguments"


@pytest.mark.parametrize(
    ("arguments", "conflicting_properties"),
    (
        (
            {
                "url": "https://example.test",
                "response_handle": "live:opaque",
            },
            ("'response_handle'", "'url'"),
        ),
        (
            {
                "url": "https://example.test",
                "body_query": "one",
                "body_queries": ["two"],
            },
            ("'body_queries'", "'body_query'"),
        ),
    ),
)
def test_live_fetch_schema_names_mutually_exclusive_properties(
    arguments: dict[str, object],
    conflicting_properties: tuple[str, str],
) -> None:
    response = handle_request(_meta(), _tool_request("fetch_live_url", arguments))

    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["status"] == "error"
    assert payload["error"] == "invalid_tool_arguments"
    assert "must not combine" in payload["message"]
    assert all(name in payload["message"] for name in conflicting_properties)
    assert "not constraint" not in payload["message"]
