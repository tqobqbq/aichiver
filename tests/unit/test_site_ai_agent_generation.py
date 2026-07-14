from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai.agent_generation import (
    DEFAULT_WRITE_PROMPT,
    AgentGenerationError,
    run_agent_generation,
)
from webarchiver.site_ai.agent_lease import ControlEnvelope, FinishArtifacts, FolderRequest, Lease
from webarchiver.site_ai.agent_supervisor import AgentTurnResult, SiteAiAgentSupervisor


class _AuthoringAgent:
    """Fake agent: selects a new folder, then authors 0.py + 0.codec.html + router.py and finishes."""

    def __init__(
        self,
        *,
        write: tuple[str, ...] = ("0.py", "0.codec.html", "router.py"),
        router: str = "router.py",
        supersedes: dict[str, int] | None = None,
        script_source: str | None = None,
        plans: dict[str, int | None] | None = None,
    ) -> None:
        self.write = set(write)
        self.router = router
        self.supersedes = dict(supersedes or {})
        self.plans = dict(plans or {})
        self.script_source = script_source or (
            "from scripts.system.script_base import ScriptBase\n"
            "class GeneratedScript(ScriptBase):\n    pass\n"
            "_SCRIPT = GeneratedScript()\n"
            "receive_url = _SCRIPT.receive_url\n"
            "capture_url = _SCRIPT.capture_url\n"
            "render_url = _SCRIPT.render_url\n"
            "render_capture = _SCRIPT.render_capture\n"
        )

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
            Path(cwd, "0.py").write_text(self.script_source, encoding="utf-8")
        if "router.py" in self.write:
            Path(cwd, "router.py").write_text("def route_url(url):\n    return ''\n", encoding="utf-8")
        if "0.codec.html" in self.write:
            Path(cwd, "0.codec.html").write_text("codec artifact\n", encoding="utf-8")
        if "plans.py" in self.write:
            Path(cwd, "plans.py").write_text("def incremental(ctx):\n    return None\n", encoding="utf-8")
        return AgentTurnResult(
            envelope=ControlEnvelope(
                phase="write", action="finish", reason="done",
                artifacts=FinishArtifacts(
                    scripts=["0.py"], codecs=["0.codec.html"], router=self.router,
                    supersedes=self.supersedes, plans=self.plans,
                ),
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
    assert result["authored"]["codecs"][0].endswith("/0.codec.html")
    assert result["authored"]["router"].endswith("/router.py")
    assert result["authored"]["supersedes"] == {}
    assert result["lease"]["folder_key"] == "new"


def test_existing_target_handoff_requires_next_unused_append_only_pair(tmp_path) -> None:
    draft = tmp_path / "draft"
    draft.mkdir()
    (draft / "0.py").write_text("# existing\n", encoding="utf-8")
    (draft / "2.py").write_text("# existing\n", encoding="utf-8")
    lease = Lease(
        lease_id="lease",
        run_id="run",
        apex_domain_id=7,
        apex_hostname="example.com",
        folder_key="script-0",
        draft_root=str(draft),
        target_script_id=0,
    )
    supervisor = object.__new__(SiteAiAgentSupervisor)

    handoff = supervisor._handoff(lease)

    assert "existing append-only target" in handoff
    assert "next available pair is 1.py and 1.codec.html" in handoff
    assert "primary is 0.py" not in DEFAULT_WRITE_PROMPT


def test_generated_script_contract_requires_kind_aware_render_entrypoint(tmp_path) -> None:
    assert "render_capture" in DEFAULT_WRITE_PROMPT
    missing_render = (
        "from scripts.system.script_base import ScriptBase\n"
        "class GeneratedScript(ScriptBase):\n    pass\n"
        "_SCRIPT = GeneratedScript()\n"
        "receive_url = _SCRIPT.receive_url\n"
        "capture_url = _SCRIPT.capture_url\n"
    )

    with pytest.raises(AgentGenerationError, match="render_capture"):
        _run(_AuthoringAgent(script_source=missing_render), tmp_path)


def test_run_agent_generation_returns_declared_crawler_lineage(tmp_path) -> None:
    result = _run(_AuthoringAgent(supersedes={"0.py": 77}), tmp_path)
    assert result["authored"]["supersedes"] == {"0.py": 77}


def test_run_agent_generation_returns_declared_plans_with_authored_module(tmp_path) -> None:
    plans = {"plans.py:incremental": 86400}
    result = _run(
        _AuthoringAgent(write=("0.py", "0.codec.html", "router.py", "plans.py"), plans=plans),
        tmp_path,
    )
    assert result["authored"]["plans"] == plans
    assert result["authored"]["plans_module"].endswith("/plans.py")


def test_run_agent_generation_requires_plans_module_when_plans_declared(tmp_path) -> None:
    with pytest.raises(AgentGenerationError, match="without writing plans.py"):
        _run(_AuthoringAgent(plans={"plans.py:incremental": 86400}), tmp_path)  # never writes plans.py


def test_run_agent_generation_omits_plans_keys_when_none_declared(tmp_path) -> None:
    result = _run(_AuthoringAgent(), tmp_path)
    assert "plans" not in result["authored"]
    assert "plans_module" not in result["authored"]


def test_run_agent_generation_no_write_is_refusal(tmp_path) -> None:
    result = _run(_no_write_agent, tmp_path)
    assert result["status"] == "refused"
    assert result["generated_spec"] is None
    assert result["refusal"]["recommended_action"] == "keep_default_capture"


def test_run_agent_generation_requires_authored_files(tmp_path) -> None:
    with pytest.raises(AgentGenerationError, match="without writing"):
        _run(_AuthoringAgent(write=("0.py", "router.py")), tmp_path)  # never writes 0.codec.html


def test_run_agent_generation_rejects_artifact_path_outside_draft(tmp_path) -> None:
    with pytest.raises(AgentGenerationError, match="escapes root"):
        _run(_AuthoringAgent(router="../outside.py"), tmp_path)


def test_run_agent_generation_labels_claude_provider(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "claude")
    result = _run(_AuthoringAgent(), tmp_path)
    assert result["status"] == "agent_authored"


def test_agent_run_root_defaults_outside_repo(monkeypatch, tmp_path) -> None:
    from webarchiver.site_ai.agent_run_config import agent_run_root

    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.delenv("WEBARCHIVER_SITE_AI_RUN_ROOT", raising=False)
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(repo))

    assert Path(agent_run_root()) == tmp_path / ".webarchiver-site-ai" / "runs"


def test_round_trip_sample_routing_rejects_outside_same_number_script(tmp_path) -> None:
    from webarchiver.site_ai.errors import SitePackageError
    from webarchiver.site_ai.round_trip_samples import route_samples_to_codecs, script_codec_names

    draft = tmp_path / "draft"
    outside = tmp_path / "outside"
    draft.mkdir()
    outside.mkdir()
    script = draft / "0.py"
    codec = draft / "0.codec.html"
    script.write_text("# authored\n", encoding="utf-8")
    codec.write_text("codec\n", encoding="utf-8")
    outside_script = outside / "0.py"
    outside_script.write_text("# not authored\n", encoding="utf-8")
    router = draft / "router.py"
    router.write_text(f"def route_url(url):\n    return {str(outside_script)!r}\n", encoding="utf-8")
    script_codecs = script_codec_names(scripts=[str(script)], codecs=[str(codec)])

    with pytest.raises(SitePackageError, match="non-authored crawler"):
        route_samples_to_codecs(
            [{"url": "https://example.com/a", "html": "<main></main>"}],
            script_codecs=script_codecs,
            router_path=str(router),
        )


# -- WS9: the draft-outside-repo boundary uses the REAL git toplevel ---------------
def test_agent_repo_root_resolves_real_git_toplevel(monkeypatch, tmp_path) -> None:
    import subprocess

    from webarchiver.site_ai.agent_run_config import agent_repo_root

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(repo / "src"))

    assert Path(agent_repo_root()).resolve() == repo.resolve()


def test_agent_repo_root_falls_back_outside_git(monkeypatch, tmp_path) -> None:
    from webarchiver.site_ai.agent_run_config import agent_repo_root

    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(plain))

    assert agent_repo_root() == str(plain)
