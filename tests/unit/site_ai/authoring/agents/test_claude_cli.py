from __future__ import annotations

import json

import pytest

from aichiver.site_ai.authoring.agents.claude import (
    build_claude_argv,
    claude_permission_mode,
    parse_claude_result,
    resolve_claude_binary,
)
from aichiver.site_ai.authoring.process.runtime import CliRuntimeConfigError


def test_claude_permission_mode_maps_sandbox_vocabulary() -> None:
    assert claude_permission_mode("read-only") == "plan"
    with pytest.raises(CliRuntimeConfigError, match="verified OS-level"):
        claude_permission_mode("workspace-write")
    with pytest.raises(CliRuntimeConfigError, match="exactly"):
        claude_permission_mode("danger-full-access")


def test_build_claude_argv_shape() -> None:
    schema = '{"type":"object","properties":{"a":{"type":"string"}},"required":["a"]}'
    argv = build_claude_argv(
        json_schema=schema,
        permission_mode="acceptEdits",
        add_dirs=["/run/input"],
        model="claude-x",
        resume_session="sess-1",
    )
    assert argv[:2] == ["claude", "-p"]
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--json-schema") + 1] == schema
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert argv[argv.index("--add-dir") + 1] == "/run/input"
    assert argv[argv.index("--model") + 1] == "claude-x"
    assert argv[argv.index("--resume") + 1] == "sess-1"


def test_build_claude_argv_honors_binary_override(monkeypatch) -> None:
    monkeypatch.delenv("AICHIVER_CLAUDE_BIN", raising=False)
    assert resolve_claude_binary() == "claude"
    monkeypatch.setenv("AICHIVER_CLAUDE_BIN", "claude1")
    assert resolve_claude_binary() == "claude1"
    argv = build_claude_argv(
        json_schema='{"type":"object"}',
        permission_mode="plan",
        binary="claude1",
        effort="xhigh",
    )
    assert argv[:2] == ["claude1", "-p"]
    assert argv[argv.index("--effort") + 1] == "xhigh"


def test_build_claude_argv_rejects_filesystem_path_schema() -> None:
    with pytest.raises(CliRuntimeConfigError, match="inline JSON"):
        build_claude_argv(json_schema="/tmp/s.json", permission_mode="plan")


def test_parse_claude_result_extracts_object_and_session() -> None:
    stdout = json.dumps(
        {"type": "result", "is_error": False, "result": {"a": 1}, "session_id": "s9"}
    )
    payload, session_id = parse_claude_result(stdout)
    assert json.loads(payload) == {"a": 1}
    assert session_id == "s9"


def test_parse_claude_result_handles_string_result() -> None:
    stdout = json.dumps(
        {"type": "result", "is_error": False, "result": '{"b": 2}', "session_id": "s"}
    )
    payload, _ = parse_claude_result(stdout)
    assert json.loads(payload) == {"b": 2}


def test_parse_claude_result_uses_final_result_not_earlier_session_event() -> None:
    stdout = "\n".join(
        (
            json.dumps({"type": "system", "session_id": "early"}),
            json.dumps(
                {
                    "type": "result",
                    "result": {"a": 1},
                    "session_id": "final",
                }
            ),
        )
    )

    payload, session_id = parse_claude_result(stdout)

    assert json.loads(payload) == {"a": 1}
    assert session_id == "final"


def test_parse_claude_result_returns_none_on_error_envelope() -> None:
    stdout = json.dumps(
        {"type": "result", "is_error": True, "result": "boom", "session_id": "s"}
    )
    payload, session_id = parse_claude_result(stdout)
    assert payload is None
    assert session_id == "s"
