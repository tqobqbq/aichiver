from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai.agent_generation import AgentGenerationError, run_agent_generation
from webarchiver.site_ai.agent_lease import ControlEnvelope, FinishArtifacts, FolderRequest
from webarchiver.site_ai.agent_supervisor import AgentTurnResult


class _AuthoringAgent:
    """Fake agent: selects a new folder, then authors 0.py + router.py + template.json and finishes."""

    def __init__(self, *, write: tuple[str, ...] = ("0.py", "router.py", "template.json"), router: str = "router.py") -> None:
        self.write = set(write)
        self.router = router

    def __call__(self, *, phase, sandbox, cwd, resume_session, prompt, output_schema, add_dirs=None, mcp_env=None) -> AgentTurnResult:
        if phase == "select":
            return AgentTurnResult(
                envelope=ControlEnvelope(
                    phase="select", action="request_folder", reason="build a crawler",
                    folder=FolderRequest(choice="new", new_folder_name="example_com"),
                ),
                session_id="s1",
            )
        if "0.py" in self.write:
            Path(cwd, "0.py").write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 1}\n", encoding="utf-8")
        if "router.py" in self.write:
            Path(cwd, "router.py").write_text("def route_url(url):\n    return ''\n", encoding="utf-8")
        if "template.json" in self.write:
            Path(cwd, "template.json").write_text(json.dumps({"parts": [], "meta": {}}), encoding="utf-8")
        return AgentTurnResult(
            envelope=ControlEnvelope(
                phase="write", action="finish", reason="done",
                artifacts=FinishArtifacts(scripts=["0.py"], router=self.router, template="template.json"),
            ),
            session_id="s1",
        )


def _no_write_agent(*, phase, sandbox, cwd, resume_session, prompt, output_schema, add_dirs=None, mcp_env=None) -> AgentTurnResult:
    return AgentTurnResult(envelope=ControlEnvelope(phase="select", action="no_write", reason="not worthwhile"), session_id="s1")


def _run(agent, tmp_path, **overrides):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    kwargs = dict(
        db=SimpleNamespace(),
        apex=SimpleNamespace(id=7, apex_hostname="example.com"),
        run_root=tmp_path / "runs",
        run_id="r1",
        repo_root=repo,
        script_root=repo / "scripts",
        agent_turn=agent,
        register_script=lambda db, path: SimpleNamespace(id=123),
    )
    kwargs.update(overrides)
    return run_agent_generation(**kwargs)


def test_run_agent_generation_registers_authored_script(tmp_path) -> None:
    result = _run(_AuthoringAgent(), tmp_path)
    assert result["status"] == "agent_authored"
    assert result["script_id"] == 123
    assert result["script_path"].endswith("/0.py")
    assert result["authored"]["scripts"][0].endswith("/0.py")
    assert result["authored"]["router"].endswith("/router.py")
    assert result["authored"]["template"].endswith("/template.json")
    assert result["lease"]["folder_key"] == "new"


def test_run_agent_generation_no_write_is_refusal(tmp_path) -> None:
    result = _run(_no_write_agent, tmp_path)
    assert result["status"] == "refused"
    assert result["generated_spec"] is None
    assert result["refusal"]["recommended_action"] == "keep_default_capture"


def test_run_agent_generation_requires_authored_files(tmp_path) -> None:
    with pytest.raises(AgentGenerationError, match="without writing"):
        _run(_AuthoringAgent(write=("0.py", "router.py")), tmp_path)  # never writes template.json


def test_run_agent_generation_rejects_artifact_path_outside_draft(tmp_path) -> None:
    with pytest.raises(AgentGenerationError, match="escapes root"):
        _run(_AuthoringAgent(router="../outside.py"), tmp_path)


def test_run_agent_generation_labels_claude_provider(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "claude")
    result = _run(_AuthoringAgent(), tmp_path)
    assert result["status"] == "agent_authored"


def test_agent_run_root_defaults_outside_repo(monkeypatch, tmp_path) -> None:
    from webarchiver.site_ai.service import _agent_run_root

    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.delenv("WEBARCHIVER_SITE_AI_RUN_ROOT", raising=False)
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(repo))

    assert Path(_agent_run_root()) == tmp_path / ".webarchiver-site-ai" / "runs"


# -- WS9: the draft-outside-repo boundary uses the REAL git toplevel ---------------
def test_agent_repo_root_resolves_real_git_toplevel(monkeypatch, tmp_path) -> None:
    import subprocess

    from webarchiver.site_ai.service import _agent_repo_root

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(repo / "src"))

    assert Path(_agent_repo_root()).resolve() == repo.resolve()


def test_agent_repo_root_falls_back_outside_git(monkeypatch, tmp_path) -> None:
    from webarchiver.site_ai.service import _agent_repo_root

    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(plain))

    assert _agent_repo_root() == str(plain)
