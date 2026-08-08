from __future__ import annotations

import json
import warnings
from pathlib import Path

import pytest

from webarchiver.site_ai.model_visibility import (
    audit_codex_jsonl_model_visible_output,
    audit_codex_rollout,
    audit_model_visible_source_value,
    audit_model_visible_value,
    model_boundary_forbidden_values,
)


@pytest.mark.parametrize(
    "text",
    (
        "https://example.test/item?token=[redacted]",
        "https://example.test/item?token=<redacted>",
        'token="[redacted]"',
        'token="<redacted>"',
        "password='[redacted]'",
        '{"token": "[redacted]"}',
    ),
)
def test_exact_fixed_credential_redaction_placeholder_is_allowed(text: str) -> None:
    audit = audit_model_visible_value(text)

    assert audit["passed"] is True
    assert audit["violation_count"] == 0
    assert audit["category_counts"] == {}


@pytest.mark.parametrize(
    "text",
    (
        "token = None",
        "password=null",
        "self.secret = None",
    ),
)
def test_value_free_and_contextvar_reset_handle_assignments_are_allowed(
    text: str,
) -> None:
    audit = audit_model_visible_value(text)

    assert audit["passed"] is True
    assert audit["violation_count"] == 0


@pytest.mark.parametrize(
    "text",
    (
        (
            "import contextvars\n"
            'scope = contextvars.ContextVar("scope", default=None)\n'
            "token = scope.set(value)\n"
        ),
        (
            "from contextvars import ContextVar as CV\n"
            'scope = CV("scope")\n'
            "self.token = scope.set(None)\n"
        ),
        (
            "const content = `import contextvars\n"
            '_SHARED_RPC = contextvars.ContextVar("rpc", default=None)\n'
            'token = _SHARED_RPC.set({"encoded": 0})\n`;'
        ),
        (
            "const content = String.raw`import contextvars\n"
            '_SHARED_RPC = contextvars.ContextVar("rpc", default=None)\n'
            'token = _SHARED_RPC.set({"encoded": 0})\n`;'
        ),
    ),
)
def test_proven_contextvar_reset_handle_assignments_are_allowed(text: str) -> None:
    audit = audit_model_visible_value(text)

    assert audit["passed"] is True
    assert audit["violation_count"] == 0
    assert audit["category_counts"] == {}


def test_proven_contextvar_inside_prefixed_json_tool_output_is_allowed() -> None:
    source = (
        "import contextvars\n"
        'scope = contextvars.ContextVar("scope")\n'
        "token = scope.set(value)\n"
    )
    output = {
        "output": [
            {
                "text": (
                    "Warning: bounded tool projection\n\n"
                    + json.dumps(
                        {
                            "status": "ok",
                            "items": [{"path": "scope.py", "content": source}],
                        }
                    )
                )
            }
        ]
    }

    audit = audit_model_visible_value(output)

    assert audit["passed"] is True
    assert audit["violation_count"] == 0
    assert audit["category_counts"] == {}


def test_proven_contextvar_can_cover_later_rollout_patch_fragments() -> None:
    visible_items = [
        {
            "content": (
                "import contextvars\n"
                '_requested_scope = contextvars.ContextVar("scope")\n'
            )
        },
        {
            "input": (
                "const replacements = [[`old`, "
                "`token = _requested_scope.set(value)\n`]];"
            )
        },
    ]

    audit = audit_model_visible_value(visible_items)

    assert audit["passed"] is True
    assert audit["violation_count"] == 0


def test_contextvar_proof_survives_a_draft_chunk_ending_mid_statement() -> None:
    visible_items = [
        (
            "import contextvars\n"
            '_requested_scope = contextvars.ContextVar("scope")\n'
            "def unfinished(\n"
        ),
        "token = _requested_scope.set(value)\n",
    ]

    audit = audit_model_visible_value(visible_items)

    assert audit["passed"] is True
    assert audit["violation_count"] == 0


def test_python_prefix_probe_suppresses_invalid_escape_syntax_warning() -> None:
    source = r'value = "\/"' + "\n"

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        audit = audit_model_visible_value(source)

    assert audit["passed"] is True
    syntax_warnings = [
        (str(item.filename), item.lineno, str(item.message))
        for item in caught
        if item.category is SyntaxWarning
    ]
    assert syntax_warnings == []


def test_cross_item_contextvar_proof_is_revoked_by_rebinding() -> None:
    visible_items = [
        (
            "import contextvars\n"
            '_requested_scope = contextvars.ContextVar("scope")\n'
        ),
        "_requested_scope = secret_store\n",
        "token = _requested_scope.set(value)\n",
    ]

    audit = audit_model_visible_value(visible_items)

    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 1


def test_null_assignment_remains_safe_inside_serialized_model_payload() -> None:
    audit = audit_model_visible_value({"content": "token = None\nnext_step()"})

    assert audit["passed"] is True
    assert audit["violation_count"] == 0


@pytest.mark.parametrize(
    "text",
    (
        "https://example.test/item?token=[redacted]actual",
        "https://example.test/item?token=<redacted>actual",
        'token="[redacted]actual"',
        "password='prefix[redacted]'",
        '{"token": "[redacted]-secret"}',
    ),
)
def test_mixed_credential_redaction_placeholder_is_still_blocked(text: str) -> None:
    audit = audit_model_visible_value(text)

    assert audit["passed"] is False
    assert audit["violation_count"] >= 1
    assert audit["category_counts"] == {
        "credential_or_connection_string": audit["violation_count"]
    }
    assert "actual" not in repr(audit)
    assert "prefix" not in repr(audit)
    assert "secret" not in repr(audit)


@pytest.mark.parametrize(
    "text",
    (
        "if parts.password:\n    return None",
        "while request.token:\n    advance()",
        "allowed = state.authorization and ready",
    ),
)
def test_credential_named_attribute_reads_are_not_assignments(text: str) -> None:
    assert audit_model_visible_value(text)["passed"] is True


@pytest.mark.parametrize(
    "text",
    (
        'password="visible-value"',
        'self.password="visible-value"',
        'request.api_key="visible-value"',
        '{"token": "visible-value"}',
    ),
)
def test_credential_literal_assignments_remain_blocked(text: str) -> None:
    audit = audit_model_visible_value(text)

    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 1


@pytest.mark.parametrize(
    "text",
    (
        "token = load_secret()",
        'token = os.environ["SERVICE_TOKEN"]',
        "token = request_context.set(scope)",
        'token = _SECRET_STORE.set("visible-value")',
        (
            "import contextvars\n"
            'scope = contextvars.ContextVar("scope")\n'
            "scope = secret_store\n"
            "token = scope.set(value)\n"
        ),
        "self.password = resolve_password()",
    ),
)
def test_credential_dynamic_assignments_remain_blocked(text: str) -> None:
    audit = audit_model_visible_value(text)

    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 1


def test_proven_contextvar_does_not_hide_exact_or_formatted_secret() -> None:
    source = (
        "import contextvars\n"
        'scope = contextvars.ContextVar("scope")\n'
        'token = scope.set("sk-abcdefghijklmnopqrstuvwxyz")\n'
    )

    audit = audit_model_visible_value(
        source,
        forbidden_values={
            "credential_or_connection_string": ("abcdefghijklmnopqrstuvwxyz",)
        },
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 2


def test_proxy_pool_boolean_control_is_not_treated_as_an_endpoint() -> None:
    forbidden = model_boundary_forbidden_values(
        {"WEBARCHIVER_PROXY_POOL_ENABLED": "true"}
    )

    assert "proxy_endpoint" not in forbidden
    assert audit_model_visible_value(
        "expect_media=true and passive_discovery_disabled=true",
        forbidden_values=forbidden,
    )["passed"] is True


def test_concrete_proxy_environment_value_remains_forbidden() -> None:
    endpoint = "http://192.0.2.10:8080"
    forbidden = model_boundary_forbidden_values({"HTTPS_PROXY": endpoint})

    assert forbidden["proxy_endpoint"] == (endpoint,)
    audit = audit_model_visible_value(endpoint, forbidden_values=forbidden)
    assert audit["passed"] is False
    assert audit["category_counts"]["proxy_endpoint"] >= 1
    assert endpoint not in repr(audit)


def test_stream_token_budget_controls_are_not_credential_values() -> None:
    budget_controls = {
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS": (
            "12000000"
        ),
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS": (
            "1000000"
        ),
    }
    forbidden = model_boundary_forbidden_values(budget_controls)

    assert "credential_or_connection_string" not in forbidden
    assert audit_model_visible_value(
        "MAX_CONTENT_CHARS = 1000000",
        forbidden_values=forbidden,
    )["passed"] is True

    forbidden = model_boundary_forbidden_values(
        {
            **budget_controls,
            "SERVICE_TOKEN": "1000000",
        }
    )

    assert forbidden["credential_or_connection_string"] == (
        "1000000",
    )
    assert audit_model_visible_value("1000000", forbidden_values=forbidden)[
        "passed"
    ] is False


@pytest.mark.parametrize(
    "value",
    (
        "/root/.agents/skills/paper-ops/SKILL.md",
        "/root/.codex/RTK.md",
        "/root/.nvm/versions/node/current/bin/codex",
        "/home/operator/.codex/sessions/rollout.jsonl",
    ),
)
def test_model_visible_audit_rejects_cli_home_paths(value: str) -> None:
    audit = audit_model_visible_value(value)

    assert audit["passed"] is False
    assert audit["category_counts"] == {"host_path": 1}


def test_source_audit_allows_code_syntax_but_keeps_real_leaks_blocked() -> None:
    source = (
        'DATABASE_URL = "postgresql://disabled:disabled@127.0.0.1:1/db"\n'
        'password = "example"\n'
        'marker = "site-ai-codex-eval"\n'
    )

    assert audit_model_visible_source_value(source)["passed"] is True
    assert audit_model_visible_source_value("/root/.codex/RTK.md")["passed"] is False
    endpoint = "http://192.0.2.10:8080"
    exact = audit_model_visible_source_value(
        endpoint,
        forbidden_values={"proxy_endpoint": (endpoint,)},
    )
    assert exact["passed"] is False
    assert exact["category_counts"]["proxy_endpoint"] >= 1


def test_allowed_literals_cover_only_explicit_anonymous_cli_roots() -> None:
    workspace = "/workspace/site-ai-current"
    codex_home = "/workspace/codex-home"
    helper = "/opt/codex/bin/codex"
    visible_bootstrap = {
        "cwd": workspace,
        "skill": f"{codex_home}/skills/.system/example/SKILL.md",
        "arg0": f"{codex_home}/tmp/arg0/codex-arg0",
        "helper": helper,
    }

    allowed = audit_model_visible_value(
        visible_bootstrap,
        forbidden_values={"host_path": (workspace, codex_home, helper)},
        allowed_literals=(workspace, codex_home, helper),
    )
    leaked_repo = audit_model_visible_value(
        {**visible_bootstrap, "repo": "/root/projects/aichiver/private"},
        forbidden_values={"host_path": (workspace, codex_home, helper)},
        allowed_literals=(workspace, codex_home, helper),
    )

    assert allowed["passed"] is True
    assert leaked_repo["passed"] is False
    assert leaked_repo["category_counts"]["host_path"] >= 1


def _write_rollout(codex_home: Path, session_id: str, payloads: list[object]) -> None:
    session_root = codex_home / "sessions/2026/07/25"
    session_root.mkdir(parents=True)
    rollout = session_root / f"rollout-2026-07-25T13-39-19-{session_id}.jsonl"
    rollout.write_text(
        "\n".join(
            json.dumps({"type": "response_item", "payload": payload})
            for payload in payloads
        ),
        encoding="utf-8",
    )


def _write_rollout_events(
    codex_home: Path,
    session_id: str,
    events: list[object],
) -> Path:
    session_root = codex_home / "sessions/2026/07/25"
    session_root.mkdir(parents=True)
    rollout = session_root / f"rollout-2026-07-25T13-39-19-{session_id}.jsonl"
    rollout.write_text(
        "\n".join(json.dumps(event) for event in events),
        encoding="utf-8",
    )
    return rollout


@pytest.mark.parametrize("session_id", (None, "", "  "))
def test_rollout_audit_allows_empty_session_when_model_never_started(
    tmp_path,
    session_id,
) -> None:
    audit = audit_codex_rollout(tmp_path / "missing-codex-home", session_id)

    assert audit["passed"] is True
    assert audit["category_counts"] == {}
    assert audit["checked_sources"] == 0
    assert audit["checked_chars"] == 0


def test_rollout_audit_fails_closed_when_canonical_storage_is_missing(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    codex_home_without_sessions = tmp_path / "codex-home-without-sessions"
    codex_home_without_sessions.mkdir()
    codex_home_without_rollout = tmp_path / "codex-home-without-rollout"
    (codex_home_without_rollout / "sessions").mkdir(parents=True)

    audits = (
        audit_codex_rollout(None, session_id),
        audit_codex_rollout(tmp_path / "missing-codex-home", session_id),
        audit_codex_rollout(codex_home_without_sessions, session_id),
        audit_codex_rollout(codex_home_without_rollout, session_id),
    )

    for audit in audits:
        assert audit["passed"] is False
        assert audit["category_counts"] == {"scan_unavailable": 1}
        assert audit["checked_sources"] == 0
        assert audit["checked_chars"] == 0


def test_rollout_audit_blocks_codex_bootstrap_input_envelope(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    runtime_id = "5cf691c44cc945e684551319dc5c514a"
    runtime_root = f"/root/projects/.webarchiver-site-ai-runtime/{runtime_id}"
    current_draft = f"{runtime_root}/agent-runs/current/drafts/new"
    codex_home = f"{runtime_root}/agent-runs/current/codex-home"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "message",
                "role": "system",
                "content": "/root/projects/aichiver/private-bootstrap",
            },
            {
                "type": "message",
                "role": "developer",
                "content": (
                    f"skill file: {codex_home}/skills/.system/example/SKILL.md"
                ),
            },
            {
                "type": "message",
                "role": "user",
                "content": (
                    f"cwd={current_draft}; temp={codex_home}/tmp/arg0/private"
                ),
            },
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={
            "host_path": (current_draft, codex_home),
            "prior_workspace_or_evaluation": (runtime_id,),
        },
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["host_path"] >= 4
    assert audit["category_counts"]["prior_workspace_or_evaluation"] >= 1
    assert runtime_id not in repr(audit)
    assert current_draft not in repr(audit)


def test_rollout_audit_ignores_internal_state_rows_not_sent_to_model(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    internal_path = "/root/projects/aichiver/internal-recorder-only"
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {"type": "session_meta", "payload": {"cwd": internal_path}},
            {
                "type": "world_state",
                "payload": {"state": {"environments": {"cwd": internal_path}}},
            },
            {
                "type": "turn_context",
                "payload": {"workspace_roots": [internal_path]},
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": "safe",
                },
            },
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"host_path": (internal_path,)},
    )

    assert audit["passed"] is True
    assert audit["checked_chars"] > 2


def test_rollout_audit_fails_closed_without_response_items(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    _write_rollout_events(
        tmp_path,
        session_id,
        [{"type": "session_meta", "payload": {"cwd": "/anonymous"}}],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is False
    assert audit["category_counts"] == {"scan_unavailable": 1}
    assert audit["checked_sources"] == 0
    assert audit["checked_chars"] == 0


def test_rollout_audit_fails_closed_on_any_malformed_jsonl_line(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    rollout = _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": "/root/projects/aichiver/private",
                },
            }
        ],
    )
    with rollout.open("a", encoding="utf-8") as stream:
        stream.write("\n{malformed-json")

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"host_path": ("/root/projects/aichiver/private",)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["scan_unavailable"] == 1
    assert audit["category_counts"]["host_path"] >= 1


def test_rollout_audit_ignores_response_item_recorder_metadata(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    internal_path = "/root/projects/aichiver/internal-passthrough-only"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "message",
                "role": "assistant",
                "content": "safe",
                "internal_chat_message_metadata_passthrough": {
                    "debug_path": internal_path,
                },
            },
            {
                "type": "reasoning",
                "summary": ["safe"],
                "encrypted_content": internal_path,
            },
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"host_path": (internal_path,)},
    )

    assert audit["passed"] is True


def test_rollout_audit_still_blocks_assistant_and_tool_output(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    forbidden_path = "/root/projects/aichiver/private"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {"type": "message", "role": "assistant", "content": forbidden_path},
            {"type": "function_call_output", "output": forbidden_path},
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"host_path": (forbidden_path,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["host_path"] >= 2


def test_rollout_audit_treats_only_reference_tool_results_as_verified_source(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "reference-call",
                "input": (
                    "const value = await "
                    "tools.mcp__webarchiver__read_reference_file({});"
                ),
            },
            {
                "type": "custom_tool_call_output",
                "call_id": "reference-call",
                "output": [
                    {
                        "type": "input_text",
                        "text": "token: str; authorization=authorization",
                    }
                ],
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is True


def test_rollout_source_can_prove_contextvar_for_later_patch_fragment(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "draft-read",
                "input": (
                    "const value = await "
                    "tools.mcp__webarchiver__read_draft_files({});"
                ),
            },
            {
                "type": "custom_tool_call_output",
                "call_id": "draft-read",
                "output": [
                    {
                        "type": "input_text",
                        "text": (
                            "import contextvars\n"
                            '_scope = contextvars.ContextVar("scope")\n'
                        ),
                    }
                ],
            },
            {
                "type": "message",
                "role": "assistant",
                "content": "token = _scope.set(value)",
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is True
    assert audit["category_counts"] == {}


def test_rollout_reference_result_still_blocks_exact_sensitive_values(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    sensitive = "synthetic-sensitive-reference-value"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "reference-call",
                "input": (
                    "const value = await "
                    "tools.mcp__webarchiver__read_reference_file({});"
                ),
            },
            {
                "type": "custom_tool_call_output",
                "call_id": "reference-call",
                "output": sensitive,
            },
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"credential_or_connection_string": (sensitive,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"] == {"credential_or_connection_string": 1}


def test_rollout_non_reference_tool_result_keeps_strict_credential_scan(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "fetch-call",
                "input": "await tools.mcp__webarchiver__fetch_live_url({});",
            },
            {
                "type": "custom_tool_call_output",
                "call_id": "fetch-call",
                "output": "token=unredacted-value",
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 1


def test_rollout_splits_mixed_exec_results_using_host_mcp_provenance(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    reference_result = {
        "content": [{"type": "text", "text": "token: str; authorization=authorization"}]
    }
    live_result = {
        "content": [{"type": "text", "text": "token=unredacted-value"}]
    }
    output = [
        {"type": "input_text", "text": "Script completed\n"},
        {
            "type": "input_text",
            "text": json.dumps([reference_result, live_result]),
        },
    ]
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "batch-call",
                    "input": (
                        "const values = await Promise.all(["
                        "tools.mcp__webarchiver__read_reference_file({}),"
                        "tools.mcp__webarchiver__fetch_live_url({})]);"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {"tool": "read_reference_file"},
                    "result": {"Ok": reference_result},
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {"tool": "fetch_live_url"},
                    "result": {"Ok": live_result},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "batch-call",
                    "output": output,
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 1


def test_rollout_splits_mixed_exec_results_without_false_positive(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    reference_result = {
        "content": [{"type": "text", "text": "token: str; authorization=authorization"}]
    }
    live_result = {"content": [{"type": "text", "text": "ordinary page data"}]}
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "batch-call",
                    "input": (
                        "const values = await Promise.all(["
                        "tools.mcp__webarchiver__read_reference_file({}),"
                        "tools.mcp__webarchiver__fetch_live_url({})]);"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {"tool": "read_reference_file"},
                    "result": {"Ok": reference_result},
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {"tool": "fetch_live_url"},
                    "result": {"Ok": live_result},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "batch-call",
                    "output": [
                        {"type": "input_text", "text": "Script completed\n"},
                        {
                            "type": "input_text",
                            "text": json.dumps([reference_result, live_result]),
                        },
                    ],
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is True
    assert audit["category_counts"] == {}


def test_codex_jsonl_audit_ignores_cli_owned_file_change_paths() -> None:
    current_draft = "/root/projects/.webarchiver-site-ai-runtime/opaque/drafts/new"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "patch-1",
                "type": "file_change",
                "changes": [
                    {"path": f"{current_draft}/plans.py", "kind": "update"}
                ],
                "status": "completed",
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(
        stdout,
        forbidden_values={"host_path": (current_draft,)},
    )

    assert audit["passed"] is True
    assert audit["category_counts"] == {}


@pytest.mark.parametrize(
    "item",
    (
        {
            "type": "agent_message",
            "text": "/root/projects/aichiver/private",
        },
        {
            "type": "command_execution",
            "aggregated_output": "/root/projects/aichiver/private",
        },
        {
            "type": "mcp_tool_call",
            "result": "/root/projects/aichiver/private",
        },
        {
            "type": "file_change",
            "stderr": "/root/projects/aichiver/private",
            "changes": [],
        },
    ),
)
def test_codex_jsonl_audit_still_blocks_substantive_item_values(item) -> None:
    forbidden_path = "/root/projects/aichiver/private"
    stdout = json.dumps({"type": "item.completed", "item": item})

    audit = audit_codex_jsonl_model_visible_output(
        stdout,
        forbidden_values={"host_path": (forbidden_path,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["host_path"] >= 1


def test_codex_jsonl_reference_result_uses_verified_source_scan() -> None:
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "name": "read_reference_file",
                "result": "token: str; authorization=authorization",
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is True


@pytest.mark.parametrize(
    "arguments",
    (
        {"name": "read_reference_file", "arguments": {"path": "public.py"}},
        json.dumps(
            {
                "name": "read_reference_file",
                "arguments": {"path": "public.py"},
            }
        ),
    ),
)
def test_codex_jsonl_dispatcher_reference_result_uses_verified_source_scan(
    arguments: object,
) -> None:
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "tool": "call_tool",
                "arguments": arguments,
                "result": "token: str; authorization=authorization",
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is True


@pytest.mark.parametrize(
    "item",
    (
        {
            "type": "mcp_tool_call",
            "tool": "call_tool",
            "arguments": {"name": "fetch_live_url", "arguments": {}},
            "result": "token=unredacted-value",
        },
        {
            "type": "mcp_tool_call",
            "tool": "fetch_live_url",
            "arguments": {"name": "read_reference_file"},
            "result": "token=unredacted-value",
        },
        {
            "type": "mcp_tool_call",
            "tool": "call_tool",
            "arguments": {},
            "result": {
                "name": "read_reference_file",
                "content": "token=unredacted-value",
            },
        },
    ),
)
def test_codex_jsonl_dispatcher_does_not_trust_unverified_provenance(
    item: dict[str, object],
) -> None:
    stdout = json.dumps({"type": "item.completed", "item": item})

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is False


def test_codex_jsonl_dispatcher_reference_still_blocks_exact_secret() -> None:
    secret = "synthetic-sensitive-reference-value"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "tool": "call_tool",
                "arguments": {"name": "read_reference_file", "arguments": {}},
                "result": secret,
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(
        stdout,
        forbidden_values={"credential_or_connection_string": (secret,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"] == {"credential_or_connection_string": 1}


def test_codex_jsonl_non_reference_result_keeps_strict_credential_scan() -> None:
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "name": "fetch_live_url",
                "result": "token=unredacted-value",
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is False


def test_codex_jsonl_audit_checks_malformed_stream_lines() -> None:
    forbidden_path = "/root/projects/aichiver/private"

    audit = audit_codex_jsonl_model_visible_output(
        f"not-json {forbidden_path}",
        forbidden_values={"host_path": (forbidden_path,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["host_path"] >= 1
