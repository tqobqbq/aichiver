from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from aichiver.site_ai.authoring.agents.lease import ControlEnvelope, FolderRequest, LeaseState
from aichiver.site_ai.authoring.agents.run import AgentRun
from aichiver.site_ai.authoring.agents.failures import (
    AutonomousSessionDeadlineExceeded,
    SupervisorStateError,
    TargetValidationError,
    generation_failure_projection_payload,
)
from aichiver.site_ai.authoring.agents.session_driver import drive_autonomous_session
from aichiver.site_ai.authoring.agents.supervisor import (
    AgentTurnResult,
    ResolvedTarget,
    SiteAiAgentSupervisor,
)


def test_generation_failure_projection_requires_private_supervisor_seal() -> None:
    spoof = {
        "profile": "aichiver-site-ai-generation-failure-v1",
        "phase": "provider_turn",
        "action": "transport_error",
    }
    assert generation_failure_projection_payload(spoof) is None


def test_supervisor_seals_fixed_provider_failure_without_exception_text(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        "sealed-provider-failure",
        repo_root=layout.project_root,
    ).ensure_dirs()
    secret = "DYNAMIC_PROVIDER_FAILURE_SENTINEL"

    def turn(**_kwargs: object) -> AgentTurnResult:
        raise RuntimeError(secret)

    with package_asset_lock(layout, 12) as asset_lease:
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
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            agent_turn=turn,
            validate_target=lambda request: ResolvedTarget(
                folder_key=f"package-{request.target_package_id}",
                source_dir=None,
                target_package_id=request.target_package_id,
            ),
        )
        supervisor.grant(FolderRequest(choice="create", target_package_id=12))
        with pytest.raises(RuntimeError, match=secret):
            supervisor.build(prompt="author")

    projection = generation_failure_projection_payload(
        supervisor._generation_failure_projection()
    )
    assert projection == {
        "profile": "aichiver-site-ai-generation-failure-v1",
        "phase": "provider_turn",
        "action": "transport_error",
    }
    assert secret not in repr(projection)


from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.layout import PackageLayout


_TEST_AUTHORING_CGROUP_ROOT = Path("/__aichiver_test_authoring_cgroup__")


def _layout(tmp_path: Path) -> PackageLayout:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    return PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )


def _supervisor_with_apex_id(
    tmp_path: Path,
    apex_domain_id: object,
) -> SiteAiAgentSupervisor:
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        "apex-identity",
        repo_root=layout.project_root,
    ).ensure_dirs()
    with package_asset_lock(layout, 12) as asset_lease:
        return SiteAiAgentSupervisor(
            run=run,
            repo_root=layout.project_root,
            apex_domain_id=apex_domain_id,  # type: ignore[arg-type]
            apex_hostname="example.test",
            authoring_mcp_env={
                BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                BROKER_TOKEN_ENV: "0" * 64,
            },
            authoring_handoff=asset_lease.authoring_handoff(),
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            agent_turn=lambda **_kwargs: None,  # type: ignore[arg-type]
            validate_target=lambda _request: None,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("apex_domain_id", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_supervisor_accepts_any_apex_database_integer(
    tmp_path: Path,
    apex_domain_id: int,
) -> None:
    supervisor = _supervisor_with_apex_id(tmp_path, apex_domain_id)

    assert supervisor.apex_domain_id == apex_domain_id


@pytest.mark.parametrize(
    "apex_domain_id",
    (True, "1", 1.0, -(1 << 31) - 1, 1 << 31),
)
def test_supervisor_rejects_non_database_apex_ids(
    tmp_path: Path,
    apex_domain_id: object,
) -> None:
    with pytest.raises(SupervisorStateError, match="apex_domain_id"):
        _supervisor_with_apex_id(tmp_path, apex_domain_id)


def test_supervisor_forwards_the_frozen_package_handoff_to_authoring_turn(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        "authoring",
        repo_root=layout.project_root,
    ).ensure_dirs()
    reference = tmp_path / "reference"
    reference.mkdir()
    runtime_sha256 = "a" * 64
    host_secret = "postgresql://audit:never-forward@example.invalid/db"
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
            reference_root=reference,
            apex_domain_id=2,
            apex_hostname="example.test",
            authoring_mcp_env={
                BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                BROKER_TOKEN_ENV: "0" * 64,
            },
            authoring_handoff=authoring_handoff,
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            agent_turn=turn,
            validate_target=lambda request: ResolvedTarget(
                folder_key=f"package-{request.target_package_id}",
                source_dir=None,
                target_package_id=request.target_package_id,
            ),
            mcp_runtime_sha256=runtime_sha256,
            host_only_forbidden_values={
                "AICHIVER_DATABASE_URL": host_secret,
            },
        )
        supervisor.grant(FolderRequest(choice="create", target_package_id=12))
        envelope = supervisor.build(prompt="author")

    assert envelope.action == "finish"
    assert captured["authoring_handoff"] is authoring_handoff
    assert captured["authoring_cgroup_root"] == _TEST_AUTHORING_CGROUP_ROOT
    assert captured["mcp_runtime_root"] == reference.resolve()
    assert captured["mcp_runtime_sha256"] == runtime_sha256
    assert captured["host_only_forbidden_values"] == {
        "AICHIVER_DATABASE_URL": host_secret,
    }
    assert host_secret not in str(captured["prompt"])
    assert host_secret not in str(captured["mcp_env"])
    persisted = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in run.root.rglob("*")
        if path.is_file()
    )
    assert host_secret not in persisted


def test_supervisor_expected_session_fails_closed_when_persisted_session_is_missing(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        "missing-expected-session",
        repo_root=layout.project_root,
    ).ensure_dirs()

    with package_asset_lock(layout, 12) as asset_lease:
        with pytest.raises(SupervisorStateError, match="persisted agent session"):
            SiteAiAgentSupervisor(
                run=run,
                repo_root=layout.project_root,
                apex_domain_id=2,
                apex_hostname="example.test",
                authoring_mcp_env={
                    BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                    BROKER_TOKEN_ENV: "0" * 64,
                },
                authoring_handoff=asset_lease.authoring_handoff(),
                authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
                agent_turn=lambda **_kwargs: pytest.fail("turn must not run"),
                validate_target=lambda request: ResolvedTarget(
                    folder_key=f"package-{request.target_package_id}",
                    source_dir=None,
                    target_package_id=request.target_package_id,
                ),
                expected_session_id="thread-expected",
            )


def test_supervisor_resumed_turn_cannot_change_expected_session(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        "changed-expected-session",
        repo_root=layout.project_root,
    ).ensure_dirs()
    run.save_session("codex", "thread-expected")

    def turn(**kwargs: object) -> AgentTurnResult:
        assert kwargs["resume_session"] == "thread-expected"
        return AgentTurnResult(
            envelope=ControlEnvelope(
                action="finish",
                reason="done",
                payload_json="{}",
            ),
            session_id="thread-changed",
        )

    with package_asset_lock(layout, 12) as asset_lease:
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
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            agent_turn=turn,
            validate_target=lambda request: ResolvedTarget(
                folder_key=f"package-{request.target_package_id}",
                source_dir=None,
                target_package_id=request.target_package_id,
            ),
            expected_session_id="thread-expected",
        )
        supervisor.grant(FolderRequest(choice="create", target_package_id=12))
        with pytest.raises(SupervisorStateError, match="bound conversation session"):
            supervisor.build(
                prompt="repair",
                context={"validation_summary": {}},
                resume=True,
            )

    assert run.load_session("codex") == "thread-expected"
    assert supervisor.lease is not None
    assert supervisor.lease.state is LeaseState.REVOKED


def test_rejected_transport_prompt_and_error_text_are_not_persisted(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        "rejected-prompt",
        repo_root=layout.project_root,
    ).ensure_dirs()
    forbidden_literal = "host-only-boundary-marker"

    class RejectedPrompt(RuntimeError):
        def __init__(self) -> None:
            self.metrics = {
                "model_visible_leakage_audit": {
                    "passed": False,
                }
            }
            super().__init__(forbidden_literal)

    def turn(**_kwargs: object) -> AgentTurnResult:
        assert not any((run.root / "input").iterdir())
        raise RejectedPrompt

    with package_asset_lock(layout, 12) as asset_lease:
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
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            agent_turn=turn,
            validate_target=lambda request: ResolvedTarget(
                folder_key=f"package-{request.target_package_id}",
                source_dir=None,
                target_package_id=request.target_package_id,
            ),
            host_only_forbidden_values={
                "AICHIVER_DATABASE_URL": forbidden_literal,
            },
        )
        supervisor.grant(FolderRequest(choice="create", target_package_id=12))
        with pytest.raises(RejectedPrompt):
            supervisor.build(prompt=forbidden_literal)

    assert not any((run.root / "input").iterdir())
    persisted = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in run.root.rglob("*")
        if path.is_file()
    )
    assert forbidden_literal not in persisted


@pytest.mark.parametrize(
    ("accepted_runtime_keywords", "missing_runtime_keywords"),
    (
        ((), "mcp_runtime_root, mcp_runtime_sha256"),
        (("mcp_runtime_root",), "mcp_runtime_sha256"),
        (("mcp_runtime_sha256",), "mcp_runtime_root"),
    ),
)
def test_codex_supervisor_rejects_transport_missing_pinned_runtime_keywords(
    tmp_path: Path,
    accepted_runtime_keywords: tuple[str, ...],
    missing_runtime_keywords: str,
) -> None:
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        "missing-runtime-keyword",
        repo_root=layout.project_root,
    ).ensure_dirs()
    reference = tmp_path / "reference"
    reference.mkdir()

    class SignatureBoundTurn:
        __signature__ = inspect.Signature(
            parameters=(
                inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY)
                for name in (*accepted_runtime_keywords, "authoring_cgroup_root")
            )
        )

        def __init__(self) -> None:
            self.called = False

        def __call__(self, **_kwargs: object) -> AgentTurnResult:
            self.called = True
            pytest.fail("transport with an incomplete runtime signature must not run")

    turn = SignatureBoundTurn()
    with package_asset_lock(layout, 12) as asset_lease:
        supervisor = SiteAiAgentSupervisor(
            run=run,
            repo_root=layout.project_root,
            reference_root=reference,
            apex_domain_id=2,
            apex_hostname="example.test",
            authoring_mcp_env={
                BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                BROKER_TOKEN_ENV: "0" * 64,
            },
            authoring_handoff=asset_lease.authoring_handoff(),
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            agent_turn=turn,
            validate_target=lambda request: ResolvedTarget(
                folder_key=f"package-{request.target_package_id}",
                source_dir=None,
                target_package_id=request.target_package_id,
            ),
            mcp_runtime_sha256="a" * 64,
        )
        supervisor.grant(FolderRequest(choice="create", target_package_id=12))
        with pytest.raises(
            SupervisorStateError,
            match=(
                "Codex agent transport is missing required pinned MCP runtime "
                rf"keyword\(s\): {missing_runtime_keywords}"
            ),
        ):
            supervisor.build(prompt="author")

    assert turn.called is False


@pytest.mark.parametrize(
    ("context", "strict_validation", "draft_has_files"),
    (
        ({"validation_summary": {"issues": [{"path": "router.py"}]}}, True, True),
        ({"validation_summary": {}}, True, False),
        ({"review_instruction": "Check the recurring plan."}, False, True),
    ),
)
def test_supervisor_distinguishes_validation_from_human_review_revision(
    tmp_path: Path,
    context: dict[str, object],
    strict_validation: bool,
    draft_has_files: bool,
) -> None:
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        f"revision-{strict_validation}",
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

    with package_asset_lock(layout, 15) as asset_lease:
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
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            agent_turn=turn,
            validate_target=lambda request: ResolvedTarget(
                folder_key=f"package-{request.target_package_id}",
                source_dir=None,
                target_package_id=request.target_package_id,
            ),
        )
        lease = supervisor.grant(FolderRequest(choice="create", target_package_id=15))
        if draft_has_files:
            Path(lease.draft_root, "router.py").write_text(
                "def route(ctx, url):\n    return object()\n"
            )
        supervisor.build(prompt="author", context=context)

    sent = str(captured["prompt"])
    assert ("AUTONOMOUS VALIDATION REVISION" in sent) is strict_validation
    assert ("This draft already contains a candidate" in sent) is not strict_validation
    assert captured["validation_revision"] is strict_validation
    if strict_validation:
        assert "production-source snapshot is available" not in sent
        assert "revision capability exposes the draft tools" in sent
        assert "absolute paths and other authoring surfaces are unavailable" in sent
        assert "read one controlling Python symbol" not in sent
        assert "Do not reopen apex/routes" not in sent
    assert "Apps" not in sent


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
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            agent_turn=lambda **_kwargs: pytest.fail("turn must not run"),
            validate_target=lambda request: ResolvedTarget(
                folder_key=f"package-{request.target_package_id}",
                source_dir=None,
                target_package_id=request.target_package_id,
            ),
        )
        with pytest.raises(TargetValidationError, match="handoff package"):
            supervisor.grant(FolderRequest(choice="create", target_package_id=14))


@pytest.mark.parametrize(
    ("quality_failure", "leakage_failed", "expected_status", "expected_action"),
    (
        (False, False, "inconclusive", "provider_stall"),
        (True, False, "failed", "provider_stall"),
        (False, True, "failed", "model_visible_leakage"),
        (True, True, "failed", "model_visible_leakage"),
    ),
)
def test_supervisor_failure_classification_priorities(
    tmp_path: Path,
    quality_failure: bool,
    leakage_failed: bool,
    expected_status: str,
    expected_action: str,
) -> None:
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        "provider-stall",
        repo_root=layout.project_root,
    ).ensure_dirs()

    class ProviderStall(RuntimeError):
        def __init__(self) -> None:
            self.metrics = {
                "model_invoked": True,
                "timed_out": True,
                "inconclusive": True,
                "quality_failure": quality_failure,
                "provider_stall": True,
                "evaluation_classification": "inconclusive",
                "model_visible_leakage_audit": {
                    "passed": not leakage_failed,
                },
            }
            super().__init__("provider stalled")

    def turn(**_kwargs: object) -> AgentTurnResult:
        raise ProviderStall

    with package_asset_lock(layout, 12) as asset_lease:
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
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            agent_turn=turn,
            validate_target=lambda request: ResolvedTarget(
                folder_key=f"package-{request.target_package_id}",
                source_dir=None,
                target_package_id=request.target_package_id,
            ),
        )
        supervisor.grant(FolderRequest(choice="create", target_package_id=12))
        with pytest.raises(ProviderStall, match="provider stalled"):
            supervisor.build(prompt="author")

    metrics = supervisor.turn_metrics[-1]
    assert metrics["action"] == expected_action
    assert metrics["status"] == expected_status
    assert metrics["inconclusive"] is True
    assert metrics["quality_failure"] is quality_failure
    assert metrics["evaluation_classification"] == expected_status
    assert supervisor.lease is not None
    assert supervisor.lease.state is LeaseState.REVOKED
    assert run.latest_lease_event()["event"] == "turn_failed"
    assert run.latest_lease_event()["action"] == expected_action


def test_session_deadline_after_successful_validation_revokes_before_finish(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        "validation-deadline",
        repo_root=layout.project_root,
    ).ensure_dirs()
    now = [0.0]

    def turn(**_kwargs: object) -> AgentTurnResult:
        return AgentTurnResult(
            envelope=ControlEnvelope(
                action="finish",
                reason="done",
                payload_json="{}",
            ),
            session_id="session-1",
        )

    def validate(_lease, _envelope) -> dict[str, object]:
        now[0] = 2.0
        return {"status": "ok"}

    with package_asset_lock(layout, 12) as asset_lease:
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
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            agent_turn=turn,
            validate_target=lambda request: ResolvedTarget(
                folder_key=f"package-{request.target_package_id}",
                source_dir=None,
                target_package_id=request.target_package_id,
            ),
        )
        with pytest.raises(AutonomousSessionDeadlineExceeded):
            drive_autonomous_session(
                supervisor,
                prompt="author",
                target=FolderRequest(choice="create", target_package_id=12),
                validate_finish=validate,
                session_timeout_seconds=1.0,
                _clock=lambda: now[0],
            )

    assert supervisor.lease is not None
    assert supervisor.lease.state is LeaseState.REVOKED
    assert run.latest_lease_event()["event"] == ("autonomous_session_deadline_exceeded")
    assert supervisor.autonomous_session_budget["deadline_exceeded"] is True


def test_time_only_validation_revision_gets_a_fresh_turn_deadline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    layout = _layout(tmp_path)
    run = AgentRun(
        tmp_path / "runs",
        "time-only-validation-revision",
        repo_root=layout.project_root,
    ).ensure_dirs()
    now = [0.0]
    turn_deadlines: list[tuple[object, object]] = []
    validation_calls = 0

    def turn(**kwargs: object) -> AgentTurnResult:
        turn_deadlines.append((kwargs.get("timeout"), kwargs.get("deadline_monotonic")))
        return AgentTurnResult(
            envelope=ControlEnvelope(
                action="finish",
                reason="done",
                payload_json="{}",
            ),
            session_id="session-1",
        )

    def validate(_lease, _envelope) -> dict[str, object]:
        nonlocal validation_calls
        validation_calls += 1
        if validation_calls == 1:
            now[0] = 2.0
            raise ValueError("static validation requires another revision")
        return {"status": "ok"}

    with package_asset_lock(layout, 12) as asset_lease:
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
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            agent_turn=turn,
            validate_target=lambda request: ResolvedTarget(
                folder_key=f"package-{request.target_package_id}",
                source_dir=None,
                target_package_id=request.target_package_id,
            ),
        )
        outcome = drive_autonomous_session(
            supervisor,
            prompt="author",
            target=FolderRequest(choice="create", target_package_id=12),
            validate_finish=validate,
            session_timeout_seconds=1.0,
            _clock=lambda: now[0],
        )

    assert outcome.decision == "finished"
    assert turn_deadlines == [(1.0, 1.0), (1.0, 3.0)]
    assert (
        supervisor.autonomous_session_budget["validation_revision_gets_fresh_deadline"]
        is True
    )
    assert supervisor.autonomous_session_budget["deadline_scope"] == (
        "codex_agent_turn"
    )
    assert (
        supervisor.autonomous_session_budget["validation_uses_current_session"] is True
    )
    assert supervisor.autonomous_session_budget["logical_turn_count"] == 2
