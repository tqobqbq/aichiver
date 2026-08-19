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
