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


def test_codex_jsonl_completed_mutation_splits_model_authored_source() -> None:
    source = "token = page.get(next_page)"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "server": "aichiver",
                "name": "write_draft_files",
                "arguments": {
                    "files": [{"path": "plans.py", "content": source}],
                },
                "result": {"status": "ok"},
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is True
    assert audit["source_class_counts"] == {
        "model_authored_source": 1,
        "strict": 1,
    }
    assert_audit_count_conservation(audit)


def test_codex_jsonl_mutation_result_remains_strict() -> None:
    source = "token = page.get(next_page)"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "server": "aichiver",
                "name": "write_draft_files",
                "arguments": {
                    "files": [{"path": "plans.py", "content": source}],
                },
                "result": {"status": "ok", "live_echo": source},
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is False
    assert audit["detector_counts"]["credential_assignment"] >= 1
    assert_audit_count_conservation(audit)


def test_codex_jsonl_same_source_text_in_metadata_remains_strict() -> None:
    source = "token = cursor"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "server": "aichiver",
                "name": "write_draft_files",
                "arguments": {
                    "files": [{"path": source, "content": source}],
                },
                "result": {"status": "ok"},
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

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
def test_codex_jsonl_source_value_cannot_hide_strict_metadata(
    category: str,
    marker: str,
    source: str,
    metadata: str,
    hard_detector: str,
) -> None:
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "server": "aichiver",
                "name": "write_draft_files",
                "arguments": {
                    "files": [{"path": metadata, "content": source}],
                },
                "result": {"status": "ok"},
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(
        stdout,
        forbidden_values={category: (marker,)},
    )

    assert audit["passed"] is False
    assert audit["detector_counts"]["exact_forbidden_literal"] >= 1
    assert audit["detector_counts"][hard_detector] >= 1
    assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    ("item", "expected_relaxed"),
    (
        (
            {
                "type": "mcp_tool_call",
                "status": "failed",
                "server": "aichiver",
                "name": "write_draft_files",
                "arguments": {
                    "files": [{"path": "plans.py", "content": "token = cursor"}]
                },
                "result": {"isError": True},
            },
            True,
        ),
        (
            {
                "type": "mcp_tool_call",
                "name": "other__write_draft_files",
                "arguments": {
                    "files": [{"path": "plans.py", "content": "token = cursor"}]
                },
                "result": {"status": "ok"},
            },
            False,
        ),
    ),
)
def test_codex_jsonl_host_proven_failed_mutation_relaxes_only_source(
    item: dict[str, object],
    expected_relaxed: bool,
) -> None:
    stdout = json.dumps({"type": "item.completed", "item": item})

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is expected_relaxed
    if expected_relaxed:
        assert audit["source_class_counts"] == {
            "model_authored_source": 1,
            "strict": 1,
        }
    else:
        assert audit["detector_counts"]["credential_assignment"] >= 1
        assert audit["source_class_counts"] == {"strict": 1}
    assert_audit_count_conservation(audit)


def test_codex_jsonl_failed_mutation_result_and_extra_metadata_remain_strict() -> None:
    source = "token = cursor"
    strict_marker = "password=unredacted-result-value"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "status": "failed",
                "server": "aichiver",
                "name": "write_draft_files",
                "arguments": {
                    "files": [{"path": "plans.py", "content": source}],
                    "metadata": strict_marker,
                },
                "result": {"isError": True, "message": strict_marker},
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is False
    assert audit["source_class_counts"]["model_authored_source"] == 1
    assert audit["detector_counts"]["credential_assignment"] >= 2
    assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    "item",
    (
        {
            "type": "mcp_tool_call",
            "server": "other",
            "name": "write_draft_files",
            "arguments": {"files": [{"path": "plans.py", "content": "token = cursor"}]},
            "result": {"status": "ok"},
        },
        {
            "type": "mcp_tool_call",
            "server": "aichiver",
            "name": "write_draft_files",
            "tool": "fetch_live_url",
            "arguments": {"files": [{"path": "plans.py", "content": "token = cursor"}]},
            "result": {"status": "ok"},
        },
    ),
)
def test_codex_jsonl_forged_or_conflicting_mutation_identity_remains_strict(
    item: dict[str, object],
) -> None:
    audit = audit_codex_jsonl_model_visible_output(
        json.dumps({"type": "item.completed", "item": item})
    )

    assert audit["passed"] is False
    assert audit["source_class_counts"] == {"strict": 1}
    assert audit["detector_counts"]["credential_assignment"] >= 1
    assert_audit_count_conservation(audit)


def test_codex_jsonl_reference_arguments_remain_strict() -> None:
    marker = "postgresql://user:pass@db.example.invalid/site"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "name": "read_reference_file",
                "arguments": {"path": marker},
                "result": "token: str; authorization=authorization",
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is False
    assert audit["detector_counts"]["database_dsn"] >= 1
    assert audit["detector_counts"]["url_userinfo"] >= 1
    assert audit["source_class_counts"] == {
        "strict": 1,
        "trusted_source": 1,
    }
    assert_audit_count_conservation(audit)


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
