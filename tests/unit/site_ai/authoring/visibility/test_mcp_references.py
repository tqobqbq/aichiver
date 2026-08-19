from __future__ import annotations

import json

import pytest

from aichiver.site_ai.authoring.visibility.codex_rollout import (
    audit_codex_jsonl_model_visible_output,
    audit_codex_rollout,
)
from tests.unit.site_ai.authoring.visibility.rollout_support import (
    _write_rollout,
    _write_rollout_events,
)



def test_rollout_audit_treats_only_host_proven_reference_results_as_source(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    reference_result = {
        "content": [
            {
                "type": "text",
                "text": "token: str; authorization=authorization",
            }
        ]
    }
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "reference-call",
                    "input": (
                        "const value = await "
                        "tools.mcp__aichiver__read_reference_file({});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "aichiver",
                        "tool": "read_reference_file",
                    },
                    "result": {"Ok": reference_result},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "reference-call",
                    "output": [
                        {"type": "input_text", "text": "Script completed\n"},
                        {
                            "type": "input_text",
                            "text": json.dumps([reference_result]),
                        },
                    ],
                },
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
                    "tools.mcp__aichiver__read_draft_files({});"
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
                    "tools.mcp__aichiver__read_reference_file({});"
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
                "input": "await tools.mcp__aichiver__fetch_live_url({});",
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
