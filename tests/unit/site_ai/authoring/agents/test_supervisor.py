from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.site_ai.authoring.agents.failures import SupervisorStateError
from aichiver.site_ai.authoring.agents.terminal import ControlEnvelope
from aichiver.site_ai.authoring.agents.run import AgentRun
from aichiver.site_ai.authoring.agents.supervisor import (
    AgentTurnResult,
    AuthoringStatus,
    SiteAiAgentSupervisor,
)
from aichiver.site_ai.authoring.generation.capabilities import (
    DirectAuthoringCapabilities,
)
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.layout import PackageLayout


def _layout(tmp_path: Path) -> PackageLayout:
    project = tmp_path / "project"
    package_zero = project / "scripts" / "site_packages" / "0"
    package_zero.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=package_zero,
        project_root=project,
    )
    layout.ensure_directories()
    return layout


def _access(tmp_path: Path, candidate: Path):
    source = tmp_path / "formal-source"
    approved = tmp_path / "approved-knowledge"
    packfiles = tmp_path / "packfiles"
    proposal = tmp_path / "package-state" / "knowledge-proposals" / "draft"
    for path in (source, approved, packfiles, proposal):
        path.mkdir(parents=True, exist_ok=True)
    capabilities = DirectAuthoringCapabilities(
        application_dsn="postgresql+psycopg://author:secret@db.invalid/aichiver",
        artifact_packfile_root=packfiles,
        approved_knowledge_root=approved,
        source_read_paths=(source,),
    )
    return capabilities.bind(
        candidate_workspace=candidate,
        knowledge_proposal_workspace=proposal,
        run_root=tmp_path / "runs",
    )


def test_supervisor_forwards_only_direct_authoring_capabilities(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    candidate = layout.candidates / "job-7"
    candidate.mkdir()
    access = _access(tmp_path, candidate)
    run = AgentRun(tmp_path / "runs", "direct", repo_root=layout.project_root).ensure_dirs()
    observed: dict[str, object] = {}

    def turn(**kwargs: object) -> AgentTurnResult:
        observed.update(kwargs)
        return AgentTurnResult(
            envelope=ControlEnvelope(
                action="submit",
                reason="complete",
            ),
            session_id="thread-1",
            metrics={"tool_call_count": 3},
        )

    with package_asset_lock(layout, 12) as asset_lock:
        supervisor = SiteAiAgentSupervisor(
            run=run,
            repo_root=layout.project_root,
            apex_domain_id=2,
            apex_hostname="example.test",
            candidate_workspace=candidate,
            target_package_id=12,
            direct_access=access,
            authoring_handoff=asset_lock.authoring_handoff(),
            authoring_cgroup_root=Path("/__aichiver_test_cgroup__"),
            agent_turn=turn,
        )
        envelope = supervisor.build(prompt="author the package")
        state = supervisor.submit()

    assert envelope.action == "submit"
    assert state.status is AuthoringStatus.SUBMITTED
    assert observed["sandbox"] == "workspace-write"
    assert observed["cwd"] == candidate.resolve()
    assert observed["read_paths"] == access.read_paths
    assert observed["write_paths"] == (candidate.resolve(), access.knowledge_proposal_workspace)
    assert observed["authoring_env"] == access.environment
    assert observed["network_enabled"] is True
    assert observed["network_domains"] == ("*",)
    assert "mcp_env" not in observed
    assert "broker" not in repr(observed).casefold()
    assert run.load_session("codex") == "thread-1"


def test_supervisor_repair_must_resume_the_same_cli_session(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    candidate = layout.candidates / "job-8"
    candidate.mkdir()
    access = _access(tmp_path, candidate)
    run = AgentRun(tmp_path / "runs", "repair", repo_root=layout.project_root).ensure_dirs()
    calls: list[dict[str, object]] = []

    def turn(**kwargs: object) -> AgentTurnResult:
        calls.append(dict(kwargs))
        return AgentTurnResult(
            envelope=ControlEnvelope(
                action="submit",
                reason="ready",
            ),
            session_id="thread-stable",
        )

    with package_asset_lock(layout, 12) as asset_lock:
        supervisor = SiteAiAgentSupervisor(
            run=run,
            repo_root=layout.project_root,
            apex_domain_id=2,
            apex_hostname="example.test",
            candidate_workspace=candidate,
            target_package_id=12,
            direct_access=access,
            authoring_handoff=asset_lock.authoring_handoff(),
            authoring_cgroup_root=Path("/__aichiver_test_cgroup__"),
            agent_turn=turn,
        )
        supervisor.build(prompt="initial")
        supervisor.build(
            prompt="repair",
            context={"validation_summary": {"status": "failed"}},
            resume=True,
        )

    assert calls[0]["resume_session"] is None
    assert calls[1]["resume_session"] == "thread-stable"
    assert calls[1]["validation_revision"] is True

    with pytest.raises(SupervisorStateError, match="refuse requires a reason"):
        supervisor.refuse(7)  # type: ignore[arg-type]
    assert supervisor.refuse("cannot repair reliably").status is AuthoringStatus.REFUSED
    with pytest.raises(SupervisorStateError, match="active authoring"):
        supervisor.submit()
