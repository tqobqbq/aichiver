from __future__ import annotations

import json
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


@pytest.mark.parametrize(
    "value",
    (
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
) -> None:
    session_root = codex_home / "sessions/2026/07/25"
    session_root.mkdir(parents=True)
    rollout = session_root / f"rollout-2026-07-25T13-39-19-{session_id}.jsonl"
    rollout.write_text(
        "\n".join(json.dumps(event) for event in events),
        encoding="utf-8",
    )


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
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"host_path": (internal_path,)},
    )

    assert audit["passed"] is True
    assert audit["checked_chars"] == 2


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


def test_codex_jsonl_audit_checks_malformed_stream_lines() -> None:
    forbidden_path = "/root/projects/aichiver/private"

    audit = audit_codex_jsonl_model_visible_output(
        f"not-json {forbidden_path}",
        forbidden_values={"host_path": (forbidden_path,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["host_path"] >= 1
