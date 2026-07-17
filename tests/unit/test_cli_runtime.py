from __future__ import annotations

import json

import pytest

from webarchiver.ai.cli_runtime import (
    CliRuntimeConfigError,
    build_claude_argv,
    build_sandbox_provider_status,
    claude_permission_mode,
    parse_codex_jsonl_telemetry,
    parse_claude_result,
    resolve_sandbox_provider,
    wrap_with_sandbox,
)


# -- WS10: outer-sandbox config is honored + fail-closed validated -----------------
def test_resolve_sandbox_provider_defaults_to_none(monkeypatch) -> None:
    monkeypatch.delenv("WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER", raising=False)
    assert resolve_sandbox_provider() == "none"
    assert resolve_sandbox_provider("none") == "none"


def test_resolve_sandbox_provider_rejects_known_but_unimplemented() -> None:
    with pytest.raises(CliRuntimeConfigError, match="not enabled in v1"):
        resolve_sandbox_provider("bubblewrap")
    with pytest.raises(CliRuntimeConfigError, match="not enabled in v1"):
        resolve_sandbox_provider("container")


def test_resolve_sandbox_provider_rejects_unknown() -> None:
    with pytest.raises(CliRuntimeConfigError, match="unknown"):
        resolve_sandbox_provider("firejail")


def test_wrap_with_sandbox_is_identity_for_none() -> None:
    argv = ["codex", "exec", "-"]
    assert wrap_with_sandbox(argv, provider="none") == argv


def test_build_sandbox_provider_status_reports_supported_none() -> None:
    assert build_sandbox_provider_status("none") == {
        "profile": "webarchiver-outer-sandbox-provider-v1",
        "status": "configured",
        "provider": "none",
        "outer_sandbox_enabled": False,
        "fail_closed": True,
        "runtime_boundary": "local_process_cli",
        "supported_providers": ["none"],
        "known_providers": ["bubblewrap", "container", "none"],
        "limitations": [
            "outer_sandbox_provider_none_only",
            "no_os_container_sandbox",
            "no_global_network_egress_policy",
        ],
    }


def test_build_sandbox_provider_status_reports_known_unsupported_provider() -> None:
    status = build_sandbox_provider_status("container")

    assert status["status"] == "unsupported"
    assert status["provider"] == "container"
    assert status["outer_sandbox_enabled"] is False
    assert status["fail_closed"] is True
    assert "unsupported_outer_sandbox_provider_fail_closed" in status["limitations"]
    assert status["error_kind"] == "CliRuntimeConfigError"


# -- Claude CLI argv + result parsing ----------------------------------------------
def test_claude_permission_mode_maps_sandbox_vocabulary() -> None:
    assert claude_permission_mode("read-only") == "plan"
    assert claude_permission_mode("workspace-write") == "acceptEdits"


def test_build_claude_argv_shape() -> None:
    argv = build_claude_argv(
        schema_path="/tmp/s.json",
        permission_mode="acceptEdits",
        add_dirs=["/run/input"],
        model="claude-x",
        resume_session="sess-1",
    )
    assert argv[:2] == ["claude", "-p"]
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--json-schema") + 1] == "/tmp/s.json"
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert argv[argv.index("--add-dir") + 1] == "/run/input"
    assert argv[argv.index("--model") + 1] == "claude-x"
    assert argv[argv.index("--resume") + 1] == "sess-1"


def test_parse_claude_result_extracts_object_and_session() -> None:
    stdout = json.dumps({"type": "result", "is_error": False, "result": {"a": 1}, "session_id": "s9"})
    payload, session_id = parse_claude_result(stdout)
    assert json.loads(payload) == {"a": 1}
    assert session_id == "s9"


def test_parse_claude_result_handles_string_result() -> None:
    stdout = json.dumps({"type": "result", "is_error": False, "result": "{\"b\": 2}", "session_id": "s"})
    payload, _ = parse_claude_result(stdout)
    assert json.loads(payload) == {"b": 2}


def test_parse_claude_result_returns_none_on_error_envelope() -> None:
    stdout = json.dumps({"type": "result", "is_error": True, "result": "boom", "session_id": "s"})
    payload, session_id = parse_claude_result(stdout)
    assert payload is None
    assert session_id == "s"


def test_parse_codex_jsonl_telemetry_counts_completed_items_without_payloads() -> None:
    stdout = "\n".join(
        [
            "not-json",
            '{"type":"thread.started","thread_id":"session-secret"}',
            '{"type":"item.completed","item":{"id":"message-1","type":"agent_message",'
            '"text":"payload-secret"}}',
            '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call",'
            '"tool":"call_tool","arguments":{"name":"validate_codec",'
            '"arguments":{"codec_html":"payload-secret"}}}}',
            # Repeated completion events for one item are counted once as an item,
            # while the raw event count remains exact.
            '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call",'
            '"tool":"call_tool","arguments":{"name":"validate_codec"}}}',
            '{"type":"item.completed","item":{"type":"file_change",'
            '"name":"file_change","result":{"output":"payload-secret"}}}',
            '{"type":"turn.completed","usage":{"input_tokens":100,'
            '"cached_input_tokens":40,"output_tokens":20,'
            '"reasoning_output_tokens":5}}',
        ]
    )

    telemetry = parse_codex_jsonl_telemetry(stdout)

    assert telemetry["event_count"] == 6
    assert telemetry["event_type_counts"] == {
        "item.completed": 4,
        "thread.started": 1,
        "turn.completed": 1,
    }
    assert telemetry["completed_item_count"] == 3
    assert telemetry["completed_item_type_counts"] == {
        "agent_message": 1,
        "file_change": 1,
        "mcp_tool_call": 1,
    }
    assert telemetry["completed_agent_message_item_count"] == 1
    assert telemetry["tool_name_counts"] == {
        "file_change": 1,
        "validate_codec": 1,
    }
    assert telemetry["usage"]["total_tokens"] == 120
    assert "payload-secret" not in json.dumps(telemetry)
