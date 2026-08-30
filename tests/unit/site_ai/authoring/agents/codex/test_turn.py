from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from aichiver.site_ai.authoring.agents.codex import home, native_runtime, turn
from aichiver.site_ai.authoring.agents.terminal import control_envelope_schema


def test_codex_turn_launches_workspace_write_with_zero_custom_mcp(
    monkeypatch,
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    proposal = tmp_path / "proposal"
    source = tmp_path / "source"
    packfiles = tmp_path / "packfiles"
    for path in (candidate, proposal, source, packfiles):
        path.mkdir()
    codex_home = tmp_path / "isolated-home"
    captured: dict[str, object] = {}

    def prepare_home(path: Path, **_kwargs: object) -> dict[str, object]:
        Path(path).mkdir(parents=True, exist_ok=True)
        (Path(path) / "config.toml").write_text("", encoding="utf-8")
        return {"isolated_codex_home": True}

    def run(argv, *, input, timeout, env, cwd, stdout_line_observer):
        captured.update(
            argv=list(argv),
            input=input,
            timeout=timeout,
            env=dict(env),
            cwd=cwd,
        )
        output = Path(argv[argv.index("--output-last-message") + 1])
        output.write_text(
            json.dumps({"action": "submit", "reason": "ready"}),
            encoding="utf-8",
        )
        stdout = (
            '{"type":"thread.started","thread_id":"thread-1"}\n'
            '{"type":"turn.completed"}\n'
        )
        stdout_line_observer(stdout.splitlines(keepends=True)[0])
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(home, "prepare_site_ai_codex_home", prepare_home)
    monkeypatch.setattr(
        native_runtime,
        "_resolve_native_codex_helper",
        lambda _binary=None: Path("/opt/codex/bin/codex"),
    )
    monkeypatch.setattr(turn, "run_process_tree", run)

    result = turn.codex_agent_turn(
        phase="authoring",
        sandbox="workspace-write",
        cwd=candidate,
        resume_session=None,
        prompt="author",
        output_schema=control_envelope_schema(),
        codex_home=codex_home,
        read_paths=(source, packfiles),
        write_paths=(candidate, proposal),
        authoring_env={
            "AICHIVER_DATABASE_URL": "postgresql://author:secret@db/aichiver",
            "AICHIVER_ARTIFACT_PACKFILE_ROOT": str(packfiles),
        },
        network_enabled=True,
        network_domains=("*",),
        unix_sockets=(Path("/var/run/postgresql/.s.PGSQL.5432"),),
        allow_incomplete_resume=True,
    )

    argv = captured["argv"]
    assert isinstance(argv, list)
    assert argv[:3] == ["/opt/codex/bin/codex", "exec", "--strict-config"]
    assert "mcp_servers={}" in argv
    assert result.metrics["workspace_access"] == "write"
    assert 'domains={"*"="allow"}' in " ".join(argv)
    assert "aichiver.site_ai.authoring.mcp" not in " ".join(argv)
    assert "broker" not in " ".join(argv).casefold()
    environment = captured["env"]
    assert isinstance(environment, dict)
    assert environment["AICHIVER_DATABASE_URL"].startswith("postgresql://")
    assert not any("BROKER" in name for name in environment)
    assert result.envelope.action == "submit"
    assert result.session_id == "thread-1"
    assert result.metrics["custom_mcp_servers"] == 0
