from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import agent_generation
from webarchiver.site_ai.agent_draft_validation import DraftValidationError
from webarchiver.site_ai.agent_generation import (
    _autonomous_folder_request,
    run_agent_generation,
)
from webarchiver.site_ai.agent_lease import (
    ControlEnvelope,
    FinishArtifacts,
    FolderRequest,
    LeaseState,
)
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.agent_supervisor import (
    AgentTurnResult,
    ResolvedTarget,
    SiteAiAgentSupervisor,
    SupervisorStateError,
    drive_autonomous_session,
)


_ARTIFACTS = FinishArtifacts(
    scripts=["0.py"],
    codecs=["0.codec.html"],
    router="router.py",
    live_checks=[
        {
            "url": "https://example.com/items/1",
            "page_type": "item",
            "crawler": "0.py",
            "source_capture_ids": [7],
            "record_types": ["item"],
            "required_fields": ["source_url", "title"],
        }
    ],
)


class _BuildAgent:
    def __init__(self, *, turns: int) -> None:
        self.turns = turns
        self.calls: list[dict[str, object]] = []

    def __call__(
        self,
        *,
        phase,
        sandbox,
        cwd,
        resume_session,
        prompt,
        output_schema,
        add_dirs=None,
        mcp_env=None,
        allow_fresh_fallback=True,
        allow_incomplete_resume=False,
    ) -> AgentTurnResult:
        self.calls.append(
            {
                "phase": phase,
                "sandbox": sandbox,
                "cwd": str(cwd),
                "resume": resume_session,
                "prompt": prompt,
                "output_schema": output_schema,
                "add_dirs": add_dirs,
                "mcp_env": dict(mcp_env or {}),
                "allow_fresh_fallback": allow_fresh_fallback,
                "allow_incomplete_resume": allow_incomplete_resume,
            }
        )
        assert len(self.calls) <= self.turns
        Path(cwd, "0.py").write_text("# crawler\n", encoding="utf-8")
        Path(cwd, "0.codec.html").write_text("codec\n", encoding="utf-8")
        Path(cwd, "router.py").write_text(
            "def route_url(url):\n    return '0.py'\n",
            encoding="utf-8",
        )
        return AgentTurnResult(
            envelope=ControlEnvelope(
                phase="build",
                action="finish",
                reason="validated package",
                artifacts=_ARTIFACTS,
            ),
            session_id="build-session",
            metrics={"tool_name_counts": {"validate_draft": 1}},
        )


def _supervisor(tmp_path, agent, *, requests: list[FolderRequest]):
    repo = tmp_path / "repo"
    repo.mkdir()

    def validate_target(request: FolderRequest) -> ResolvedTarget:
        requests.append(request)
        return ResolvedTarget(
            folder_key="new",
            source_dir=None,
            target_script_id=None,
        )

    return SiteAiAgentSupervisor(
        run=AgentRun(tmp_path / "runs", "autonomous-run"),
        repo_root=repo,
        apex_domain_id=7,
        apex_hostname="example.com",
        agent_turn=agent,
        validate_target=validate_target,
    )


def test_autonomous_session_uses_only_one_build_turn_and_full_build_tools(
    tmp_path,
) -> None:
    agent = _BuildAgent(turns=1)
    requests: list[FolderRequest] = []
    supervisor = _supervisor(tmp_path, agent, requests=requests)

    outcome = drive_autonomous_session(
        supervisor,
        prompt="AUTONOMOUS BUILD",
        target=FolderRequest(choice="new", new_folder_name="example-com"),
        validate_finish=lambda _lease, _envelope: {"status": "ok"},
    )

    assert outcome.decision == "finished"
    assert outcome.lease is not None
    assert outcome.lease.state is LeaseState.FINISHED
    assert requests == [
        FolderRequest(choice="new", new_folder_name="example-com")
    ]
    assert len(agent.calls) == 1
    call = agent.calls[0]
    assert call["phase"] == "build"
    assert call["sandbox"] == "workspace-write"
    assert call["resume"] is None
    assert call["mcp_env"]["WEBARCHIVER_SITE_AI_MCP_PHASE"] == "build"
    assert call["mcp_env"]["WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH"] == call["cwd"]
    assert call["allow_fresh_fallback"] is False
    assert call["allow_incomplete_resume"] is True
    assert "AUTONOMOUS WORKSPACE" in call["prompt"]
    assert "CONTINUOUS BUILD WORKSPACE" not in call["prompt"]
    assert "draft may initially be empty" in call["prompt"]
    assert "intentionally not a Git repository" in call["prompt"]
    assert "skip git status" in call["prompt"]
    assert "tools.mcp__webarchiver__<name>" in call["prompt"]
    assert ", validate_draft." in call["prompt"]
    assert "edit with `tools.apply_patch`" in call["prompt"]
    assert "`tools.exec_command`" in call["prompt"]
    assert "without scanning ALL_TOOLS or the runtime registry" in call["prompt"]
    assert "use tools in any evidence-driven order" in call["prompt"]
    assert "phase" not in call["output_schema"]["properties"]
    assert "phase" not in call["output_schema"]["required"]
    assert call["output_schema"]["properties"]["action"]["enum"] == [
        "finish"
    ]
    assert [turn["phase"] for turn in supervisor.turn_metrics] == ["build"]


def test_autonomous_host_validation_failure_resumes_the_same_build_session(
    tmp_path,
) -> None:
    agent = _BuildAgent(turns=2)
    requests: list[FolderRequest] = []
    supervisor = _supervisor(tmp_path, agent, requests=requests)
    validations = 0

    def validate_finish(_lease, _envelope):
        nonlocal validations
        validations += 1
        if validations == 1:
            raise DraftValidationError(
                ["0.codec.html: unresolved semantic field"],
                {
                    "status": "failed",
                    "issues": ["0.codec.html: unresolved semantic field"],
                    "repair_targets": [],
                },
            )
        return {"status": "ok"}

    outcome = drive_autonomous_session(
        supervisor,
        prompt="AUTONOMOUS BUILD",
        target=FolderRequest(choice="new", new_folder_name="example-com"),
        validate_finish=validate_finish,
        max_validation_revisions=2,
    )

    assert outcome.decision == "finished"
    assert outcome.validation_revisions == 1
    assert validations == 2
    assert [call["phase"] for call in agent.calls] == ["build", "build"]
    assert agent.calls[0]["resume"] is None
    assert agent.calls[1]["resume"] == "build-session"
    assert all(
        call["mcp_env"]["WEBARCHIVER_SITE_AI_MCP_PHASE"] == "build"
        for call in agent.calls
    )
    assert all(call["allow_fresh_fallback"] is False for call in agent.calls)
    assert all(call["allow_incomplete_resume"] is True for call in agent.calls)
    retry_prompt = str(agent.calls[1]["prompt"])
    assert "AUTONOMOUS CONTINUATION" in retry_prompt
    assert "AUTONOMOUS WORKSPACE" not in retry_prompt
    assert retry_prompt.count("AUTONOMOUS BUILD") == 0
    assert "Continue the same autonomous build" in retry_prompt
    assert "validate_draft" in retry_prompt
    assert "VALIDATION REPAIR HANDOFF" not in retry_prompt
    assert [turn["phase"] for turn in supervisor.turn_metrics] == [
        "build",
        "build",
    ]


def test_autonomous_build_resume_requires_persisted_session(tmp_path) -> None:
    agent = _BuildAgent(turns=0)
    requests: list[FolderRequest] = []
    supervisor = _supervisor(tmp_path, agent, requests=requests)
    supervisor.grant(
        ControlEnvelope(
            phase="build",
            action="request_folder",
            reason="host target",
            folder=FolderRequest(choice="new", new_folder_name="example-com"),
        )
    )

    with pytest.raises(SupervisorStateError, match="persisted agent session"):
        supervisor.build(prompt="continue", resume=True)

    assert agent.calls == []


def test_autonomous_folder_request_uses_new_for_first_generation() -> None:
    target = _autonomous_folder_request(
        apex=SimpleNamespace(id=7, apex_hostname="Example.COM", route_script_id=0),
    )

    assert target == FolderRequest(
        choice="new",
        new_folder_name="example-com",
    )


def test_autonomous_folder_request_uses_frozen_package_for_rewrite() -> None:
    target = _autonomous_folder_request(
        apex=SimpleNamespace(id=7, apex_hostname="example.com", route_script_id=0),
        context={"rewrite_context": {"previous_package_id": 42}},
    )

    assert target == FolderRequest(choice="package", package_id=42)


def test_run_agent_generation_explicit_transport_still_uses_autonomous_build(
    monkeypatch,
    tmp_path,
) -> None:
    agent = _BuildAgent(turns=1)
    repo = tmp_path / "repo"
    repo.mkdir()

    def legacy_called(*_args, **_kwargs):
        raise AssertionError("legacy staged workflow must not run by default")

    monkeypatch.setattr(
        agent_generation,
        "_autonomous_prompt_and_context",
        lambda *_args, **_kwargs: (
            "AUTONOMOUS BUILD",
            {"entry_urls": ["https://example.com/items"]},
        ),
    )
    monkeypatch.setattr(
        agent_generation,
        "build_db_target_validator",
        lambda *_args, **_kwargs: lambda _request: ResolvedTarget(
            folder_key="new",
            source_dir=None,
            target_script_id=None,
        ),
    )
    monkeypatch.setattr(
        agent_generation,
        "_canonicalize_finish_codecs",
        legacy_called,
    )
    monkeypatch.setattr(
        agent_generation,
        "validate_agent_draft",
        lambda **_kwargs: {"status": "ok"},
    )
    monkeypatch.setattr(
        agent_generation,
        "_supervisor_select_evidence",
        legacy_called,
    )
    monkeypatch.setattr(
        agent_generation,
        "_supervisor_write_bootstrap",
        legacy_called,
    )
    monkeypatch.setattr(
        agent_generation,
        "drive_agent_session",
        legacy_called,
    )

    result = run_agent_generation(
        SimpleNamespace(),
        apex=SimpleNamespace(
            id=7,
            apex_hostname="example.com",
            route_script_id=0,
        ),
        run_root=tmp_path / "runs",
        run_id="explicit-transport",
        repo_root=repo,
        script_root=repo / "scripts",
        agent_turn=agent,
        register_script=lambda _db, _path: SimpleNamespace(id=123),
    )

    assert result["status"] == "agent_authored"
    assert result["agent"]["autonomous_build"] is True
    assert result["agent"]["build_turn_count"] == 1
    assert result["agent"]["select_turn_count"] == 0
    assert result["agent"]["write_turn_count"] == 0
    assert [call["phase"] for call in agent.calls] == ["build"]


def test_production_transport_cannot_enable_legacy_staged_workflow(
    tmp_path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    try:
        run_agent_generation(
            SimpleNamespace(),
            apex=SimpleNamespace(
                id=7,
                apex_hostname="example.com",
                route_script_id=0,
            ),
            run_root=tmp_path / "runs",
            run_id="legacy-production-refused",
            repo_root=repo,
            script_root=repo / "scripts",
            _legacy_staged_workflow=True,
        )
    except agent_generation.AgentGenerationError as exc:
        assert "compatibility-test-only" in str(exc)
    else:  # pragma: no cover - protects against accidentally launching Codex here.
        raise AssertionError("production must not enter the legacy staged workflow")


def test_dev_live_smoke_uses_one_build_surface() -> None:
    source_path = Path(__file__).resolve().parents[2] / "scripts" / "dev_live_smoke.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
    scripted_turn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "scripted_agent_turn"
    )
    scripted_generation = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "scripted_generation"
    )

    phase_values: dict[str, list[str]] = {
        "ControlEnvelope": [],
        "SiteAiToolContext": [],
    }
    for node in ast.walk(scripted_turn):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id in phase_values:
            for keyword in node.keywords:
                if keyword.arg == "phase" and isinstance(keyword.value, ast.Constant):
                    phase_values[node.func.id].append(str(keyword.value.value))

    generation_call = next(
        node
        for node in ast.walk(scripted_generation)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "run_agent_generation"
    )
    generation_keywords = {
        keyword.arg for keyword in generation_call.keywords if keyword.arg is not None
    }

    assert phase_values == {
        "ControlEnvelope": ["build"],
        "SiteAiToolContext": ["build", "build"],
    }
    assert "select_prompt" not in generation_keywords
    assert "write_prompt" not in generation_keywords
