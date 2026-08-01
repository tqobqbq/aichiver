from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import agent_claude
from webarchiver.site_ai.agent_claude import ClaudeAgentTurnError, claude_agent_turn
from webarchiver.site_ai.agent_lease import control_envelope_schema


def _finish_result(reason: str = "done") -> dict[str, object]:
    return {
        "action": "finish",
        "reason": reason,
        "payload_json": json.dumps(
            {
                "scripts": ["0.py"],
                "codecs": ["0.codec.html"],
                "router": "router.py",
                "active_crawl": {
                    "worthwhile": False,
                    "reason": "test fixture has no periodic discovery evidence",
                },
                "live_checks": [
                    {
                        "url": "https://example.test/",
                        "page_type": "page",
                        "page_role": "listing",
                        "crawler": "0.py",
                        "source_capture_ids": [1],
                        "record_types": ["page"],
                        "required_fields": [
                            "source_url",
                            "title",
                            "items",
                            "is_terminal",
                        ],
                        "min_records": 1,
                        "inline_entity_fields": ["items"],
                        "pagination": {"terminal_field": "is_terminal"},
                    }
                ],
                "knowledge": {
                    "no_candidate_reason": (
                        "test fixture produced no reusable cross-site lesson"
                    )
                },
            }
        ),
    }


def _fake_claude_run(
    captured: dict,
    result: object,
    *,
    session_id: str = "sess-9",
    telemetry: dict[str, object] | None = None,
):
    def fake_run(argv, *, input, timeout, env, cwd=None):
        captured.setdefault("argvs", []).append(argv)
        captured.setdefault("envs", []).append(env)
        captured.setdefault("cwds", []).append(cwd)
        stdout = "\n".join(
            (
                json.dumps(
                    {
                        "type": "system",
                        "session_id": "early-session-event",
                        "usage": {"input_tokens": 999999},
                    }
                ),
                json.dumps(
                    {
                        "type": "result",
                        "subtype": "success",
                        "is_error": False,
                        "result": result,
                        "session_id": session_id,
                        **(telemetry or {}),
                    }
                ),
            )
        )
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    return fake_run


def test_claude_agent_turn_workspace_write_fails_closed_before_launch(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_claude,
        "run_process_tree",
        _fake_claude_run(captured, _finish_result()),
    )

    with pytest.raises(ClaudeAgentTurnError, match="no verified OS-level") as raised:
        claude_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build",
            output_schema=control_envelope_schema(),
        )

    assert captured == {}
    assert raised.value.metrics == {
        "provider": "claude",
        "model_invoked": False,
        "profile": "webarchiver-claude-workspace-write-v1",
        "status": "not_ready",
        "workspace_write_enabled": False,
        "os_write_boundary_verified": False,
        "canary_verified": False,
        "fail_closed": True,
        "reason": "verified_os_write_isolation_unavailable",
    }


def test_claude_agent_turn_read_only_returns_sanitized_metrics(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_claude,
        "run_process_tree",
        _fake_claude_run(
            captured,
            _finish_result(),
            telemetry={
                "duration_ms": 1200,
                "duration_api_ms": 900,
                "num_turns": 2,
                "usage": {
                    "input_tokens": 100,
                    "cache_creation_input_tokens": 10,
                    "cache_read_input_tokens": 20,
                    "output_tokens": 30,
                    "service_tier": "private-value",
                },
                "total_cost_usd": 123.45,
                "private_field": "must-not-leak",
            },
        ),
    )

    result = claude_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="inspect",
        output_schema=control_envelope_schema(),
    )

    assert result.envelope.action == "finish"
    assert result.envelope.phase == "build"
    assert result.session_id == "sess-9"
    assert result.metrics["model_invoked"] is True
    assert result.metrics["subtype"] == "success"
    assert result.metrics["is_error"] is False
    assert result.metrics["duration_ms"] == 1200
    assert result.metrics["duration_api_ms"] == 900
    assert result.metrics["num_turns"] == 2
    assert result.metrics["usage"] == {
        "input_tokens": 100,
        "cache_creation_input_tokens": 10,
        "cache_read_input_tokens": 20,
        "output_tokens": 30,
    }
    encoded = json.dumps(result.metrics)
    assert "must-not-leak" not in encoded
    assert "private-value" not in encoded
    assert "total_cost_usd" not in result.metrics
    argv = captured["argvs"][0]
    assert argv[:2] == ["claude", "-p"]
    assert argv[argv.index("--permission-mode") + 1] == "plan"
    assert captured["cwds"][0] == str(tmp_path)


def test_claude_agent_turn_accepts_strict_refusal(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_claude,
        "run_process_tree",
        _fake_claude_run(
            captured,
            {
                "action": "refuse",
                "reason": "no stable deterministic schema",
                "payload_json": "{}",
            },
        ),
    )

    result = claude_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="inspect",
        output_schema=control_envelope_schema(),
    )

    assert result.envelope.action == "refuse"
    assert result.envelope.reason == "no stable deterministic schema"
    assert result.envelope.artifacts is None


def test_claude_agent_turn_build_resumes_session(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_claude,
        "run_process_tree",
        _fake_claude_run(captured, _finish_result(), session_id="sess-9"),
    )

    result = claude_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session="sess-9",
        prompt="continue",
        output_schema=control_envelope_schema(),
    )

    assert result.envelope.action == "finish"
    argv = captured["argvs"][0]
    assert argv[argv.index("--resume") + 1] == "sess-9"


def test_claude_agent_turn_resume_failure_never_opens_fresh_session(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[list[str]] = []

    def fake_run(argv, *, input, timeout, env, cwd=None):
        captured.append(argv)
        return SimpleNamespace(
            returncode=1,
            stdout=json.dumps(
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "num_turns": 1,
                    "usage": {"input_tokens": 7},
                    "result": "resume failed",
                    "session_id": "sess-9",
                }
            ),
            stderr="resume unsupported",
        )

    monkeypatch.setattr(agent_claude, "run_process_tree", fake_run)

    with pytest.raises(ClaudeAgentTurnError, match=r"failed \(rc=1\)") as raised:
        claude_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session="sess-9",
            prompt="continue",
            output_schema=control_envelope_schema(),
        )

    assert len(captured) == 1
    assert captured[0][captured[0].index("--resume") + 1] == "sess-9"
    assert raised.value.metrics["model_invoked"] is True
    assert raised.value.metrics["is_error"] is True


@pytest.mark.parametrize("phase", ["select", "write", "author", "repair", ""])
def test_claude_agent_turn_rejects_every_non_build_phase(phase, tmp_path) -> None:
    with pytest.raises(ClaudeAgentTurnError, match="exactly 'build'"):
        claude_agent_turn(
            phase=phase,
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build",
            output_schema=control_envelope_schema(),
        )


def test_claude_agent_turn_rejects_phase_in_provider_schema(tmp_path) -> None:
    schema = control_envelope_schema()
    schema["properties"]["phase"] = {"type": "string"}

    with pytest.raises(ClaudeAgentTurnError, match="must not expose a phase field"):
        claude_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build",
            output_schema=schema,
        )


def test_claude_agent_turn_uses_agent_database_env(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setenv(
        "WEBARCHIVER_DATABASE_URL",
        "postgresql://owner:secret@db/webarchiver",
    )
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL",
        "postgresql://site_ai_agent:pw@db/webarchiver",
    )
    monkeypatch.setattr(
        agent_claude,
        "run_process_tree",
        _fake_claude_run(captured, _finish_result()),
    )

    claude_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="build",
        output_schema=control_envelope_schema(),
    )

    assert captured["envs"][0]["WEBARCHIVER_DATABASE_URL"] == (
        "postgresql://site_ai_agent:pw@db/webarchiver"
    )


def test_claude_agent_turn_read_only_rejects_mutable_build_mcp_surface(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_claude,
        "run_process_tree",
        _fake_claude_run(captured, _finish_result()),
    )

    with pytest.raises(ClaudeAgentTurnError, match="cannot attach") as raised:
        claude_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="build",
            output_schema=control_envelope_schema(),
            mcp_env={"WEBARCHIVER_SITE_AI_MCP_APEX_ID": "1"},
        )

    assert captured == {}
    assert raised.value.metrics["model_invoked"] is False


def test_claude_agent_turn_timeout_carries_only_sanitized_metrics(
    monkeypatch,
    tmp_path,
) -> None:
    private_session = "private-session"
    output = json.dumps(
        {
            "type": "result",
            "subtype": "secret-subtype",
            "is_error": True,
            "duration_ms": 50,
            "num_turns": 1,
            "usage": {"input_tokens": 9, "secret": private_session},
            "result": private_session,
            "session_id": private_session,
        }
    )

    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("claude", 3.0, output=output)

    monkeypatch.setattr(agent_claude, "run_process_tree", timeout)

    with pytest.raises(ClaudeAgentTurnError, match="timed out") as raised:
        claude_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="private prompt",
            output_schema=control_envelope_schema(),
            timeout=3.0,
        )

    assert raised.value.timed_out is True
    assert raised.value.metrics["model_invoked"] is True
    assert raised.value.metrics["timed_out"] is True
    assert raised.value.metrics["subtype"] == "unknown"
    assert raised.value.metrics["usage"] == {"input_tokens": 9}
    encoded = json.dumps(raised.value.metrics)
    assert private_session not in encoded
    assert "private prompt" not in encoded


def test_resolve_agent_turn_selects_transport(monkeypatch) -> None:
    from webarchiver.site_ai.agent_codex import codex_agent_turn
    from webarchiver.site_ai.agent_generation import AgentGenerationError, resolve_agent_turn

    assert resolve_agent_turn("codex") is codex_agent_turn
    assert resolve_agent_turn("claude") is claude_agent_turn
    monkeypatch.delenv("WEBARCHIVER_LLM_CLI_PROVIDER", raising=False)
    assert resolve_agent_turn() is codex_agent_turn
    with pytest.raises(AgentGenerationError):
        resolve_agent_turn("gemini")
