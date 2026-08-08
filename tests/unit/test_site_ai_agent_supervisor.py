from __future__ import annotations

from pathlib import Path

import pytest

from webarchiver.site_ai.agent_lease import ControlEnvelope, FolderRequest
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.agent_supervisor import (
    AgentTurnResult,
    ResolvedTarget,
    SiteAiAgentSupervisor,
    TargetValidationError,
)
from webarchiver.site_ai.mcp_runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from webarchiver.site_ai.package_asset_lock import package_asset_lock
from webarchiver.site_ai.package_layout import PackageLayout


def _layout(tmp_path: Path) -> PackageLayout:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    return PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )


def test_supervisor_forwards_the_frozen_package_handoff_to_authoring_turn(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        "authoring",
        repo_root=layout.project_root,
    ).ensure_dirs()
    captured: dict[str, object] = {}

    def turn(**kwargs: object) -> AgentTurnResult:
        captured.update(kwargs)
        return AgentTurnResult(
            envelope=ControlEnvelope(
                action="finish",
                reason="done",
                payload_json="{}",
            ),
            session_id="session-1",
        )

    with package_asset_lock(layout, 12) as asset_lease:
        authoring_handoff = asset_lease.authoring_handoff()
        supervisor = SiteAiAgentSupervisor(
            run=run,
            repo_root=layout.project_root,
            apex_domain_id=2,
            apex_hostname="example.test",
            authoring_mcp_env={
                BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                BROKER_TOKEN_ENV: "0" * 64,
            },
            authoring_handoff=authoring_handoff,
            agent_turn=turn,
            validate_target=lambda request: ResolvedTarget(
                folder_key=f"package-{request.target_package_id}",
                source_dir=None,
                target_package_id=request.target_package_id,
            ),
        )
        supervisor.grant(FolderRequest(choice="create", target_package_id=12))
        envelope = supervisor.build(prompt="author")

    assert envelope.action == "finish"
    assert captured["authoring_handoff"] is authoring_handoff


def test_supervisor_rejects_a_handoff_for_another_package(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        "mismatch",
        repo_root=layout.project_root,
    ).ensure_dirs()

    with package_asset_lock(layout, 13) as asset_lease:
        supervisor = SiteAiAgentSupervisor(
            run=run,
            repo_root=layout.project_root,
            apex_domain_id=2,
            apex_hostname="example.test",
            authoring_mcp_env={
                BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                BROKER_TOKEN_ENV: "0" * 64,
            },
            authoring_handoff=asset_lease.authoring_handoff(),
            agent_turn=lambda **_kwargs: pytest.fail("turn must not run"),
            validate_target=lambda request: ResolvedTarget(
                folder_key=f"package-{request.target_package_id}",
                source_dir=None,
                target_package_id=request.target_package_id,
            ),
        )
        with pytest.raises(TargetValidationError, match="handoff package"):
            supervisor.grant(
                FolderRequest(choice="create", target_package_id=14)
            )
