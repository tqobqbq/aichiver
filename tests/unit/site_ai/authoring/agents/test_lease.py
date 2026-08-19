from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.site_ai.authoring.agents.lease import (
    ControlEnvelope,
    FolderRequest,
    Lease,
    LeaseState,
    LeaseTransitionError,
    control_envelope_schema,
    parse_control_envelope_json,
)
from aichiver.site_ai.authoring.agents.run import AgentRun, AgentRunError
from aichiver.site_ai.authoring.agents.failures import SupervisorStateError
from aichiver.site_ai.authoring.agents.session_driver import drive_autonomous_session
from aichiver.site_ai.authoring.agents.supervisor import (
    AgentTurnResult,
    ResolvedTarget,
    SiteAiAgentSupervisor,
)
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.package.asset_lock import PackageAssetChildLease


class _TestAuthoringHandoff:
    def __init__(self, package_id: int) -> None:
        self.package_id = package_id

    def open(self) -> PackageAssetChildLease:
        raise AssertionError("provider test doubles must not spawn a real child")


def _lease() -> Lease:
    return Lease(
        lease_id="lease",
        run_id="run",
        apex_domain_id=1,
        apex_hostname="example.test",
        folder_key="new",
        draft_root="/draft",
        target_package_id=7,
    )


def _finish() -> ControlEnvelope:
    return ControlEnvelope(
        action="finish",
        reason="validated package",
        payload_json="{}",
    )


def _supervisor(
    tmp_path: Path,
    agent_turn,
    *,
    run_id: str = "run",
    source_dir: Path | None = None,
    reference_root: Path | None = None,
    model_workspace: Path | None = None,
    max_draft_bytes: int | None = 1024,
    target_package_id: int = 7,
) -> SiteAiAgentSupervisor:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    return SiteAiAgentSupervisor(
        run=AgentRun(tmp_path / "runs", run_id),
        repo_root=repo,
        reference_root=reference_root,
        apex_domain_id=7,
        apex_hostname="example.test",
        authoring_mcp_env={
            BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
            BROKER_TOKEN_ENV: "0" * 64,
        },
        authoring_handoff=_TestAuthoringHandoff(target_package_id),
        authoring_cgroup_root=tmp_path / "authoring-cgroup",
        agent_turn=agent_turn,
        model_workspace=model_workspace,
        validate_target=lambda request: ResolvedTarget(
            folder_key="target",
            source_dir=source_dir,
            target_package_id=request.target_package_id,
        ),
        max_draft_bytes=max_draft_bytes,
    )


def test_lease_follows_only_allowed_transitions() -> None:
    lease = _lease()
    assert lease.target_package_id == 7
    assert not hasattr(lease, "target_script_id")
    lease.transition(LeaseState.ACTIVE)
    assert lease.writable is True
    lease.transition(LeaseState.FINISHED)
    lease.transition(LeaseState.APPROVED)
    assert lease.is_terminal is True

    with pytest.raises(LeaseTransitionError):
        lease.transition(LeaseState.DISCARDED)


def test_lease_rejects_skipping_the_active_build() -> None:
    with pytest.raises(LeaseTransitionError):
        _lease().transition(LeaseState.APPROVED)


@pytest.mark.parametrize(
    "package_id",
    [0, True, 1.0, "1", SIGNED_INT32_MIN - 1, SIGNED_INT32_MAX + 1],
)
def test_lease_rejects_invalid_package_identity(package_id) -> None:
    with pytest.raises(ValueError, match="target_package_id"):
        Lease(
            lease_id="lease",
            run_id="run",
            apex_domain_id=1,
            apex_hostname="example.test",
            folder_key="target",
            draft_root="/draft",
            target_package_id=package_id,
        )


@pytest.mark.parametrize(
    "package_id",
    [SIGNED_INT32_MIN, -1, 1, SIGNED_INT32_MAX],
)
def test_lease_accepts_every_nondefault_signed_package_id(package_id: int) -> None:
    lease = Lease(
        lease_id="lease",
        run_id="run",
        apex_domain_id=1,
        apex_hostname="example.test",
        folder_key="target",
        draft_root="/draft",
        target_package_id=package_id,
    )

    assert lease.target_package_id == package_id


def test_control_envelope_accepts_only_strict_terminal_actions() -> None:
    envelope = _finish()
    assert envelope.action == "finish"
    assert envelope.payload_json == "{}"

    with pytest.raises(ValidationError):
        ControlEnvelope(
            action="finish", reason="legacy payload", payload_json='{"x":1}'
        )
    with pytest.raises(ValidationError):
        ControlEnvelope.model_validate(
            {
                "action": "request_folder",
                "reason": "legacy action",
                "payload_json": "{}",
            }
        )
    refusal = ControlEnvelope(
        action="refuse",
        reason="  no stable schema  ",
        payload_json="{}",
    )
    assert refusal.reason == "no stable schema"
    for action in ("finish", "refuse"):
        with pytest.raises(ValidationError, match="non-empty reason"):
            ControlEnvelope(action=action, reason="  ", payload_json="{}")
    with pytest.raises(ValidationError):
        ControlEnvelope(action="finish", reason="missing payload")
    with pytest.raises(ValidationError):
        ControlEnvelope(
            action="refuse",
            reason="no stable schema",
            payload_json="{}",
            artifacts={"legacy": True},
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"choice": "create"},
        {"choice": "create", "target_package_id": 0},
        {"choice": "reuse", "target_package_id": SIGNED_INT32_MIN - 1},
        {"choice": "reuse", "target_package_id": SIGNED_INT32_MAX + 1},
        {"choice": "repair", "target_package_id": True},
        {"choice": "repair", "target_package_id": "1"},
        {"choice": "existing", "target_package_id": 1},
        {"choice": "reuse", "target_package_id": 1, "script_id": 1},
    ],
)
def test_folder_request_rejects_invalid_package_target(payload) -> None:
    with pytest.raises(ValidationError):
        FolderRequest.model_validate(payload)


def test_folder_request_accepts_each_host_owned_target_kind() -> None:
    for choice in ("create", "reuse", "repair"):
        for package_id in (SIGNED_INT32_MIN, -1, 1, SIGNED_INT32_MAX):
            request = FolderRequest(choice=choice, target_package_id=package_id)
            assert request.target_package_id == package_id


def test_control_envelope_schema_is_compact_terminal_wire() -> None:
    schema = control_envelope_schema()
    assert set(schema["properties"]) == {"action", "reason", "payload_json"}
    assert schema["properties"]["action"]["enum"] == ["finish", "refuse"]
    assert schema["properties"]["reason"]["minLength"] == 1
    assert schema["properties"]["payload_json"]["enum"] == ["{}"]
    assert schema["required"] == ["action", "reason", "payload_json"]
    assert schema["additionalProperties"] is False
    encoded = json.dumps(schema, separators=(",", ":"))
    assert len(encoded) < 700
    assert "$defs" not in encoded
    assert "anyOf" not in encoded


def test_control_envelope_wire_round_trips_only_empty_payload() -> None:
    wire = {
        "action": "finish",
        "reason": "validated",
        "payload_json": "{}",
    }
    assert parse_control_envelope_json(json.dumps(wire)) == ControlEnvelope(
        action="finish",
        reason="validated",
        payload_json="{}",
    )

    for payload in (
        {**wire, "phase": "build"},
        {**wire, "payload_json": "{ }"},
        {**wire, "payload_json": '{"artifacts":{}}'},
        {"action": "finish", "reason": "missing payload"},
    ):
        with pytest.raises((ValueError, ValidationError)):
            parse_control_envelope_json(json.dumps(payload))


def test_control_envelope_refusal_wire_requires_reason_and_empty_payload() -> None:
    wire = {
        "action": "refuse",
        "reason": "representative pages have incompatible schemas",
        "payload_json": "{}",
    }

    assert parse_control_envelope_json(json.dumps(wire)) == ControlEnvelope(
        action="refuse",
        reason="representative pages have incompatible schemas",
        payload_json="{}",
    )
    with pytest.raises((ValueError, ValidationError), match="non-empty reason"):
        parse_control_envelope_json(json.dumps({**wire, "reason": "  "}))
    with pytest.raises(ValueError, match="exactly"):
        parse_control_envelope_json(
            json.dumps({**wire, "payload_json": '{"scripts":[]}'})
        )


def test_agent_run_round_trips_io_sessions_and_events(tmp_path: Path) -> None:
    run = AgentRun(tmp_path / "runs", "io").ensure_dirs()
    run.write_input("prompt.md", "build")
    run.write_output("final.json", json.dumps({"ok": True}))
    run.save_session("codex", "session-9")
    run.append_supervisor_event({"event": "turn"})

    assert json.loads(run.read_output("final.json") or "{}")["ok"] is True
    assert run.load_session("codex") == "session-9"
    assert run.supervisor_turn_count() == 1
    run.discard_session("codex")
    assert run.load_session("codex") is None


def test_create_draft_copies_source_and_discards_it(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.py").write_text("# source\n", encoding="utf-8")
    run = AgentRun(tmp_path / "runs", "copy").ensure_dirs()

    draft = run.create_draft("target", source_dir=source)

    assert (draft / "0.py").read_text(encoding="utf-8") == "# source\n"
    assert run.discard_draft("target") is True
    assert not draft.exists()


def test_draft_size_limit_is_hard(tmp_path: Path) -> None:
    run = AgentRun(tmp_path / "runs", "size").ensure_dirs()
    draft = run.create_draft("target")
    (draft / "large.bin").write_bytes(b"x" * 11)

    with pytest.raises(AgentRunError, match="exceeds size limit"):
        run.assert_draft_within_limit("target", 10)
    run.assert_draft_within_limit("target", 11)


def test_draft_root_and_source_copy_block_symlink_escape(tmp_path: Path) -> None:
    run = AgentRun(tmp_path / "runs", "symlink").ensure_dirs()
    outside = tmp_path / "outside"
    outside.mkdir()
    (run.root / "drafts" / "escaped").symlink_to(outside, target_is_directory=True)
    with pytest.raises(AgentRunError, match="escapes root"):
        run.draft_root("escaped")

    source = tmp_path / "source"
    source.mkdir()
    (source / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(AgentRunError, match="symlink"):
        run.create_draft("copied", source_dir=source)


def test_agent_run_rejects_run_root_inside_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(AgentRunError, match="must be outside"):
        AgentRun(repo / "runs", "run", repo_root=repo)


def test_supervisor_build_is_single_finish_only_turn(tmp_path: Path) -> None:
    calls: list[dict[str, object]] = []

    def agent_turn(**kwargs) -> AgentTurnResult:
        calls.append(kwargs)
        return AgentTurnResult(
            envelope=_finish(),
            session_id="session-1",
            metrics={"tool_call_count": 2},
        )

    supervisor = _supervisor(tmp_path, agent_turn)
    supervisor.grant(FolderRequest(choice="create", target_package_id=7))
    envelope = supervisor.build(
        prompt="build the package", context={"entry_urls": ["https://example.test/"]}
    )

    assert envelope.action == "finish"
    assert supervisor.run.load_session("codex") == "session-1"
    assert len(calls) == 1
    call = calls[0]
    assert call["phase"] == "build"
    assert call["sandbox"] == "read-only"
    assert call["resume_session"] is None
    assert call["add_dirs"] is None
    assert call["output_schema"] == control_envelope_schema()
    assert call["mcp_env"][BROKER_SOCKET_ENV] == "/tmp/site-ai-broker.sock"
    assert call["mcp_env"][BROKER_TOKEN_ENV] == "0" * 64
    assert "AICHIVER_SITE_AI_MCP_PACKAGE_PATH" not in call["mcp_env"]
    assert "AUTONOMOUS WORKSPACE" in call["prompt"]
    assert "CODE-SUPPLIED TARGET DATA" not in call["prompt"]
    assert "Apex=" not in call["prompt"]
    assert supervisor.turn_metrics[0]["phase"] == "build"

    assert supervisor.finish().state is LeaseState.FINISHED
    assert supervisor.approve().state is LeaseState.APPROVED


def test_supervisor_keeps_cli_workspace_separate_from_mcp_draft(
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []
    workspace = tmp_path / "anonymous-cli" / "workspace"
    workspace.mkdir(parents=True)

    def agent_turn(**kwargs) -> AgentTurnResult:
        calls.append(kwargs)
        return AgentTurnResult(envelope=_finish(), session_id="session-1")

    supervisor = _supervisor(
        tmp_path,
        agent_turn,
        run_id="separate-workspace",
        model_workspace=workspace,
    )
    lease = supervisor.grant(FolderRequest(choice="create", target_package_id=7))
    supervisor.build(
        prompt="TARGET CONTEXT: one authoritative copy",
        context={"entry_urls": ["https://example.test/"]},
    )

    [call] = calls
    assert Path(call["cwd"]) == workspace.resolve()
    assert call["mcp_env"][BROKER_SOCKET_ENV] == "/tmp/site-ai-broker.sock"
    assert call["mcp_env"][BROKER_TOKEN_ENV] == "0" * 64
    assert "AICHIVER_SITE_AI_MCP_PACKAGE_PATH" not in call["mcp_env"]
    assert Path(call["cwd"]) != Path(lease.draft_root)
    assert list(workspace.iterdir()) == []
    assert str(call["prompt"]).count("TARGET CONTEXT") == 1


@pytest.mark.parametrize(
    ("provider_metrics", "expected_action", "model_invoked"),
    [
        (
            {
                "model_invoked": True,
                "timed_out": True,
                "model_visible_leakage_audit": {"passed": False},
            },
            "model_visible_leakage",
            True,
        ),
        ({"model_invoked": True, "timed_out": True}, "timeout", True),
        ({"model_invoked": True, "is_error": True}, "transport_error", True),
        ({}, "transport_error", False),
    ],
)
def test_supervisor_records_failed_provider_turns(
    tmp_path: Path,
    provider_metrics: dict[str, object],
    expected_action: str,
    model_invoked: bool,
) -> None:
    class ProviderError(RuntimeError):
        def __init__(self) -> None:
            self.metrics = provider_metrics
            super().__init__("safe provider failure")

    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: (_ for _ in ()).throw(ProviderError()),
    )
    supervisor.grant(FolderRequest(choice="create", target_package_id=7))

    with pytest.raises(ProviderError):
        supervisor.build(prompt="build")

    assert len(supervisor.turn_metrics) == 1
    turn = supervisor.turn_metrics[0]
    assert turn["action"] == expected_action
    assert turn["status"] == "failed"
    assert turn["model_invoked"] is model_invoked
    assert turn["error_kind"] == "ProviderError"


def test_supervisor_resume_uses_persisted_session_and_existing_lease(
    tmp_path: Path,
) -> None:
    first_calls: list[dict[str, object]] = []

    def first_turn(**kwargs) -> AgentTurnResult:
        first_calls.append(kwargs)
        return AgentTurnResult(envelope=_finish(), session_id="persisted")

    first = _supervisor(
        tmp_path,
        first_turn,
        run_id="resume",
        target_package_id=-7,
    )
    first.grant(FolderRequest(choice="create", target_package_id=-7))
    first.build(prompt="initial")

    resumed_calls: list[dict[str, object]] = []

    def resumed_turn(**kwargs) -> AgentTurnResult:
        resumed_calls.append(kwargs)
        return AgentTurnResult(envelope=_finish(), session_id="persisted")

    restored = _supervisor(
        tmp_path,
        resumed_turn,
        run_id="resume",
        target_package_id=-7,
    )
    assert restored.lease is not None
    assert restored.lease.state is LeaseState.ACTIVE
    assert restored.lease.target_package_id == -7
    restored.build(prompt="fix validation", resume=True)

    assert resumed_calls[0]["resume_session"] == "persisted"
    assert "AUTONOMOUS CONTINUATION" in resumed_calls[0]["prompt"]
    assert "CODE-SUPPLIED TARGET DATA" not in resumed_calls[0]["prompt"]


def test_supervisor_resume_requires_a_persisted_session(tmp_path: Path) -> None:
    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: AgentTurnResult(envelope=_finish()),
    )
    supervisor.grant(FolderRequest(choice="create", target_package_id=7))

    with pytest.raises(SupervisorStateError, match="persisted agent session"):
        supervisor.build(prompt="resume", resume=True)


def test_supervisor_grant_rejects_a_missing_draft_source(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: AgentTurnResult(envelope=_finish()),
        source_dir=missing,
        target_package_id=3,
    )

    with pytest.raises(AgentRunError, match="source is not a directory"):
        supervisor.grant(FolderRequest(choice="reuse", target_package_id=3))


def test_supervisor_grant_removes_a_draft_that_exceeds_its_limit(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "large.bin").write_bytes(b"x" * 11)
    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: AgentTurnResult(envelope=_finish()),
        source_dir=source,
        max_draft_bytes=10,
        target_package_id=3,
    )

    with pytest.raises(AgentRunError, match="exceeds size limit"):
        supervisor.grant(FolderRequest(choice="reuse", target_package_id=3))

    assert not supervisor.run.draft_root("target").exists()


def test_supervisor_discard_removes_draft(tmp_path: Path) -> None:
    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: AgentTurnResult(envelope=_finish()),
    )
    lease = supervisor.grant(FolderRequest(choice="create", target_package_id=7))
    draft = Path(lease.draft_root)

    assert supervisor.discard().state is LeaseState.DISCARDED
    assert not draft.exists()


def test_supervisor_rejects_run_root_inside_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    run = AgentRun(repo, "nested")

    with pytest.raises(SupervisorStateError, match="outside repository"):
        SiteAiAgentSupervisor(
            run=run,
            repo_root=repo,
            apex_domain_id=7,
            apex_hostname="example.test",
            authoring_mcp_env={
                BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                BROKER_TOKEN_ENV: "0" * 64,
            },
            authoring_handoff=_TestAuthoringHandoff(3),
            authoring_cgroup_root=tmp_path / "authoring-cgroup",
            agent_turn=lambda **_kwargs: AgentTurnResult(envelope=_finish()),
            validate_target=lambda _request: ResolvedTarget("target", None, 3),
        )


def test_supervisor_mcp_env_exposes_only_the_broker_capability(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("AICHIVER_DATABASE_URL", "sqlite+pysqlite:///test.sqlite3")
    monkeypatch.setenv("AICHIVER_PROXY_POOL_ENABLED", "true")
    monkeypatch.setenv("AICHIVER_PROXY_COOLDOWN_SECONDS", "5.0")
    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: AgentTurnResult(envelope=_finish()),
    )
    supervisor.grant(FolderRequest(choice="create", target_package_id=7))

    env = supervisor._mcp_env()

    assert env[BROKER_SOCKET_ENV] == "/tmp/site-ai-broker.sock"
    assert env[BROKER_TOKEN_ENV] == "0" * 64
    assert set(env) == {BROKER_SOCKET_ENV, BROKER_TOKEN_ENV}
    assert "AICHIVER_DATABASE_URL" not in env
    assert "AICHIVER_PROXY_POOL_ENABLED" not in env
    assert "AICHIVER_PROXY_COOLDOWN_SECONDS" not in env
    assert "AICHIVER_SITE_AI_MCP_REFERENCE_ROOT" not in env


def test_supervisor_build_rejects_symlink_created_by_agent(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()

    def agent_turn(**kwargs) -> AgentTurnResult:
        Path(kwargs["cwd"], "escape").symlink_to(outside, target_is_directory=True)
        return AgentTurnResult(envelope=_finish(), session_id="session")

    supervisor = _supervisor(tmp_path, agent_turn)
    supervisor.grant(FolderRequest(choice="create", target_package_id=7))

    with pytest.raises(AgentRunError, match="symlink"):
        supervisor.build(prompt="build")


def test_supervisor_build_requires_an_active_lease(tmp_path: Path) -> None:
    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: AgentTurnResult(envelope=_finish()),
    )
    with pytest.raises(SupervisorStateError, match="active lease"):
        supervisor.build(prompt="build")


def test_validation_retries_have_no_host_attempt_cap(tmp_path: Path) -> None:
    turns = 0
    prompts: list[str] = []

    def agent_turn(**kwargs) -> AgentTurnResult:
        nonlocal turns
        turns += 1
        prompts.append(str(kwargs["prompt"]))
        action = "refuse" if turns == 6 else "finish"
        return AgentTurnResult(
            envelope=ControlEnvelope(
                action=action,
                reason="stop now" if action == "refuse" else "candidate ready",
                payload_json="{}",
            ),
            session_id="persisted",
        )

    supervisor = _supervisor(tmp_path, agent_turn, target_package_id=3)

    def reject_candidate(_lease, _envelope):
        raise ValueError("still invalid")

    outcome = drive_autonomous_session(
        supervisor,
        prompt="author candidate",
        target=FolderRequest(choice="create", target_package_id=3),
        validate_finish=reject_candidate,
    )

    assert turns == 6
    assert outcome.decision == "refused"
    assert not Path(outcome.lease.draft_root).exists()
    retry = prompts[1]
    assert "Frame read:" in retry
    assert '"line":40,"context_lines":20' in retry
    assert "Direct controlling Python definition:" in retry
    assert '"symbol":"target_function","context_lines":40' in retry
    assert "Use the host-owned stage to choose the initial area" in retry
    assert "smallest justified patch_draft_files CAS" in retry
    assert "then validate_candidate({})" in retry
    assert "Do not reopen apex/routes, notes/knowledge, guides/reference" in retry
    assert (
        "current code cannot prove a required parse/type/cardinality/identity shape"
        in retry
    )
    assert "Trace candidate-owned state and provenance locally" in retry
    assert "early-return past" in retry
    for removed_attempt_cap in (
        "Read each distinct implicated frame path once",
        "one extra same-path centered reread",
        "immediately with no intervening tool",
        "up to three",
        "once only",
    ):
        assert removed_attempt_cap not in retry
