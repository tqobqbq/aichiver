from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.runtime_safety import (
    SQLALCHEMY_CEXT_RUNTIME_DISABLED,
    SQLALCHEMY_CEXT_RUNTIME_ENV,
)
from webarchiver.site_ai import agent_codex
from webarchiver.site_ai.agent_codex import (
    SITE_AI_CODEX_ALLOWED_MODELS,
    SITE_AI_CODEX_DEFAULT_MODEL,
    SITE_AI_CODEX_MODEL,
    SITE_AI_CODEX_MODEL_ENV,
    SITE_AI_CODEX_REASONING_EFFORT,
    SITE_AI_CODEX_UNIFIED_EXEC,
    CodexAgentTurnError,
    codex_agent_turn,
    site_ai_codex_model_policy,
)
from webarchiver.site_ai.agent_lease import control_envelope_schema
from webarchiver.site_ai.tool_catalog import SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME


def _fake_run_factory(captured: dict, envelope: dict, session_event: str = '{"session_id": "sess-7"}\n'):
    def fake_run(argv, *, input, timeout, env):
        captured.setdefault("argvs", []).append(argv)
        captured.setdefault("envs", []).append(env)
        schema = Path(argv[argv.index("--output-schema") + 1])
        captured.setdefault("schemas", []).append(
            json.loads(schema.read_text(encoding="utf-8"))
        )
        out = Path(argv[argv.index("--output-last-message") + 1])
        out.write_text(json.dumps(envelope), encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout=session_event, stderr="")

    return fake_run


def test_codex_agent_turn_select_phase_is_fresh_read_only(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    output_schema = control_envelope_schema(
        phase="select",
        actions=("request_folder", "no_write"),
    )
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(captured, {"phase": "select", "action": "no_write", "reason": "site needs no crawler"}),
    )

    result = codex_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=output_schema,
    )

    assert result.envelope.action == "no_write"
    assert result.session_id == "sess-7"
    argv = captured["argvs"][0]
    assert argv[:2] == ["codex", "exec"]
    assert "--strict-config" in argv
    assert "resume" not in argv
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert 'approval_policy="never"' in argv
    assert argv[argv.index("--cd") + 1] == str(tmp_path)
    assert argv[argv.index("-m") + 1] == SITE_AI_CODEX_MODEL
    assert f'model_reasoning_effort="{SITE_AI_CODEX_REASONING_EFFORT}"' in argv
    assert argv[argv.index("--enable") + 1] == "unified_exec"
    assert argv[-1] == "-"
    assert result.metrics["model"] == SITE_AI_CODEX_DEFAULT_MODEL
    assert result.metrics["model_selection_source"] == "default"
    assert result.metrics["model_policy"]["fallback_policy"]["automatic_retry"] is False
    assert result.metrics["unified_exec_enabled"] is SITE_AI_CODEX_UNIFIED_EXEC is True
    assert result.metrics["mcp_tool_transport"] == "unified_exec"
    assert result.metrics["model_invoked"] is True
    assert result.metrics["output_schema_bytes"] > 0
    assert len(result.metrics["output_schema_sha256"]) == 64
    assert result.metrics["final_message_bytes"] > 0
    assert len(result.metrics["final_message_sha256"]) == 64
    assert captured["schemas"] == [output_schema]
    assert set(captured["schemas"][0]["properties"]) == {
        "phase",
        "action",
        "reason",
        "payload_json",
    }


def test_codex_agent_turn_keeps_prompt_and_schema_metrics_on_invalid_envelope(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(
            captured,
            {
                "phase": "write",
                "action": "finish",
                "reason": "done",
                "payload_json": json.dumps(
                    {
                        "scripts": ["0.py"],
                        "codecs": ["0.codec.html"],
                        "router": "router.py",
                        "summary": "wrongly nested",
                    }
                ),
            },
        ),
    )

    with pytest.raises(CodexAgentTurnError, match="invalid control envelope") as raised:
        codex_agent_turn(
            phase="write",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="author exactly",
            output_schema=control_envelope_schema(phase="write", actions=("finish",)),
        )

    metrics = raised.value.metrics
    assert metrics["prompt_chars"] == len("author exactly")
    assert len(metrics["prompt_sha256"]) == 64
    assert metrics["output_schema_bytes"] > 0
    assert len(metrics["output_schema_sha256"]) == 64
    assert metrics["final_message_bytes"] > 0
    assert len(metrics["final_message_sha256"]) == 64


def test_codex_agent_turn_write_phase_resumes_session(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(captured, {"phase": "write", "action": "finish", "reason": "done", "artifacts": {"scripts": ["0.py"], "codecs": ["0.codec.html"], "router": "router.py"}}, session_event=""),
    )

    result = codex_agent_turn(
        phase="write",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session="sess-7",
        prompt="edit",
        output_schema=control_envelope_schema(),
    )

    assert result.envelope.action == "finish"
    # No session event emitted -> fall back to the resumed id.
    assert result.session_id == "sess-7"
    argv = captured["argvs"][0]
    resume_index = argv.index("resume")
    assert argv[:2] == ["codex", "exec"]
    assert argv[resume_index + 1] == "sess-7"
    assert argv[resume_index + 2] == "-"
    assert argv[argv.index("--sandbox") + 1] == "workspace-write"
    assert argv.index("--sandbox") < resume_index
    assert argv.index("--cd") < resume_index


def test_codex_agent_turn_falls_back_to_fresh_when_resume_produces_no_envelope(monkeypatch, tmp_path) -> None:
    captured: dict[str, list[list[str]]] = {"argvs": []}

    def fake_run(argv, *, input, timeout, env):
        captured["argvs"].append(argv)
        if "resume" not in argv:
            out = Path(argv[argv.index("--output-last-message") + 1])
            out.write_text(json.dumps({"phase": "write", "action": "finish", "reason": "fresh", "artifacts": {"scripts": ["0.py"], "codecs": ["0.codec.html"], "router": "router.py"}}), encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="resume unsupported")

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="write",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session="sess-7",
        prompt="edit",
        output_schema=control_envelope_schema(),
        model="gpt-5.6-terra",
    )

    first, second = captured["argvs"]
    assert result.envelope.reason == "fresh"
    assert "resume" in first
    assert "resume" not in second
    assert second[second.index("--sandbox") + 1] == "workspace-write"
    assert second[second.index("--cd") + 1] == str(tmp_path)
    assert [argv[argv.index("-m") + 1] for argv in (first, second)] == [
        "gpt-5.6-terra",
        "gpt-5.6-terra",
    ]


@pytest.mark.parametrize(
    ("model", "allowed_fallbacks"),
    [
        ("gpt-5.6-luna", ["gpt-5.6-terra", "gpt-5.6-sol"]),
        ("gpt-5.6-terra", ["gpt-5.6-sol"]),
        ("gpt-5.6-sol", []),
    ],
)
def test_site_ai_codex_model_policy_reports_only_ordered_fresh_run_successors(
    model: str,
    allowed_fallbacks: list[str],
) -> None:
    assert site_ai_codex_model_policy(model)["fallback_policy"] == {
        "mode": "explicit_new_run_only",
        "automatic_retry": False,
        "allowed_alternatives": allowed_fallbacks,
    }


def test_codex_agent_turn_uses_native_compat_for_unknown_local_config_only(monkeypatch, tmp_path) -> None:
    captured: dict[str, list[list[str]]] = {"argvs": []}

    def fake_run(argv, *, input, timeout, env):
        captured["argvs"].append(argv)
        if "--strict-config" in argv:
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr="Error loading config.toml: unknown configuration field `old_option`",
            )
        out = Path(argv[argv.index("--output-last-message") + 1])
        out.write_text(
            json.dumps({"phase": "select", "action": "no_write", "reason": "x"}),
            encoding="utf-8",
        )
        return SimpleNamespace(
            returncode=0,
            stdout='{"type":"turn.completed","usage":{"input_tokens":2,"output_tokens":1}}',
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert len(captured["argvs"]) == 2
    assert "--strict-config" in captured["argvs"][0]
    assert "--strict-config" not in captured["argvs"][1]
    assert result.metrics["strict_config_requested"] is True
    assert result.metrics["strict_config_effective"] is False
    assert result.metrics["strict_config_compatibility_reason"] == "unknown_local_config_field"
    assert result.metrics["ignored_local_config_field_count"] == 1
    assert "ignored_local_config_fields" not in result.metrics
    assert result.metrics["attempts"][0]["event_count"] == 0


def test_codex_agent_turn_uses_agent_database_env(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", "postgresql://owner:secret@db/webarchiver")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL", "postgresql://site_ai_agent:pw@db/webarchiver")
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(captured, {"phase": "select", "action": "no_write", "reason": "site needs no crawler"}),
    )

    codex_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
        config_overrides=['service_tier="fast"'],
        mcp_env={"WEBARCHIVER_SITE_AI_MCP_APEX_ID": "7"},
    )

    argv = captured["argvs"][0]
    assert 'service_tier="fast"' in argv
    assert "mcp_servers.webarchiver.env_vars" in " ".join(argv)
    assert SQLALCHEMY_CEXT_RUNTIME_ENV in " ".join(argv)
    assert "mcp_servers.webarchiver.default_tools_approval_mode=approve" in argv
    assert "mcp_servers.webarchiver.required=true" in argv
    assert "WEBARCHIVER_SITE_AI_MCP_APEX_ID" in captured["envs"][0]
    assert (
        captured["envs"][0][SQLALCHEMY_CEXT_RUNTIME_ENV]
        == SQLALCHEMY_CEXT_RUNTIME_DISABLED
    )
    assert "postgresql://site_ai_agent:pw@db/webarchiver" not in " ".join(argv)
    assert captured["envs"][0]["WEBARCHIVER_DATABASE_URL"] == "postgresql://site_ai_agent:pw@db/webarchiver"


def test_codex_agent_turn_passes_add_dirs(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(captured, {"phase": "select", "action": "no_write", "reason": "x"}),
    )

    codex_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
        add_dirs=["/run/input"],
    )

    argv = captured["argvs"][0]
    assert argv[argv.index("--add-dir") + 1] == "/run/input"


@pytest.mark.parametrize("model", ["gpt-5.6-terra", "gpt-5.6-sol"])
def test_codex_agent_turn_accepts_explicit_allowlisted_models(monkeypatch, tmp_path, model) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(captured, {"phase": "select", "action": "no_write", "reason": "x"}),
    )

    result = codex_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
        model=model,
    )

    assert captured["argvs"][0][captured["argvs"][0].index("-m") + 1] == model
    assert result.metrics["model"] == model
    assert result.metrics["model_selection_source"] == "argument"
    assert result.metrics["model_policy"]["allowed_models"] == list(SITE_AI_CODEX_ALLOWED_MODELS)


def test_codex_agent_turn_uses_only_the_dedicated_model_environment(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setenv("WEBARCHIVER_CODEX_MODEL", "untrusted-legacy-model")
    monkeypatch.setenv(SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-terra")
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(captured, {"phase": "select", "action": "no_write", "reason": "x"}),
    )

    result = codex_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    argv = captured["argvs"][0]
    assert argv[argv.index("-m") + 1] == "gpt-5.6-terra"
    assert result.metrics["model_selection_source"] == "environment"


def test_codex_agent_turn_rejects_arbitrary_model_and_reasoning_overrides(monkeypatch, tmp_path) -> None:
    with pytest.raises(CodexAgentTurnError, match="unsupported site-ai Codex model"):
        codex_agent_turn(
            phase="select",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
            model="gpt-5.6-unknown",
        )
    for override in ('model="gpt-5.6-terra"', "model_reasoning_effort=low"):
        with pytest.raises(CodexAgentTurnError, match="model settings are fixed"):
            codex_agent_turn(
                phase="select",
                sandbox="read-only",
                cwd=tmp_path,
                resume_session=None,
                prompt="explore",
                output_schema=control_envelope_schema(),
                config_overrides=[override],
            )

    monkeypatch.setenv(SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-unknown")
    with pytest.raises(CodexAgentTurnError, match="unsupported site-ai Codex model"):
        codex_agent_turn(
            phase="select",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )


def test_codex_agent_turn_never_retries_with_another_model(monkeypatch, tmp_path) -> None:
    captured: list[list[str]] = []

    def unavailable(argv, *, input, timeout, env):
        captured.append(argv)
        return SimpleNamespace(returncode=1, stdout="", stderr="selected model unavailable")

    monkeypatch.setattr(agent_codex, "run_process_tree", unavailable)

    with pytest.raises(CodexAgentTurnError) as raised:
        codex_agent_turn(
            phase="select",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
            model="gpt-5.6-terra",
        )

    assert len(captured) == 1
    assert [argv[argv.index("-m") + 1] for argv in captured] == ["gpt-5.6-terra"]
    assert raised.value.metrics["model"] == "gpt-5.6-terra"
    assert raised.value.metrics["model_invoked"] is False
    assert raised.value.metrics["unified_exec_enabled"] is True
    assert raised.value.metrics["mcp_tool_transport"] == "unified_exec"
    assert len(raised.value.metrics["prompt_sha256"]) == 64
    assert raised.value.metrics["model_policy"]["fallback_policy"] == {
        "mode": "explicit_new_run_only",
        "automatic_retry": False,
        "allowed_alternatives": ["gpt-5.6-sol"],
    }


def test_codex_agent_turn_wraps_timeout_with_partial_telemetry(monkeypatch, tmp_path) -> None:
    output = (
        '{"type":"turn.started"}\n'
        '{"type":"turn.completed","usage":{"input_tokens":7,"output_tokens":2}}\n'
    )

    def timeout_run(argv, *, input, timeout, env):
        raise subprocess.TimeoutExpired(argv, timeout, output=output)

    monkeypatch.setattr(agent_codex, "run_process_tree", timeout_run)

    with pytest.raises(CodexAgentTurnError, match="timed out") as raised:
        codex_agent_turn(
            phase="write",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="author",
            output_schema=control_envelope_schema(phase="write", actions=("finish",)),
            timeout=0.01,
        )

    metrics = raised.value.metrics
    assert metrics["model_invoked"] is True
    assert metrics["usage"]["total_tokens"] == 9
    assert metrics["attempts"][0]["timed_out"] is True
    assert metrics["timed_out"] is True
    assert raised.value.timed_out is True
    assert metrics["unified_exec_enabled"] is True
    assert len(metrics["output_schema_sha256"]) == 64


def test_codex_agent_turn_records_usage_without_tool_payloads(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    stdout = "\n".join([
        '{"type":"thread.started","thread_id":"sess-8"}',
        '{"type":"item.started","item":{"id":"x","type":"mcp_tool_call","tool":"call_tool"}}',
        '{"type":"item.completed","item":{"id":"x","type":"mcp_tool_call","tool":"call_tool","arguments":{"name":"induce_page_codec","arguments":{"codec_html":"secret"}}}}',
        '{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":40,"output_tokens":20,"reasoning_output_tokens":5}}',
    ])
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(
            captured,
            {"phase": "select", "action": "no_write", "reason": "x"},
            session_event=stdout,
        ),
    )

    result = codex_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert result.metrics["usage"] == {
        "cached_input_tokens": 40,
        "input_tokens": 100,
        "output_tokens": 20,
        "reasoning_output_tokens": 5,
        "uncached_input_tokens": 60,
        "total_tokens": 120,
    }
    assert result.metrics["completed_item_count"] == 1
    assert result.metrics["completed_item_type_counts"] == {"mcp_tool_call": 1}
    assert result.metrics["completed_agent_message_item_count"] == 0
    assert result.metrics["tool_call_count"] == 1
    assert result.metrics["tool_name_counts"] == {"induce_page_codec": 1}
    assert len(result.metrics["prompt_sha256"]) == 64
    assert len(result.metrics["launch_config_fingerprint_sha256"]) == 64
    assert "model_response_count" not in result.metrics
    assert "secret" not in json.dumps(result.metrics)


def test_codex_agent_turn_parses_stringified_meta_tool_arguments(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    stdout = "\n".join([
        '{"type":"thread.started","thread_id":"sess-9"}',
        '{"type":"item.completed","item":{"id":"x","type":"mcp_tool_call","tool":"call_tool",'
        '"arguments":"{\\"name\\":\\"validate_codec\\",\\"arguments\\":{\\"codec_path\\":\\"0.codec.html\\"}}"}}',
        '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}',
    ])
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(
            captured,
            {"phase": "select", "action": "no_write", "reason": "x"},
            session_event=stdout,
        ),
    )

    result = codex_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert result.metrics["tool_name_counts"] == {"validate_codec": 1}


def test_codex_agent_turn_records_direct_select_evidence_tool(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    stdout = "\n".join([
        '{"type":"thread.started","thread_id":"sess-10"}',
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "id": "x",
                    "type": "mcp_tool_call",
                    "tool": SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
                    "arguments": {},
                    "result": {"isError": False},
                },
            }
        ),
        '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}',
    ])
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(
            captured,
            {"phase": "select", "action": "no_write", "reason": "x"},
            session_event=stdout,
        ),
    )

    result = codex_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert result.metrics["tool_call_count"] == 1
    assert result.metrics["tool_name_counts"] == {
        SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME: 1
    }
    assert result.metrics["tool_error_name_counts"] == {}


def test_codex_agent_turn_marks_protocol_level_tool_errors(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    stdout = "\n".join([
        '{"type":"thread.started","thread_id":"sess-11"}',
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "id": "x",
                    "type": "mcp_tool_call",
                    "tool": SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
                    "arguments": {},
                    "result": {"isError": True},
                },
            }
        ),
        '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}',
    ])
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(
            captured,
            {"phase": "select", "action": "no_write", "reason": "x"},
            session_event=stdout,
        ),
    )

    result = codex_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert result.metrics["tool_name_counts"] == {
        SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME: 1
    }
    assert result.metrics["tool_error_name_counts"] == {
        SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME: 1
    }


def test_codex_attempt_aggregation_preserves_exact_completed_item_counts() -> None:
    attempts = [
        {
            "kind": "resume",
            "elapsed_seconds": 1.5,
            "event_count": 4,
            "event_type_counts": {"item.completed": 2, "turn.completed": 1},
            "completed_item_count": 2,
            "completed_item_type_counts": {
                "agent_message": 1,
                "mcp_tool_call": 1,
            },
            "completed_agent_message_item_count": 1,
            "tool_call_count": 1,
            "tool_name_counts": {"inspect_write_evidence": 1},
            "tool_error_name_counts": {},
            "usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
        },
        {
            "kind": "fresh_fallback",
            "elapsed_seconds": 2.0,
            "event_count": 5,
            "event_type_counts": {"item.completed": 3, "turn.completed": 1},
            "completed_item_count": 3,
            "completed_item_type_counts": {
                "agent_message": 2,
                "file_change": 1,
            },
            "completed_agent_message_item_count": 2,
            "tool_call_count": 1,
            "tool_name_counts": {"file_change": 1},
            "tool_error_name_counts": {},
            "usage": {
                "cached_input_tokens": 4,
                "input_tokens": 20,
                "output_tokens": 3,
                "total_tokens": 23,
            },
        },
    ]

    metrics = agent_codex._aggregate_attempts(attempts)

    assert metrics["event_count"] == 9
    assert metrics["event_type_counts"] == {
        "item.completed": 5,
        "turn.completed": 2,
    }
    assert metrics["completed_item_count"] == 5
    assert metrics["completed_item_type_counts"] == {
        "agent_message": 3,
        "file_change": 1,
        "mcp_tool_call": 1,
    }
    assert metrics["completed_agent_message_item_count"] == 3
    assert metrics["usage"] == {
        "cached_input_tokens": 4,
        "input_tokens": 30,
        "output_tokens": 5,
        "uncached_input_tokens": 26,
        "total_tokens": 35,
    }
