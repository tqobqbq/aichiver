from __future__ import annotations

import json

import pytest

from webarchiver.ai.cli_runtime import (
    CliRuntimeConfigError,
    build_claude_argv,
    build_sandbox_provider_status,
    claude_permission_mode,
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
