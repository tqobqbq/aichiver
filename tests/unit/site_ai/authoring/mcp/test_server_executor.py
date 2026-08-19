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
def test_bootstrap_uses_only_the_audited_executor_and_compacts_results() -> None:
    meta = _meta()
    calls: list[tuple[str, dict[str, object]]] = []

    def execute(name: str, arguments: dict[str, object]) -> dict[str, object]:
        calls.append((name, arguments))
        if name == "count_apex_evidence":
            return {
                "status": "ok",
                "apex_domain": "example.com",
                "url_count": 2,
                "capture_count": 1,
                "successful_capture_count": 1,
                "artifact_count": 1,
                "unapproved": "must disappear",
            }
        if name == "query_apex_urls":
            return {
                "status": "ok",
                "limit": 10,
                "offset": 0,
                "total": 2,
                "items": [
                    {
                        "url_id": 3,
                        "url": "https://example.com/" + "y" * 500,
                        "score": 1,
                        "topic_score": 2,
                        "last_http_status": 200,
                        "last_complete_get_capture": {"kind": "get", "id": "7"},
                        "unapproved": "must disappear",
                    }
                ],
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
                    "artifact_id": 9,
                    "artifact_size_bytes": 123,
                    "storage_path": "/secret/physical/path",
                }
            ],
        }

    meta._execute = execute
    payload = dispatch_meta_tool(meta, BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME, {})
    rendered = json.dumps(payload)

    assert calls == [
        ("count_apex_evidence", {}),
        ("query_apex_urls", {"limit": 10, "offset": 0}),
        ("query_captures", {"limit": 10, "offset": 0}),
    ]
    assert set(payload) == {
        "status",
        "count_apex_evidence",
        "query_urls",
        "query_captures",
        "capture_ids",
        "artifact_ids",
    }
    assert payload["capture_ids"] == [7]
    assert payload["artifact_ids"] == [9]
    assert "/secret/physical/path" not in rendered
    assert "must disappear" not in rendered
    assert len(payload["query_urls"]["items"][0]["url"]) == 300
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
    assert payload["query_urls"] == {
        "status": "skipped",
        "error": "upstream_evidence_unavailable",
        "items": [],
    }
    assert payload["query_captures"] == {
        "status": "skipped",
        "error": "upstream_evidence_unavailable",
        "items": [],
    }
    assert payload["capture_ids"] == []
    assert payload["artifact_ids"] == []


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
