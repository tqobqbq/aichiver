from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import agent_claude
from webarchiver.site_ai.agent_claude import claude_agent_turn
from webarchiver.site_ai.agent_lease import control_envelope_schema
from webarchiver.site_ai.tool_catalog import SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME


def _fake_claude_run(captured: dict, result: object, *, session_id: str = "sess-9"):
    def fake_run(argv, *, input, timeout, env, cwd=None):
        captured.setdefault("argvs", []).append(argv)
        captured.setdefault("envs", []).append(env)
        captured.setdefault("cwds", []).append(cwd)
        stdout = json.dumps(
            {"type": "result", "subtype": "success", "is_error": False, "result": result, "session_id": session_id}
        )
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    return fake_run


def test_claude_agent_turn_select_is_plan_mode(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_claude,
        "run_process_tree",
        _fake_claude_run(captured, {"phase": "select", "action": "no_write", "reason": "site needs no crawler"}),
    )

    result = claude_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert result.envelope.action == "no_write"
    assert result.session_id == "sess-9"
    argv = captured["argvs"][0]
    assert argv[:2] == ["claude", "-p"]
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--permission-mode") + 1] == "plan"
    assert "--json-schema" in argv
    assert "--resume" not in argv
    assert captured["cwds"][0] == str(tmp_path)


def test_claude_agent_turn_write_resumes_session(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_claude,
        "run_process_tree",
        _fake_claude_run(captured, {"phase": "write", "action": "finish", "reason": "done", "artifacts": {"scripts": ["0.py"], "codecs": ["0.codec.html"], "router": "router.py", "live_checks": [{"url": "https://example.test/", "page_type": "page", "crawler": "0.py", "source_capture_ids": [1], "record_types": ["page"], "required_fields": ["source_url", "title"], "min_records": 1}]}}),
    )

    result = claude_agent_turn(
        phase="write",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session="sess-9",
        prompt="edit",
        output_schema=control_envelope_schema(),
    )

    assert result.envelope.action == "finish"
    argv = captured["argvs"][0]
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert argv[argv.index("--resume") + 1] == "sess-9"


def test_claude_agent_turn_falls_back_to_fresh_when_resume_errors(monkeypatch, tmp_path) -> None:
    captured: dict[str, list] = {"argvs": []}

    def fake_run(argv, *, input, timeout, env, cwd=None):
        captured["argvs"].append(argv)
        if "--resume" in argv:
            stdout = json.dumps({"type": "result", "is_error": True, "result": "boom", "session_id": "s"})
        else:
            stdout = json.dumps(
                {"type": "result", "is_error": False, "result": {"phase": "write", "action": "finish", "reason": "fresh", "artifacts": {"scripts": ["0.py"], "codecs": ["0.codec.html"], "router": "router.py", "live_checks": [{"url": "https://example.test/", "page_type": "page", "crawler": "0.py", "source_capture_ids": [1], "record_types": ["page"], "required_fields": ["source_url", "title"], "min_records": 1}]}}, "session_id": "s2"}
            )
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="resume unsupported")

    monkeypatch.setattr(agent_claude, "run_process_tree", fake_run)

    result = claude_agent_turn(
        phase="write",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session="sess-9",
        prompt="edit",
        output_schema=control_envelope_schema(),
    )

    first, second = captured["argvs"]
    assert result.envelope.reason == "fresh"
    assert "--resume" in first
    assert "--resume" not in second


def test_claude_agent_turn_uses_agent_database_env(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", "postgresql://owner:secret@db/webarchiver")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL", "postgresql://site_ai_agent:pw@db/webarchiver")
    monkeypatch.setattr(
        agent_claude,
        "run_process_tree",
        _fake_claude_run(captured, {"phase": "select", "action": "no_write", "reason": "x"}),
    )

    claude_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert captured["envs"][0]["WEBARCHIVER_DATABASE_URL"] == "postgresql://site_ai_agent:pw@db/webarchiver"


def test_claude_agent_turn_allows_direct_select_evidence_tool(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_claude,
        "run_process_tree",
        _fake_claude_run(
            captured,
            {"phase": "select", "action": "no_write", "reason": "x"},
        ),
    )

    claude_agent_turn(
        phase="select",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
        mcp_env={"WEBARCHIVER_SITE_AI_MCP_PHASE": "select"},
    )

    argv = captured["argvs"][0]
    allowed = argv[argv.index("--allowedTools") + 1]
    assert f"mcp__webarchiver__{SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME}" in allowed


def test_resolve_agent_turn_selects_transport(monkeypatch) -> None:
    from webarchiver.site_ai.agent_generation import AgentGenerationError, resolve_agent_turn
    from webarchiver.site_ai.agent_codex import codex_agent_turn

    assert resolve_agent_turn("codex") is codex_agent_turn
    assert resolve_agent_turn("claude") is claude_agent_turn
    monkeypatch.delenv("WEBARCHIVER_LLM_CLI_PROVIDER", raising=False)
    assert resolve_agent_turn() is codex_agent_turn
    with pytest.raises(AgentGenerationError):
        resolve_agent_turn("gemini")
