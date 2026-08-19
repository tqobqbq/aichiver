from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import aichiver.site_ai.authoring.agents.session_driver as agent_session_driver
import aichiver.site_ai.authoring.agents.supervisor as agent_supervisor
from aichiver.site_ai.authoring.generation import errors as generation_errors
from aichiver.site_ai.authoring.generation import flow as agent_generation
from aichiver.site_ai.authoring.generation import reference as agent_reference
from aichiver.site_ai.authoring.agents.failures import (
    AutonomousSessionDeadlineExceeded,
)
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.package.tree import PackageTree


_TEST_AUTHORING_CGROUP_ROOT = Path("/__aichiver_test_authoring_cgroup__")
def test_deadline_failure_preserves_recorded_supervisor_turn_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    workspace = tmp_path / "candidate"
    repo.mkdir()
    workspace.mkdir()
    reference_sha256 = "d" * 64
    provider_turn = {
        "model_invoked": True,
        "elapsed_seconds": 12.5,
        "tool_call_count": 3,
        "tool_name_counts": {"provider-tool-sentinel": 3},
        "usage": {
            "input_tokens": 100,
            "cached_input_tokens": 80,
            "output_tokens": 10,
            "total_tokens": 110,
        },
        "stream_budget": {
            "profile": "aichiver-codex-stream-budget-v2",
            "configured": True,
            "observer_attached": True,
        },
    }

    class FakeSupervisor:
        def __init__(self, **kwargs: object) -> None:
            self.run = kwargs["run"]
            self.turn_metrics = [provider_turn]
            self.autonomous_session_budget = {
                "profile": "aichiver-autonomous-session-budget-v2",
                "deadline_exceeded": True,
                "stop_reason": "deadline_exceeded",
                "stage": "finish",
                "timeout_seconds": 12.5,
            }

    def fail_at_deadline(*_args: object, **_kwargs: object) -> None:
        raise AutonomousSessionDeadlineExceeded(
            {
                "profile": "aichiver-autonomous-session-budget-v2",
                "timeout_seconds": 12.5,
                "stage": "build_initial",
            }
        )

    def build_reference(
        _repo: Path,
        reference: Path,
        **_kwargs: object,
    ) -> None:
        reference.mkdir(parents=True)

    def validate_reference(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {
            "status": "ok",
            "profile": "test-reference",
            "file_count": 1,
            "content_file_count": 1,
            "sha256": reference_sha256,
            "manifest_sha256": "e" * 64,
        }

    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "claude")
    monkeypatch.setattr(agent_supervisor, "SiteAiAgentSupervisor", FakeSupervisor)
    monkeypatch.setattr(
        agent_session_driver,
        "drive_autonomous_session",
        fail_at_deadline,
    )
    monkeypatch.setattr(agent_reference, "build_agent_reference_tree", build_reference)
    monkeypatch.setattr(
        agent_reference,
        "validate_agent_reference_tree",
        validate_reference,
    )

    default = repo / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=repo,
    )
    with package_asset_lock(layout, 7) as asset_lease:
        with pytest.raises(generation_errors.AgentGenerationError) as raised:
            agent_generation.run_agent_generation(
                apex=SimpleNamespace(id=3, apex_hostname="example.test"),
                target_package_id=7,
                operation="create",
                workspace=workspace,
                validate_candidate=lambda path: {
                    "status": "ok",
                    "candidate_digest": PackageTree.capture(path).digest,
                },
                run_root=tmp_path / "runs",
                run_id="deadline-run",
                repo_root=repo,
                authoring_mcp_env={
                    BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                    BROKER_TOKEN_ENV: "0" * 64,
                },
                authoring_tool_call_limit=160,
                authoring_uncached_token_limit=1_000_000,
                authoring_wall_time_limit_seconds=None,
                authoring_handoff=asset_lease.authoring_handoff(),
                authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
                agent_turn=lambda **_kwargs: None,
            )

    metrics = raised.value.metrics
    assert metrics is not None
    assert metrics["run_id"] == "deadline-run"
    assert metrics["elapsed_seconds"] == 12.5
    assert metrics["tool_call_count"] == 3
    assert metrics["tool_name_counts"] == {"provider-tool-sentinel": 3}
    assert metrics["usage"] == {
        "cached_input_tokens": 80,
        "input_tokens": 100,
        "output_tokens": 10,
        "total_tokens": 110,
    }
    assert metrics["timed_out"] is True
    assert metrics["inconclusive"] is True
    assert metrics["deadline_exceeded"] is True
    assert metrics["stage"] == "finish"
    assert metrics["timeout_seconds"] == 12.5
    assert metrics["turns"] == [provider_turn]


def test_provider_failure_exposes_usage_from_all_recorded_turn_deltas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    workspace = tmp_path / "candidate"
    repo.mkdir()
    workspace.mkdir()
    reference_sha256 = "d" * 64
    first_turn = {
        "model_invoked": True,
        "usage_accounting_complete": True,
        "usage": {
            "input_tokens": 100,
            "cached_input_tokens": 80,
            "output_tokens": 10,
            "total_tokens": 110,
        },
    }
    second_turn = {
        "model_invoked": True,
        "usage_accounting_complete": True,
        "inconclusive": True,
        "provider_stall": True,
        "usage": {
            "input_tokens": 20,
            "cached_input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 25,
        },
    }

    class FakeSupervisor:
        def __init__(self, **kwargs: object) -> None:
            self.run = kwargs["run"]
            self.turn_metrics = [first_turn, second_turn]

    class ProviderFailure(RuntimeError):
        def __init__(self) -> None:
            self.metrics = second_turn
            super().__init__("provider failed")

    def fail_after_two_turns(*_args: object, **_kwargs: object) -> None:
        raise ProviderFailure

    def build_reference(
        _repo: Path,
        reference: Path,
        **_kwargs: object,
    ) -> None:
        reference.mkdir(parents=True)

    def validate_reference(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {
            "status": "ok",
            "profile": "test-reference",
            "file_count": 1,
            "content_file_count": 1,
            "sha256": reference_sha256,
            "manifest_sha256": "e" * 64,
        }

    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "claude")
    monkeypatch.setattr(agent_supervisor, "SiteAiAgentSupervisor", FakeSupervisor)
    monkeypatch.setattr(
        agent_session_driver,
        "drive_autonomous_session",
        fail_after_two_turns,
    )
    monkeypatch.setattr(agent_reference, "build_agent_reference_tree", build_reference)
    monkeypatch.setattr(
        agent_reference,
        "validate_agent_reference_tree",
        validate_reference,
    )

    default = repo / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=repo,
    )
    with package_asset_lock(layout, 7) as asset_lease:
        with pytest.raises(generation_errors.AgentGenerationError) as raised:
            agent_generation.run_agent_generation(
                apex=SimpleNamespace(id=3, apex_hostname="example.test"),
                target_package_id=7,
                operation="create",
                workspace=workspace,
                validate_candidate=lambda _path: {"status": "ok"},
                run_root=tmp_path / "runs",
                run_id="two-turn-failure",
                repo_root=repo,
                authoring_mcp_env={
                    BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                    BROKER_TOKEN_ENV: "0" * 64,
                },
                authoring_tool_call_limit=160,
                authoring_uncached_token_limit=1_000_000,
                authoring_wall_time_limit_seconds=None,
                authoring_handoff=asset_lease.authoring_handoff(),
                authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
                agent_turn=lambda **_kwargs: None,
            )

    assert isinstance(raised.value.__cause__, ProviderFailure)
    assert raised.value.metrics is not None
    assert raised.value.metrics["turn_count"] == 2
    assert raised.value.metrics["provider_stall"] is True
    assert raised.value.metrics["inconclusive"] is True
    assert raised.value.metrics["usage"] == {
        "cached_input_tokens": 90,
        "input_tokens": 120,
        "output_tokens": 15,
        "total_tokens": 135,
    }
