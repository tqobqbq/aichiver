from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.ai.cli_runtime import build_claude_argv, codex_mcp_config_flags
from webarchiver.site_ai import mcp_meta, mcp_server
from webarchiver.site_ai.mcp_meta import (
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION,
    META_TOOL_DEFINITIONS,
    SiteAiMetaTools,
    dispatch_meta_tool,
)
from webarchiver.site_ai.mcp_server import (
    handle_request,
    serve,
)
from webarchiver.site_ai.mcp_runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from webarchiver.site_ai.tool_catalog import (
    BUILD_DIRECT_PATH_TOOL_NAMES,
    BUILD_DIRECT_TOOL_NAMES,
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    site_ai_tool_definitions,
)
from webarchiver.site_ai.tools import SiteAiToolContext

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
        "webarchiver.site_ai.tool_live_fetch.live_explore_enabled",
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


@pytest.mark.parametrize(
    ("name", "arguments", "secrets"),
    [
        (
            "read_generation_guide",
            {"topic": "secret-guide-topic"},
            ("secret-guide-topic",),
        ),
        (
            "validate_candidate",
            {"artifacts": ["secret-manifest-entry"]},
            ("secret-manifest-entry",),
        ),
        (
            "write_draft_files",
            {
                "files": [
                    {
                        "path": "secret/path.py",
                        "unknown": "secret-unknown-value",
                    }
                ]
            },
            ("secret/path.py", "secret-unknown-value"),
        ),
    ],
)
def test_direct_schema_errors_are_bounded_and_do_not_echo_values(
    name: str,
    arguments: dict[str, object],
    secrets: tuple[str, ...],
) -> None:
    payload = dispatch_meta_tool(_meta(), name, arguments)
    rendered = json.dumps(payload, ensure_ascii=False)

    assert payload["error"] == "invalid_tool_arguments"
    assert payload["category"] == "validation_error"
    assert len(str(payload["message"])) <= 400
    assert all(secret not in rendered for secret in secrets)


@pytest.mark.parametrize(
    ("name", "arguments", "expected_example"),
    (
        (
            "read_draft_files",
            {"paths": ["private-name.py"]},
            '{"files":[{"path":"module.py"}]}',
        ),
        (
            "read_draft_files",
            {"files": ["private-name.py"]},
            '{"files":[{"path":"module.py"}]}',
        ),
        (
            "patch_draft_files",
            {
                "files": [
                    {
                        "path": "private-name.py",
                        "expected_sha256": "0" * 64,
                        "edits": [{"before": "private-old", "after": "private-new"}],
                    }
                ]
            },
            "SHA256_FROM_READ_DRAFT_FILES",
        ),
    ),
)
def test_draft_shape_errors_return_one_fixed_recovery_path(
    name: str,
    arguments: dict[str, object],
    expected_example: str,
) -> None:
    payload = dispatch_meta_tool(_meta(), name, arguments)
    rendered = json.dumps(payload, ensure_ascii=False)

    assert payload["error"] == "invalid_tool_arguments"
    assert expected_example in str(payload["minimal_argument_example"])
    assert "allowed/required properties" in str(payload["recovery"])
    assert "without another tool" in str(payload["recovery"])
    assert "read_generation_guide" not in str(payload["recovery"])
    assert "one corrected call" in str(payload["recovery"])
    assert "parameter-shape matrix" in str(payload["recovery"])
    for secret in ("private-name.py", "private-old", "private-new"):
        assert secret not in rendered


def test_draft_read_duplicate_paths_fail_before_execution_with_fixed_shape() -> None:
    payload = dispatch_meta_tool(
        _meta(),
        "read_draft_files",
        {
            "files": [
                {"path": "same-private.py", "offset": 0},
                {"path": "same-private.py", "offset": 10},
            ]
        },
    )
    rendered = json.dumps(payload, ensure_ascii=False)

    assert payload["error"] == "invalid_tool_arguments"
    assert "each path at most once" in str(payload["message"])
    assert payload["minimal_argument_example"] == '{"files":[{"path":"module.py"}]}'
    assert "parameter-shape matrix" in str(payload["recovery"])
    assert "same-private.py" not in rendered


def test_patch_noop_fails_before_execution_without_echoing_values() -> None:
    private_path = "private-noop.py"
    private_text = "private source fragment"
    meta = _meta()
    called = False

    def execute(_name: str, _arguments: dict[str, object]) -> dict[str, object]:
        nonlocal called
        called = True
        return {"status": "ok"}

    meta._execute = execute
    payload = dispatch_meta_tool(
        meta,
        "patch_draft_files",
        {
            "files": [
                {
                    "path": private_path,
                    "expected_sha256": "0" * 64,
                    "replacements": [{"old": private_text, "new": private_text}],
                }
            ]
        },
    )
    rendered = json.dumps(payload, ensure_ascii=False)

    assert called is False
    assert payload["error"] == "invalid_tool_arguments"
    assert "$.files[0].replacements[0]" in str(payload["message"])
    assert payload["recovery"] == (
        "Remove this no-op replacement; do not retry it unchanged."
    )
    assert private_path not in rendered
    assert private_text not in rendered


def test_draft_symbol_schema_rejects_mixed_mode_without_echoing_values() -> None:
    private_path = "private-symbol-file.py"
    private_symbol = "private_symbol()"
    payload = dispatch_meta_tool(
        _meta(),
        "read_draft_files",
        {
            "files": [
                {
                    "path": private_path,
                    "symbol": private_symbol,
                    "offset": 0,
                }
            ]
        },
    )
    rendered = json.dumps(payload, ensure_ascii=False)

    assert payload["error"] == "invalid_tool_arguments"
    assert payload["category"] == "validation_error"
    assert payload["minimal_argument_example"] == ('{"files":[{"path":"module.py"}]}')
    assert private_path not in rendered
    assert private_symbol not in rendered


def test_meta_schema_errors_do_not_echo_nested_values() -> None:
    payload = dispatch_meta_tool(
        _meta(),
        "call_tool",
        {
            "name": "query_apex_urls",
            "arguments": {"limit": "secret-limit"},
            "secret-extra": "secret-meta-value",
        },
    )
    rendered = json.dumps(payload)

    assert payload["error"] == "invalid_tool_arguments"
    assert "secret-limit" not in rendered
    assert "secret-meta-value" not in rendered


@pytest.mark.parametrize(
    ("arguments", "expected_detail"),
    (
        ({"body_match_limit": 11}, "$.body_match_limit must be at most 10"),
        (
            {"body_match_context_chars": 1001},
            "$.body_match_context_chars must be at most 1000",
        ),
        (
            {"body_query": "x" * 201},
            "$.body_query must contain at most 200 character(s)",
        ),
        (
            {"body_queries": ["x" * 201]},
            "$.body_queries[0] must contain at most 200 character(s)",
        ),
    ),
)
def test_live_fetch_schema_errors_state_exact_bounds_without_echoing_values(
    arguments: dict[str, object],
    expected_detail: str,
) -> None:
    payload = dispatch_meta_tool(
        _meta(),
        "fetch_live_url",
        {"response_handle": "live:" + ("a" * 24), **arguments},
    )

    assert payload["error"] == "invalid_tool_arguments"
    assert expected_detail in str(payload["message"])
    assert "x" * 201 not in json.dumps(payload)


@pytest.mark.parametrize(
    ("request_headers", "expected_detail"),
    (
        (
            {f"X-{index}": "value" for index in range(9)},
            "$.request_headers must contain at most 8 properties",
        ),
        (
            {"X-Test": "x" * 1025},
            "$.request_headers.* must contain at most 1024 character(s)",
        ),
    ),
)
def test_live_fetch_request_header_schema_errors_do_not_echo_values(
    request_headers: dict[str, str],
    expected_detail: str,
) -> None:
    payload = dispatch_meta_tool(
        _meta(),
        "fetch_live_url",
        {"url": "https://example.test", "request_headers": request_headers},
    )

    rendered = json.dumps(payload)
    assert payload["error"] == "invalid_tool_arguments"
    assert expected_detail in str(payload["message"])
    assert "x" * 1025 not in rendered


def test_bootstrap_uses_only_the_audited_executor_and_compacts_results() -> None:
    meta = _meta()
    calls: list[tuple[str, dict[str, object]]] = []

    def execute(name: str, arguments: dict[str, object]) -> dict[str, object]:
        calls.append((name, arguments))
        if name == "count_apex_evidence":
            return {
                "status": "ok",
                "apex_hostname": "example.com",
                "url_count": 2,
                "capture_count": 1,
                "successful_capture_count": 1,
                "unapproved": "must disappear",
            }
        assert name == "query_captures"
        return {
            "status": "ok",
            "limit": 10,
            "offset": 0,
            "items": [
                {
                    "capture_id": 7,
                    "url": "https://example.com/" + "x" * 500,
                    "http_status": 200,
                    "content_type": "text/html;" + "x" * 200,
                    "has_artifact": True,
                    "storage_path": "/secret/physical/path",
                }
            ],
        }

    meta._execute = execute
    payload = dispatch_meta_tool(meta, BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME, {})
    rendered = json.dumps(payload)

    assert calls == [
        ("count_apex_evidence", {}),
        ("query_captures", {"limit": 10, "offset": 0}),
    ]
    assert set(payload) == {
        "status",
        "count_apex_evidence",
        "query_captures",
        "capture_ids",
    }
    assert payload["capture_ids"] == [7]
    assert "/secret/physical/path" not in rendered
    assert "must disappear" not in rendered
    assert len(payload["query_captures"]["items"][0]["url"]) == 300
    assert len(payload["query_captures"]["items"][0]["content_type"]) == 100


def test_bootstrap_stops_after_upstream_evidence_failure() -> None:
    meta = _meta()
    calls: list[str] = []
    meta._execute = lambda name, arguments: (
        calls.append(name) or {"status": "error", "error": "database_unavailable"}
    )

    payload = dispatch_meta_tool(meta, BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME, {})

    assert calls == ["count_apex_evidence"]
    assert payload["status"] == "error"
    assert payload["query_captures"] == {
        "status": "skipped",
        "error": "upstream_evidence_unavailable",
        "items": [],
    }


@pytest.mark.parametrize("entry", ["call_direct_tool", "call_tool"])
def test_executor_exception_is_fail_closed_and_value_free(entry: str) -> None:
    meta = _meta()

    def explode(name: str, arguments: dict[str, object]) -> dict[str, object]:
        raise RuntimeError("secret-dispatch-value")

    meta._execute = explode
    if entry == "call_direct_tool":
        payload = meta.call_direct_tool("read_generation_guide", {})
    else:
        payload = meta.call_tool("query_apex_urls", {})

    assert payload == {"status": "error", "error": "tool_execution_failed"}
    assert "secret-dispatch-value" not in json.dumps(payload)


def test_catalog_handler_mismatch_fails_closed() -> None:
    meta = _meta()
    meta._execute = lambda name, arguments: {
        "status": "error",
        "error": "unknown_tool",
        "tool": name,
    }

    assert meta.call_tool("query_apex_urls", {}) == {
        "status": "error",
        "error": "tool_handler_unavailable",
    }


def test_catalog_rejects_missing_duplicate_and_reserved_names(monkeypatch) -> None:
    original = site_ai_tool_definitions()

    monkeypatch.setattr(
        mcp_meta,
        "site_ai_tool_definitions",
        lambda: [*original, dict(original[0])],
    )
    with pytest.raises(ValueError, match="duplicate"):
        _meta()

    monkeypatch.setattr(
        mcp_meta,
        "site_ai_tool_definitions",
        lambda: [
            item for item in original if item["name"] != BUILD_DIRECT_TOOL_NAMES[0]
        ],
    )
    with pytest.raises(ValueError, match="missing from catalog"):
        _meta()

    collision = dict(original[0])
    collision["name"] = "list_tools"
    monkeypatch.setattr(
        mcp_meta,
        "site_ai_tool_definitions",
        lambda: [*original, collision],
    )
    with pytest.raises(ValueError, match="reserved"):
        _meta()


def test_generic_file_tools_support_nested_files_and_independent_cas(
    tmp_path: Path,
) -> None:
    meta = SiteAiMetaTools(_file_context(tmp_path))
    created = dispatch_meta_tool(
        meta,
        "write_draft_files",
        {
            "files": [
                {
                    "path": "extractors/article.py",
                    "content": "VALUE = 1\n",
                },
                {
                    "path": "templates/article.html",
                    "content": "<article>{{ body }}</article>",
                },
            ]
        },
    )
    assert [item["action"] for item in created["items"]] == ["created", "created"]

    read = dispatch_meta_tool(
        meta,
        "read_draft_files",
        {"files": [{"path": "extractors/article.py"}]},
    )
    digest = read["items"][0]["sha256"]
    replaced = dispatch_meta_tool(
        meta,
        "write_draft_files",
        {
            "files": [
                {
                    "path": "extractors/article.py",
                    "content": "VALUE = 2\n",
                    "expected_sha256": digest,
                }
            ]
        },
    )
    assert replaced["items"][0]["action"] == "replaced"

    new_digest = hashlib.sha256(b"VALUE = 2\n").hexdigest()
    deleted = dispatch_meta_tool(
        meta,
        "delete_draft_files",
        {
            "files": [
                {
                    "path": "extractors/article.py",
                    "expected_sha256": new_digest,
                }
            ]
        },
    )
    assert deleted["deleted_count"] == 1
    assert not (tmp_path / "extractors/article.py").exists()
    assert (tmp_path / "templates/article.html").is_file()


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
    assert initialized["result"]["serverInfo"]["name"] == "webarchiver-site-ai"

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

    monkeypatch.setattr(mcp_server, "dispatch_meta_tool", explode)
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
        mcp_server,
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


def test_only_initialized_notification_is_accepted_without_dispatch(
    monkeypatch,
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(
        mcp_server,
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


def test_stdio_validate_candidate_fails_closed_without_executing_candidate(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "executed.txt"
    (tmp_path / "router.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n"
        "def run(ctx, request):\n    return None\n",
        encoding="utf-8",
    )
    (tmp_path / "lifecycle.py").write_text(
        "LIMITS = {}\n"
        "def prepare(ctx):\n    return None\n"
        "def trial(ctx):\n    return None\n",
        encoding="utf-8",
    )
    context = _file_context(tmp_path)
    context.global_limits = None
    context.candidate_validator = None

    payload = dispatch_meta_tool(
        SiteAiMetaTools(context),
        "validate_candidate",
        {},
    )

    assert payload["status"] == "error"
    assert payload["error"] == "validation_unavailable"
    assert not marker.exists()


def test_cli_configuration_registers_only_a_stdio_mcp_process() -> None:
    flags = codex_mcp_config_flags(
        "webarchiver",
        command="python",
        args=["-m", "webarchiver.site_ai.mcp_server"],
        env_vars=[BROKER_SOCKET_ENV, BROKER_TOKEN_ENV],
        default_tools_approval_mode="approve",
        required=True,
    )
    joined = " ".join(flags)
    assert "mcp_servers.webarchiver.command=python" in joined
    assert (
        'mcp_servers.webarchiver.args=["-m", "webarchiver.site_ai.mcp_server"]'
        in joined
    )
    assert "mcp_servers.webarchiver.required=true" in joined
    assert "http" not in joined
    assert "socket" not in joined

    argv = build_claude_argv(
        json_schema='{"type":"object"}',
        permission_mode="plan",
        mcp_config_path="/tmp/mcp.json",
        allowed_tools=["mcp__webarchiver__list_tools"],
    )
    assert "--mcp-config" in argv
    assert "--strict-mcp-config" in argv
    assert "mcp__webarchiver__list_tools" in argv
