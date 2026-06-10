from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from webarchiver.site_ai import agent_codex
from webarchiver.site_ai.agent_codex import codex_agent_turn
from webarchiver.site_ai.agent_lease import control_envelope_schema


def _fake_run_factory(captured: dict, envelope: dict, session_event: str = '{"session_id": "sess-7"}\n'):
    def fake_run(argv, *, input, timeout, env):
        captured.setdefault("argvs", []).append(argv)
        captured.setdefault("envs", []).append(env)
        out = Path(argv[argv.index("--output-last-message") + 1])
        out.write_text(json.dumps(envelope), encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout=session_event, stderr="")

    return fake_run


def test_codex_agent_turn_select_phase_is_fresh_read_only(monkeypatch, tmp_path) -> None:
    captured: dict = {}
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
        output_schema=control_envelope_schema(),
    )

    assert result.envelope.action == "no_write"
    assert result.session_id == "sess-7"
    argv = captured["argvs"][0]
    assert argv[:2] == ["codex", "exec"]
    assert "resume" not in argv
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert argv[argv.index("--cd") + 1] == str(tmp_path)
    assert argv[-1] == "-"


def test_codex_agent_turn_write_phase_resumes_session(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(captured, {"phase": "write", "action": "finish", "reason": "done", "artifacts": {"scripts": ["0.py"], "router": "router.py", "template": "template.json"}}, session_event=""),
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
            out.write_text(json.dumps({"phase": "write", "action": "finish", "reason": "fresh", "artifacts": {"scripts": ["0.py"], "router": "router.py", "template": "template.json"}}), encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="resume unsupported")

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="write",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session="sess-7",
        prompt="edit",
        output_schema=control_envelope_schema(),
    )

    first, second = captured["argvs"]
    assert result.envelope.reason == "fresh"
    assert "resume" in first
    assert "resume" not in second
    assert second[second.index("--sandbox") + 1] == "workspace-write"
    assert second[second.index("--cd") + 1] == str(tmp_path)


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
        config_overrides=["model_reasoning_effort=low"],
    )

    argv = captured["argvs"][0]
    assert argv[argv.index("-c") + 1] == "model_reasoning_effort=low"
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
