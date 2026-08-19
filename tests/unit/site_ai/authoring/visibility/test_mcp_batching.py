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



def test_rollout_audit_treats_batched_per_call_dict_results_as_source(
    tmp_path,
) -> None:
    # The unified exec wire returns one JSON block per batched MCP call, each a
    # single result object (not one block wrapping a list). Host-proven
    # reference reads must keep their trusted-source exemption in that shape, so
    # ordinary identifiers such as ``authorization`` are not misread as secrets.
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    first_result = {
        "content": [
            {"type": "text", "text": "authorization: ExecutionFence"}
        ]
    }
    second_result = {
        "content": [
            {"type": "text", "text": "self.authorization = authorization"}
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
                    "call_id": "batch-call",
                    "input": (
                        "await tools.mcp__aichiver__read_reference_file({});"
                        "await tools.mcp__aichiver__read_reference_file({});"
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
                    "result": {"Ok": first_result},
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
                    "result": {"Ok": second_result},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "batch-call",
                    "output": [
                        {"type": "input_text", "text": "Script completed\n"},
                        {"type": "input_text", "text": json.dumps(first_result)},
                        {"type": "input_text", "text": json.dumps(second_result)},
                    ],
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is True
    assert audit["detector_counts"].get("credential_assignment", 0) == 0
    assert audit["source_class_counts"].get("trusted_source", 0) >= 1
    assert_audit_count_conservation(audit)


def test_rollout_batched_dict_result_without_host_proof_remains_strict(
    tmp_path,
) -> None:
    # A per-call dict block that no successful source ``mcp_tool_call_end`` proves
    # must fail closed to the strict credential scan, exactly like the list shape.
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    unproven_result = {
        "content": [{"type": "text", "text": "token=unredacted-value"}]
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
                    "call_id": "batch-call",
                    "input": "if (false) { read_reference_file({}); }",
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
                            "text": json.dumps(unproven_result),
                        },
                    ],
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is False
    assert audit["detector_counts"]["credential_assignment"] >= 1
    assert audit["source_class_counts"].get("trusted_source", 0) == 0
    assert_audit_count_conservation(audit)


def test_rollout_scalar_reference_output_without_host_result_remains_strict(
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
                "call_id": "unproven-reference-call",
                "input": (
                    "if (false) { " "tools.mcp__aichiver__read_reference_file({}); }"
                ),
            },
            {
                "type": "custom_tool_call_output",
                "call_id": "unproven-reference-call",
                "output": "token=unredacted-value",
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is False
    assert audit["detector_counts"]["credential_assignment"] >= 1
    assert audit["source_class_counts"] == {"strict": 1}
    assert_audit_count_conservation(audit)


def test_rollout_splits_mixed_exec_results_using_host_mcp_provenance(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    reference_result = {
        "content": [{"type": "text", "text": "token: str; authorization=authorization"}]
    }
    live_result = {"content": [{"type": "text", "text": "token=unredacted-value"}]}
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
                        "tools.mcp__aichiver__read_reference_file({}),"
                        "tools.mcp__aichiver__fetch_live_url({})]);"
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
                        "tools.mcp__aichiver__read_reference_file({}),"
                        "tools.mcp__aichiver__fetch_live_url({})]);"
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
