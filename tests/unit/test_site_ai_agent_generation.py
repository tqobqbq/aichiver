from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_claude_provider import _VALID_GENERATED_SPEC_PAYLOAD
from webarchiver.site_ai.agent_generation import AgentGenerationError, run_agent_generation
from webarchiver.site_ai.agent_lease import ControlEnvelope, FolderRequest
from webarchiver.site_ai.agent_supervisor import AgentTurnResult

_REFUSAL_SPEC = {
    "decision": "refuse_generation",
    "refusal_reason": "low template repetition",
    "recommended_action": "keep_default_capture",
    "change_plan": {
        "decision": "refuse_generation",
        "reason": "low template repetition",
        "change_type": "refusal",
        "render_impact": "No site AI renderer will be promoted.",
        "rollback_plan": "Continue default capture.",
    },
}


class _SpecWritingAgent:
    """Fake agent: selects a new folder, then writes a spec into its draft and finishes."""

    def __init__(self, spec_payload: dict | None, *, write_spec: bool = True) -> None:
        self.spec_payload = spec_payload
        self.write_spec = write_spec

    def __call__(self, *, phase, sandbox, cwd, resume_session, prompt, output_schema, add_dirs=None) -> AgentTurnResult:
        if phase == "select":
            envelope = ControlEnvelope(
                phase="select", action="request_folder", reason="build a crawler",
                folder=FolderRequest(choice="new", new_folder_name="example_com"),
            )
            return AgentTurnResult(envelope=envelope, session_id="s1")
        if self.write_spec and self.spec_payload is not None:
            Path(cwd, "generated_spec.json").write_text(json.dumps(self.spec_payload), encoding="utf-8")
        return AgentTurnResult(
            envelope=ControlEnvelope(phase="write", action="finish", reason="done", generated_spec_path="generated_spec.json"),
            session_id="s1",
        )


def _no_write_agent(*, phase, sandbox, cwd, resume_session, prompt, output_schema, add_dirs=None) -> AgentTurnResult:
    return AgentTurnResult(envelope=ControlEnvelope(phase="select", action="no_write", reason="not worthwhile"), session_id="s1")


def _run(agent, tmp_path, **overrides):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)

    def generate_script_from_plan(plan: dict, *, output_dir: Path) -> dict[str, object]:
        output_dir.mkdir(parents=True, exist_ok=True)
        script_path = output_dir / "gen.py"
        script_path.write_text("VALUE = 1\n", encoding="utf-8")
        return {"script_name": plan["script_name"], "script_path": str(script_path)}

    kwargs = dict(
        db=SimpleNamespace(),
        apex=SimpleNamespace(id=7, apex_hostname="example.com"),
        run_root=tmp_path / "runs",
        run_id="r1",
        evidence={"urls": 3},
        repo_root=repo,
        script_root=repo / "scripts",
        agent_turn=agent,
        generate_script_from_plan=generate_script_from_plan,
        register_script=lambda db, path: SimpleNamespace(id=123),
    )
    kwargs.update(overrides)
    return run_agent_generation(**kwargs)


def test_run_agent_generation_compiles_agent_spec(tmp_path) -> None:
    result = _run(_SpecWritingAgent(_VALID_GENERATED_SPEC_PAYLOAD), tmp_path)
    assert result["status"] == "generated_spec"
    assert result["script_id"] == 123
    assert result["script_path"].endswith("/generated/gen.py")
    assert result["generated_spec"]["site_profile"]["domains"] == ["example.com"]
    assert result["lease"]["folder_key"] == "new"


def test_run_agent_generation_no_write_is_refusal(tmp_path) -> None:
    result = _run(_no_write_agent, tmp_path)
    assert result["status"] == "refused"
    assert result["generated_spec"] is None
    assert result["refusal"]["recommended_action"] == "keep_default_capture"


def test_run_agent_generation_passes_through_spec_refusal(tmp_path) -> None:
    result = _run(_SpecWritingAgent(_REFUSAL_SPEC), tmp_path)
    assert result["status"] == "refused"
    assert result["generated_spec"]["decision"] == "refuse_generation"


def test_run_agent_generation_requires_spec_file(tmp_path) -> None:
    with pytest.raises(AgentGenerationError, match="without writing"):
        _run(_SpecWritingAgent(None, write_spec=False), tmp_path)


def test_run_agent_generation_rejects_spec_path_outside_draft(tmp_path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_VALID_GENERATED_SPEC_PAYLOAD), encoding="utf-8")

    class EscapingSpecAgent(_SpecWritingAgent):
        def __call__(self, *, phase, sandbox, cwd, resume_session, prompt, output_schema, add_dirs=None) -> AgentTurnResult:
            if phase == "select":
                return super().__call__(
                    phase=phase,
                    sandbox=sandbox,
                    cwd=cwd,
                    resume_session=resume_session,
                    prompt=prompt,
                    output_schema=output_schema,
                )
            return AgentTurnResult(
                envelope=ControlEnvelope(
                    phase="write",
                    action="finish",
                    reason="done",
                    generated_spec_path=str(outside),
                ),
                session_id="s1",
            )

    with pytest.raises(AgentGenerationError, match="escapes root"):
        _run(EscapingSpecAgent(_VALID_GENERATED_SPEC_PAYLOAD), tmp_path)


def test_run_agent_generation_rejects_generator_output_outside_draft(tmp_path) -> None:
    def bad_generator(_plan: dict, *, output_dir: Path) -> dict[str, object]:
        outside = tmp_path / "outside.py"
        outside.write_text("VALUE = 1\n", encoding="utf-8")
        return {"script_name": "bad", "script_path": str(outside)}

    with pytest.raises(AgentGenerationError, match="escapes root"):
        _run(_SpecWritingAgent(_VALID_GENERATED_SPEC_PAYLOAD), tmp_path, generate_script_from_plan=bad_generator)


def test_cli_autonomy_enabled_reads_env(monkeypatch) -> None:
    from webarchiver.site_ai.service import _cli_autonomy_enabled

    # The CLI agent backend is the default; only an explicit HTTP backend opts out.
    monkeypatch.delenv("WEBARCHIVER_LLM_BACKEND", raising=False)
    assert _cli_autonomy_enabled() is True
    monkeypatch.setenv("WEBARCHIVER_LLM_BACKEND", "cli")
    assert _cli_autonomy_enabled() is True
    monkeypatch.setenv("WEBARCHIVER_LLM_BACKEND", "http")
    assert _cli_autonomy_enabled() is False


def test_agent_run_root_defaults_outside_repo(monkeypatch, tmp_path) -> None:
    from webarchiver.site_ai.service import _agent_run_root

    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.delenv("WEBARCHIVER_SITE_AI_RUN_ROOT", raising=False)
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(repo))

    assert Path(_agent_run_root()) == tmp_path / ".webarchiver-site-ai" / "runs"


def test_service_uses_injected_agent_backend() -> None:
    from webarchiver.site_ai.service import SiteAiCrawlerGenerationService

    sentinel = {"status": "refused", "generated_spec": None, "refusal": {}}
    service = SiteAiCrawlerGenerationService(agent_backend=lambda: True, agent_generation_fn=lambda *a, **k: sentinel)
    assert service._agent_backend() is True
    assert service._agent_generation_fn() is sentinel


# -- WS9: the draft-outside-repo boundary uses the REAL git toplevel ---------------
def test_agent_repo_root_resolves_real_git_toplevel(monkeypatch, tmp_path) -> None:
    import subprocess

    from webarchiver.site_ai.service import _agent_repo_root

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    # Point the configured CLI root at a SUBDIR of the real repo.
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(repo / "src"))

    # The boundary resolves to the real toplevel, not the misconfigured subdir.
    assert Path(_agent_repo_root()).resolve() == repo.resolve()


def test_agent_repo_root_falls_back_outside_git(monkeypatch, tmp_path) -> None:
    from webarchiver.site_ai.service import _agent_repo_root

    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(plain))

    assert _agent_repo_root() == str(plain)


def test_run_agent_generation_labels_claude_provider(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "claude")
    result = _run(_SpecWritingAgent(_VALID_GENERATED_SPEC_PAYLOAD), tmp_path)
    assert result["status"] == "generated_spec"
    # Provenance follows the resolved provider: session persisted under claude, not codex.
    sessions = tmp_path / "runs" / "r1" / "sessions"
    assert (sessions / "claude.json").exists()
    assert not (sessions / "codex.json").exists()
