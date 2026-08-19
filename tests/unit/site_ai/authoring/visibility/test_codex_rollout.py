from __future__ import annotations

import json

import pytest

from tests.unit.site_ai.authoring.visibility.audit_contract import (
    assert_audit_count_conservation,
)

from aichiver.site_ai.authoring.visibility.codex_rollout import (
    audit_codex_jsonl_model_visible_output,
    audit_codex_rollout,
)
from tests.unit.site_ai.authoring.visibility.rollout_support import (
    _write_rollout,
    _write_rollout_events,
)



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


@pytest.mark.parametrize("session_id", (None, "", "not-a-session-uuid"))
def test_rollout_audit_requires_canonical_session_for_completed_model_attempt(
    tmp_path,
    session_id,
) -> None:
    audit = audit_codex_rollout(
        tmp_path / "missing-codex-home",
        session_id,
        required=True,
    )

    assert audit["passed"] is False
    assert audit["category_counts"] == {"scan_unavailable": 1}
    assert audit["checked_sources"] == 0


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


def test_rollout_audit_requires_exactly_one_canonical_rollout(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    _write_rollout(tmp_path, session_id, [{"type": "message", "text": "safe"}])
    second_root = tmp_path / "sessions/2026/07/26"
    second_root.mkdir(parents=True)
    second_rollout = second_root / f"rollout-2026-07-26T13-39-19-{session_id}.jsonl"
    second_rollout.write_text(
        json.dumps(
            {
                "type": "response_item",
                "payload": {"type": "message", "text": "safe"},
            }
        ),
        encoding="utf-8",
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is False
    assert audit["category_counts"] == {"scan_unavailable": 1}
    assert audit["checked_sources"] == 0


def test_rollout_audit_blocks_codex_bootstrap_input_envelope(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    runtime_id = "5cf691c44cc945e684551319dc5c514a"
    runtime_root = f"/root/projects/.aichiver-site-ai-runtime/{runtime_id}"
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
                "content": (f"cwd={current_draft}; temp={codex_home}/tmp/arg0/private"),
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


def test_rollout_allowed_substring_cannot_hide_complete_dsn(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    marker = "postgresql://user:pass@db.example.invalid/site"
    _write_rollout(
        tmp_path,
        session_id,
        [{"type": "message", "role": "assistant", "content": marker}],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        allowed_literals=("postgresql",),
        forbidden_values={"database_or_environment_connection": (marker,)},
        required=True,
    )

    assert audit["passed"] is False
    assert audit["detector_counts"]["exact_forbidden_literal"] >= 1
    assert audit["detector_counts"]["database_dsn"] >= 1
    assert audit["detector_counts"]["url_userinfo"] >= 1
    assert_audit_count_conservation(audit)


def test_codex_jsonl_audit_ignores_cli_owned_file_change_paths() -> None:
    current_draft = "/root/projects/.aichiver-site-ai-runtime/opaque/drafts/new"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "patch-1",
                "type": "file_change",
                "changes": [{"path": f"{current_draft}/plans.py", "kind": "update"}],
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


def test_codex_jsonl_allowed_substring_cannot_hide_authorization() -> None:
    marker = "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": marker},
        }
    )

    audit = audit_codex_jsonl_model_visible_output(
        stdout,
        allowed_literals=("Authorization: Bearer",),
        forbidden_values={"credential_or_connection_string": (marker,)},
    )

    assert audit["passed"] is False
    assert audit["detector_counts"]["exact_forbidden_literal"] >= 1
    assert audit["detector_counts"]["credential_assignment"] >= 1
    assert_audit_count_conservation(audit)


def test_codex_jsonl_audit_checks_malformed_stream_lines() -> None:
    forbidden_path = "/root/projects/aichiver/private"

    audit = audit_codex_jsonl_model_visible_output(
        f"not-json {forbidden_path}",
        forbidden_values={"host_path": (forbidden_path,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["host_path"] >= 1
