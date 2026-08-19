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



def test_rollout_audit_splits_host_proven_model_authored_source(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = (
        "# topic: マリア様がみてる\n"
        "token = page.get(next_page)\n"
        "token = cursor\n"
        "self.token = resolve_cursor()\n"
        "token = state.next_token\n"
    )
    arguments = {
        "files": [
            {
                "path": "plans.py",
                "content": source,
                "expected_sha256": "absent",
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
                    "call_id": "mutation-call",
                    "input": (
                        "await tools.mcp__aichiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "aichiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Ok": {"status": "ok"}},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "mutation-call",
                    "output": "mutation accepted",
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is True
    assert audit["category_counts"] == {}
    assert audit["source_class_counts"] == {
        "model_authored_source": 1,
        "strict": 2,
    }
    assert_audit_count_conservation(audit)


def test_rollout_audit_splits_host_proven_patch_fragments(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    arguments = {
        "files": [
            {
                "path": "plans.py",
                "expected_sha256": "a" * 64,
                "replacements": [
                    {
                        "old": "token = cursor",
                        "new": "token = page.get(next_page)",
                    }
                ],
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
                    "call_id": "patch-call",
                    "input": (
                        "await tools.mcp__aichiver__patch_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "aichiver",
                        "tool": "patch_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Ok": {"status": "ok"}},
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is True
    assert audit["source_class_counts"] == {
        "model_authored_source": 1,
        "strict": 2,
    }
    assert_audit_count_conservation(audit)


def test_rollout_model_source_split_does_not_mask_concrete_connection(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = "DATABASE_URL=postgresql://reader:private@db.example.test/site"
    arguments = {"files": [{"path": "plans.py", "content": source}]}
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "mutation-call",
                    "input": (
                        "await tools.mcp__aichiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "aichiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Ok": {"status": "ok"}},
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is False
    assert audit["detector_counts"]["database_dsn"] >= 1
    assert audit["detector_counts"]["url_userinfo"] >= 1
    assert source not in repr(audit)
    assert_audit_count_conservation(audit)


def test_rollout_model_source_keeps_same_assistant_and_live_output_strict(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = "token = page.get(next_page)"
    arguments = {
        "files": [{"path": "plans.py", "content": source}],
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
                    "call_id": "mutation-call",
                    "input": (
                        "await tools.mcp__aichiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "aichiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Ok": {"status": "ok"}},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": source,
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "live-fetch-call",
                    "output": source,
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is False
    assert audit["detector_counts"]["credential_assignment"] >= 2
    assert_audit_count_conservation(audit)


def test_rollout_model_source_keeps_mutation_metadata_strict(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    forbidden_path = "/root/.codex/private/plans.py"
    arguments = {
        "files": [
            {
                "path": forbidden_path,
                "content": "token = page.get(next_page)",
            }
        ],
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
                    "call_id": "mutation-call",
                    "input": (
                        "await tools.mcp__aichiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "aichiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Err": {"status": "error"}},
                },
            },
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"host_path": (forbidden_path,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["host_path"] >= 1
    assert forbidden_path not in repr(audit)
    assert_audit_count_conservation(audit)


def test_rollout_same_source_text_in_metadata_remains_strict(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = "token = cursor"
    arguments = {"files": [{"path": source, "content": source}]}
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "same-text-call",
                    "input": (
                        "await tools.mcp__aichiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "aichiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Ok": {"status": "ok"}},
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is False
    assert audit["detector_counts"]["credential_assignment"] >= 1
    assert audit["source_class_counts"]["model_authored_source"] == 1
    assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    ("category", "marker", "source", "metadata", "hard_detector"),
    (
        (
            "credential_or_connection_string",
            "opaque-host-only-marker-7d92a5",
            "opaque-host-only-marker-7d92a5",
            "opaque-host-only-marker-7d92a5",
            "exact_forbidden_literal",
        ),
        (
            "proxy_endpoint",
            "http://198.51.100.7:54321",
            "http://198.51.100.7:54321",
            "http://198.51.100.7:54321",
            "exact_forbidden_literal",
        ),
        (
            "proxy_endpoint",
            "http://198.51.100.7:54321",
            "proxy=http",
            "proxy=http://198.51.100.7:54321",
            "proxy_endpoint",
        ),
        (
            "database_or_environment_connection",
            "postgresql://user:pass@db.example.invalid/site",
            "postgresql",
            "postgresql://user:pass@db.example.invalid/site",
            "database_dsn",
        ),
        (
            "database_or_environment_connection",
            "postgresql://same:same@db.example.invalid/site",
            "postgresql://same:same@db.example.invalid/site",
            "postgresql://same:same@db.example.invalid/site",
            "database_dsn",
        ),
        (
            "host_path",
            "/root/.codex/private/session.jsonl",
            "/root/.codex/private/session.jsonl",
            "/root/.codex/private/session.jsonl",
            "host_path",
        ),
    ),
)
def test_rollout_source_value_cannot_hide_strict_metadata(
    tmp_path,
    category: str,
    marker: str,
    source: str,
    metadata: str,
    hard_detector: str,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    arguments = {"files": [{"path": metadata, "content": source}]}
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "overlap-call",
                    "input": (
                        "await tools.mcp__aichiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "aichiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Ok": {"status": "ok"}},
                },
            },
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={category: (marker,)},
        required=True,
    )

    assert audit["passed"] is False
    assert audit["detector_counts"]["exact_forbidden_literal"] >= 1
    assert audit["detector_counts"][hard_detector] >= 1
    assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    ("invocation", "result", "expected_relaxed"),
    (
        (
            {
                "server": "aichiver",
                "tool": "write_draft_files",
            },
            {"Err": {"status": "error"}},
            True,
        ),
        (
            {"tool": "other__write_draft_files"},
            {"Ok": {"status": "ok"}},
            False,
        ),
    ),
)
def test_rollout_host_proven_failed_mutation_relaxes_only_source(
    tmp_path,
    invocation: dict[str, object],
    result: dict[str, object],
    expected_relaxed: bool,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = "token = cursor"
    arguments = {"files": [{"path": "plans.py", "content": source}]}
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "failed-call",
                    "input": (
                        "await tools.mcp__aichiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {**invocation, "arguments": arguments},
                    "result": result,
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is expected_relaxed
    if expected_relaxed:
        assert audit["source_class_counts"] == {
            "model_authored_source": 1,
            # One strict scan covers the custom-call envelope/metadata and a
            # second covers the projected arguments after the source leaf is
            # removed.  The rejected result is never granted source status.
            "strict": 2,
        }
    else:
        assert audit["detector_counts"]["credential_assignment"] >= 1
        assert audit["source_class_counts"] == {"strict": 1}
    assert_audit_count_conservation(audit)


def test_rollout_failed_mutation_result_and_extra_metadata_remain_strict(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = "token = cursor"
    strict_marker = "password=unredacted-result-value"
    arguments = {
        "files": [{"path": "plans.py", "content": source}],
        "metadata": strict_marker,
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
                    "call_id": "failed-call",
                    "input": (
                        "await tools.mcp__aichiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "aichiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Err": {"message": strict_marker}},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "failed-call",
                    "output": strict_marker,
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is False
    assert audit["source_class_counts"]["model_authored_source"] == 1
    assert audit["detector_counts"]["credential_assignment"] >= 2
    assert_audit_count_conservation(audit)


def test_rollout_unproven_mutation_input_remains_strict(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = "token = page.get(next_page)"
    arguments = {"files": [{"path": "plans.py", "content": source}]}
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "unproven-call",
                "input": (
                    "await tools.mcp__aichiver__write_draft_files("
                    f"{json.dumps(arguments)});"
                ),
            }
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is False
    assert audit["source_class_counts"] == {"strict": 1}
    assert audit["detector_counts"]["credential_assignment"] >= 1
    assert_audit_count_conservation(audit)
