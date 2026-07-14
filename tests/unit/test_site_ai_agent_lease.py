from __future__ import annotations

import json

import pytest
from pydantic import ValidationError
from unittest.mock import MagicMock

from webarchiver.site_ai.agent_lease import (
    ControlEnvelope,
    FinishArtifacts,
    FolderRequest,
    Lease,
    LeaseState,
    LeaseTransitionError,
    control_envelope_schema,
)
from webarchiver.site_ai.agent_run import AgentRun, AgentRunError
from webarchiver.site_ai.agent_supervisor import (
    AgentTurnResult,
    ResolvedTarget,
    SiteAiAgentSupervisor,
    SupervisorStateError,
    TargetValidationError,
    drive_agent_session,
)
from webarchiver.site_ai.agent_targets import build_db_target_validator

_ARTIFACTS = FinishArtifacts(scripts=["0.py"], codecs=["0.codec.html"], router="router.py")


# -- lease state machine -----------------------------------------------------------
def test_lease_follows_allowed_transitions() -> None:
    lease = Lease(lease_id="a", run_id="r", apex_domain_id=1, apex_hostname="h", folder_key="new", draft_root="/x")
    assert lease.state is LeaseState.REQUESTED
    lease.transition(LeaseState.ACTIVE)
    assert lease.writable is True
    lease.transition(LeaseState.FINISHED)
    lease.transition(LeaseState.APPROVED)
    assert lease.is_terminal is True


def test_lease_rejects_illegal_transition() -> None:
    lease = Lease(lease_id="a", run_id="r", apex_domain_id=1, apex_hostname="h", folder_key="new", draft_root="/x")
    with pytest.raises(LeaseTransitionError):
        lease.transition(LeaseState.APPROVED)


# -- control envelope --------------------------------------------------------------
def test_control_envelope_requires_payload_for_action() -> None:
    with pytest.raises(ValidationError):
        ControlEnvelope(phase="select", action="request_folder", reason="x")
    with pytest.raises(ValidationError):
        ControlEnvelope(phase="write", action="request_switch", reason="x")
    with pytest.raises(ValidationError):
        ControlEnvelope(phase="write", action="finish", reason="x")  # finish requires artifacts
    ok = ControlEnvelope(phase="write", action="finish", reason="done", artifacts=_ARTIFACTS)
    assert ok.action == "finish"


def test_finish_artifacts_accepts_non_negative_supersedes_mapping() -> None:
    artifacts = FinishArtifacts(
        scripts=["1.py"],
        codecs=["1.codec.html"],
        router="router.py",
        supersedes={"1.py": 0},
    )
    assert artifacts.supersedes == {"1.py": 0}
    with pytest.raises(ValidationError):
        FinishArtifacts(scripts=["1.py"], codecs=["1.codec.html"], router="router.py", supersedes={"1.py": -1})


def test_finish_artifacts_validates_declared_plans() -> None:
    artifacts = FinishArtifacts(
        scripts=["1.py"],
        codecs=["1.codec.html"],
        router="router.py",
        plans={"plans.py:full": None, "plans.py:incremental": 86400},
    )
    assert artifacts.plans == {"plans.py:full": None, "plans.py:incremental": 86400}
    with pytest.raises(ValidationError):
        FinishArtifacts(scripts=["1.py"], codecs=["1.codec.html"], router="router.py", plans={"not-an-entry": 60})
    with pytest.raises(ValidationError):
        FinishArtifacts(scripts=["1.py"], codecs=["1.codec.html"], router="router.py", plans={"plans.py:full": 0})


def test_folder_request_validates_choice_payload() -> None:
    with pytest.raises(ValidationError):
        FolderRequest(choice="existing")
    with pytest.raises(ValidationError):
        FolderRequest(choice="new")
    with pytest.raises(ValidationError):
        FolderRequest(choice="package")
    with pytest.raises(ValidationError):
        FolderRequest(choice="apex")
    assert FolderRequest(choice="existing", script_id=5).script_id == 5
    assert FolderRequest(choice="package", package_id=7).package_id == 7
    assert FolderRequest(choice="apex", apex_domain_id=9).apex_domain_id == 9


def test_control_envelope_schema_is_json_schema() -> None:
    schema = control_envelope_schema()
    assert schema["type"] == "object"
    assert "action" in schema["properties"]


# -- run directory + draft guard ---------------------------------------------------
def test_agent_run_round_trips_inputs_outputs_and_sessions(tmp_path) -> None:
    run = AgentRun(tmp_path, "wa-run-1").ensure_dirs()
    run.write_input("prompt.md", "explore")
    run.write_output("final.json", json.dumps({"ok": True}))
    run.save_session("codex", "sess-9")
    assert json.loads(run.read_output("final.json"))["ok"] is True
    assert run.load_session("codex") == "sess-9"
    assert run.load_session("claude") is None


def test_create_draft_copies_source_and_discards(tmp_path) -> None:
    source = tmp_path / "scripts" / "123"
    source.mkdir(parents=True)
    (source / "crawler.py").write_text("print('x')", encoding="utf-8")
    run = AgentRun(tmp_path / "runs", "r3").ensure_dirs()

    draft = run.create_draft("existing-123", source_dir=source)
    assert (draft / "crawler.py").read_text(encoding="utf-8") == "print('x')"
    assert run.discard_draft("existing-123") is True
    assert run.discard_draft("existing-123") is False


def test_folder_lock_is_cross_run_and_owner_checked(tmp_path) -> None:
    first = AgentRun(tmp_path / "runs", "r1").ensure_dirs()
    second = AgentRun(tmp_path / "runs", "r2").ensure_dirs()
    first.acquire_folder_lock("existing-5", lease_id="lease-1")

    with pytest.raises(AgentRunError, match="already locked"):
        second.acquire_folder_lock("existing-5", lease_id="lease-2")
    assert second.release_folder_lock("existing-5", lease_id="lease-2") is False
    assert first.release_folder_lock("existing-5", lease_id="lease-1") is True
    second.acquire_folder_lock("existing-5", lease_id="lease-2")


def test_draft_size_limit_fails_closed(tmp_path) -> None:
    run = AgentRun(tmp_path, "r-size").ensure_dirs()
    draft = run.create_draft("new")
    (draft / "big.txt").write_text("abcd", encoding="utf-8")

    with pytest.raises(AgentRunError, match="exceeds size limit"):
        run.assert_draft_within_limit("new", 3)


def test_draft_root_blocks_symlink_escape(tmp_path) -> None:
    run = AgentRun(tmp_path, "r4")
    with pytest.raises(AgentRunError):
        run.draft_root("../escape")


def test_agent_run_rejects_repo_inside_run_root(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(AgentRunError, match="outside repository root"):
        AgentRun(repo / ".artifacts" / "site-ai" / "runs", "r5", repo_root=repo)


def test_agent_run_rejects_symlink_inside_draft(tmp_path) -> None:
    run = AgentRun(tmp_path, "r6").ensure_dirs()
    draft = run.create_draft("new")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (draft / "link.txt").symlink_to(outside)

    with pytest.raises(AgentRunError, match="symlink"):
        run.assert_draft_within_limit("new", None)


# -- supervisor orchestration ------------------------------------------------------
class _FakeAgent:
    def __init__(self, envelopes: list[ControlEnvelope]) -> None:
        self.envelopes = list(envelopes)
        self.calls: list[dict[str, object]] = []

    def __call__(self, *, phase, sandbox, cwd, resume_session, prompt, output_schema, add_dirs=None, mcp_env=None) -> AgentTurnResult:
        self.calls.append(
            {"phase": phase, "sandbox": sandbox, "cwd": str(cwd), "resume": resume_session, "prompt": prompt, "add_dirs": add_dirs}
        )
        return AgentTurnResult(envelope=self.envelopes.pop(0), session_id="sess-1")


def _existing_validator(request: FolderRequest) -> ResolvedTarget:
    return ResolvedTarget(folder_key=f"existing-{request.script_id}", source_dir=None, target_script_id=request.script_id)


def _supervisor(tmp_path, agent, validator) -> SiteAiAgentSupervisor:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    return SiteAiAgentSupervisor(
        run=AgentRun(tmp_path / "runs", "wa-siteai-run"),
        repo_root=repo,
        apex_domain_id=7,
        apex_hostname="example.com",
        agent_turn=agent,
        validate_target=validator,
    )


def test_supervisor_select_grant_write_finish_approve(tmp_path) -> None:
    agent = _FakeAgent(
        [
            ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", script_id=123)),
            ControlEnvelope(phase="write", action="finish", reason="done", artifacts=_ARTIFACTS),
        ]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)

    envelope = sup.select(prompt="explore")
    assert envelope.action == "request_folder"
    assert agent.calls[0]["sandbox"] == "read-only"

    lease = sup.grant(envelope)
    assert lease.state is LeaseState.ACTIVE
    assert sup.run.draft_root("existing-123").exists()

    write_envelope = sup.write(prompt="edit the draft")
    assert write_envelope.action == "finish"
    assert agent.calls[1]["sandbox"] == "workspace-write"
    assert agent.calls[1]["cwd"] == str(sup.run.draft_root("existing-123"))
    assert agent.calls[1]["resume"] == "sess-1"

    sup.finish()
    sup.approve()
    assert lease.state is LeaseState.APPROVED
    assert sup.run.acquire_folder_lock("existing-123", lease_id="after-approve")
    audit = (sup.run.root / "audit" / "leases.jsonl").read_text(encoding="utf-8")
    assert "grant" in audit and "approve" in audit


def test_supervisor_rejects_run_root_inside_repo(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(SupervisorStateError, match="outside repository root"):
        SiteAiAgentSupervisor(
            run=AgentRun(repo / ".artifacts" / "site-ai" / "runs", "wa-siteai-run"),
            repo_root=repo,
            apex_domain_id=7,
            apex_hostname="example.com",
            agent_turn=_FakeAgent([]),
            validate_target=_existing_validator,
        )


def test_supervisor_restores_session_from_run_dir(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    run = AgentRun(tmp_path / "runs", "wa-siteai-run").ensure_dirs()
    run.save_session("codex", "persisted-session")
    draft = run.create_draft("new")
    run.append_audit({"event": "grant", "lease_id": "lease", "folder_key": "new", "state": "active"})
    agent = _FakeAgent([ControlEnvelope(phase="write", action="finish", reason="done", artifacts=_ARTIFACTS)])
    sup = SiteAiAgentSupervisor(
        run=run,
        repo_root=repo,
        apex_domain_id=7,
        apex_hostname="example.com",
        agent_turn=agent,
        validate_target=_existing_validator,
    )

    sup.write(prompt="resume")

    assert sup.lease is not None and sup.lease.draft_root == str(draft)
    assert agent.calls[0]["resume"] == "persisted-session"


def test_supervisor_grant_is_fail_closed(tmp_path) -> None:
    def _reject(_request: FolderRequest) -> ResolvedTarget:
        raise TargetValidationError("folder not owned by this apex")

    agent = _FakeAgent([])
    sup = _supervisor(tmp_path, agent, _reject)
    envelope = ControlEnvelope(phase="select", action="request_folder", reason="x", folder=FolderRequest(choice="existing", script_id=999))

    with pytest.raises(TargetValidationError):
        sup.grant(envelope)
    assert sup.lease is None
    assert not sup.run.draft_root("existing-999").exists()


def test_supervisor_discard_removes_draft(tmp_path) -> None:
    agent = _FakeAgent(
        [ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", script_id=5))]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)
    lease = sup.grant(sup.select(prompt="explore"))
    assert sup.run.draft_root("existing-5").exists()

    sup.discard()
    assert lease.state is LeaseState.DISCARDED
    assert not sup.run.draft_root("existing-5").exists()


def test_supervisor_switch_revokes_old_and_grants_new(tmp_path) -> None:
    agent = _FakeAgent(
        [ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", script_id=1))]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)
    first = sup.grant(sup.select(prompt="explore"))

    switch_envelope = ControlEnvelope(
        phase="write", action="request_switch", reason="wrong family", switch_target=FolderRequest(choice="existing", script_id=2)
    )
    second = sup.switch(switch_envelope)

    assert first.state is LeaseState.REVOKED
    assert second.state is LeaseState.ACTIVE
    assert second.folder_key == "existing-2"


def test_supervisor_finish_releases_folder_lock(tmp_path) -> None:
    agent = _FakeAgent(
        [
            ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", script_id=123)),
            ControlEnvelope(phase="write", action="finish", reason="done", artifacts=_ARTIFACTS),
        ]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)
    sup.grant(sup.select(prompt="explore"))
    sup.write(prompt="edit")
    lease = sup.finish()

    assert lease.state is LeaseState.FINISHED
    assert lease.created_at is not None
    # The folder lock is released at finish; the awaiting-review window is guarded by the DB pending-package check.
    assert sup.run.acquire_folder_lock("existing-123", lease_id="after-finish")


def test_supervisor_switch_discards_old_draft_and_resets_session(tmp_path) -> None:
    agent = _FakeAgent(
        [ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", script_id=1))]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)
    first = sup.grant(sup.select(prompt="explore"))
    sup._session_id = "sess-old"
    assert sup.run.draft_root("existing-1").exists()

    second = sup.switch(
        ControlEnvelope(
            phase="write", action="request_switch", reason="x", switch_target=FolderRequest(choice="existing", script_id=2)
        )
    )

    assert first.state is LeaseState.REVOKED
    assert first.revoked_at is not None
    assert not sup.run.draft_root("existing-1").exists()  # abandoned draft discarded, no leak
    assert sup._session_id is None  # fresh restart for the new scope
    assert second.folder_key == "existing-2"


def test_drive_session_writes_timestamped_audit_and_run_outputs(tmp_path) -> None:
    agent = _FakeAgent(
        [
            ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", script_id=7)),
            ControlEnvelope(phase="write", action="finish", reason="done", artifacts=_ARTIFACTS),
        ]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)

    outcome = drive_agent_session(sup, select_prompt="explore", write_prompt="edit")

    assert outcome.decision == "finished"
    lease_events = [json.loads(line) for line in (sup.run.root / "audit" / "leases.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert {e["event"] for e in lease_events} >= {"grant", "finish"}
    assert all("ts" in e and "run_id" in e for e in lease_events)
    turns = [json.loads(line) for line in (sup.run.root / "audit" / "supervisor_events.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len([e for e in turns if e.get("event") == "turn"]) >= 2  # select + write
    decision = json.loads(sup.run.read_output("decision.json"))
    assert decision["action"] == "finish"
    final = json.loads(sup.run.read_output("final.json"))
    assert final["decision"] == "finished"
    assert final["lease"]["folder_key"] == "existing-7"
    assert final["lease"]["created_at"]


def test_supervisor_write_requires_active_lease(tmp_path) -> None:
    sup = _supervisor(tmp_path, _FakeAgent([]), _existing_validator)
    with pytest.raises(SupervisorStateError):
        sup.write(prompt="edit")


def test_drive_session_no_write(tmp_path) -> None:
    agent = _FakeAgent([ControlEnvelope(phase="select", action="no_write", reason="site needs no crawler")])
    sup = _supervisor(tmp_path, agent, _existing_validator)
    outcome = drive_agent_session(sup, select_prompt="explore", write_prompt="edit")
    assert outcome.decision == "no_write"
    assert outcome.lease is None


def test_drive_session_finishes_after_grant(tmp_path) -> None:
    agent = _FakeAgent(
        [
            ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="new", new_folder_name="example_com")),
            ControlEnvelope(phase="write", action="finish", reason="done", artifacts=_ARTIFACTS),
        ]
    )
    sup = _supervisor(tmp_path, agent, lambda req: ResolvedTarget(folder_key="new", source_dir=None))
    outcome = drive_agent_session(sup, select_prompt="explore", write_prompt="edit")
    assert outcome.decision == "finished"
    assert outcome.lease is not None and outcome.lease.state is LeaseState.FINISHED


def test_drive_session_handles_one_switch_then_finish(tmp_path) -> None:
    agent = _FakeAgent(
        [
            ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", script_id=1)),
            ControlEnvelope(phase="write", action="request_switch", reason="wrong family", switch_target=FolderRequest(choice="existing", script_id=2)),
            ControlEnvelope(phase="write", action="finish", reason="done", artifacts=_ARTIFACTS),
        ]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)
    outcome = drive_agent_session(sup, select_prompt="explore", write_prompt="edit")
    assert outcome.decision == "finished"
    assert outcome.lease.folder_key == "existing-2"


def test_drive_session_enforces_max_switches(tmp_path) -> None:
    switch = ControlEnvelope(phase="write", action="request_switch", reason="again", switch_target=FolderRequest(choice="existing", script_id=2))
    agent = _FakeAgent(
        [
            ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", script_id=1)),
            switch,
            switch,
        ]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)
    with pytest.raises(SupervisorStateError, match="max scope switches"):
        drive_agent_session(sup, select_prompt="explore", write_prompt="edit", max_switches=1)


# -- WS4: re-pick loop + quota + live lock validation ------------------------------
def test_active_folder_locks_lists_locked_keys(tmp_path) -> None:
    run = AgentRun(tmp_path / "runs", "r-locks").ensure_dirs()
    run.acquire_folder_lock("existing-9", lease_id="l1")
    run.acquire_folder_lock("new", lease_id="l2")
    assert run.active_folder_locks() == frozenset({"existing-9", "new"})


def test_validator_rejects_folder_locked_by_another_run() -> None:
    validator = build_db_target_validator(
        MagicMock(), apex_domain_id=1, script_root="/x", locked_folder_keys=frozenset({"script-5"})
    )
    with pytest.raises(TargetValidationError, match="locked by another run"):
        validator(FolderRequest(choice="existing", script_id=5))


def test_validator_quota_rejects_when_at_capacity() -> None:
    validator = build_db_target_validator(
        MagicMock(), apex_domain_id=1, script_root="/x", locked_folder_keys=frozenset({"a", "b"}), quota=2
    )
    with pytest.raises(TargetValidationError, match="quota exhausted"):
        validator(FolderRequest(choice="new", new_folder_name="n"))


def test_drive_session_repicks_after_refused_folder(tmp_path) -> None:
    def validator(request: FolderRequest) -> ResolvedTarget:
        if request.script_id == 1:
            raise TargetValidationError("folder 1 is not owned by this apex")
        return ResolvedTarget(folder_key=f"existing-{request.script_id}", source_dir=None, target_script_id=request.script_id)

    agent = _FakeAgent(
        [
            ControlEnvelope(phase="select", action="request_folder", reason="first", folder=FolderRequest(choice="existing", script_id=1)),
            ControlEnvelope(phase="select", action="request_folder", reason="second", folder=FolderRequest(choice="existing", script_id=2)),
            ControlEnvelope(phase="write", action="finish", reason="done", artifacts=_ARTIFACTS),
        ]
    )
    sup = _supervisor(tmp_path, agent, validator)

    outcome = drive_agent_session(sup, select_prompt="explore", write_prompt="edit", max_repicks=2)

    assert outcome.decision == "finished"
    assert sup.lease is not None and sup.lease.folder_key == "existing-2"
    # The re-pick select carried the refusal reason back to the agent.
    assert any("REFUSED" in str(call["prompt"]) for call in agent.calls)


def test_drive_session_fails_after_exhausting_repicks(tmp_path) -> None:
    def validator(_request: FolderRequest) -> ResolvedTarget:
        raise TargetValidationError("always refused")

    agent = _FakeAgent(
        [
            ControlEnvelope(phase="select", action="request_folder", reason=str(i), folder=FolderRequest(choice="existing", script_id=i))
            for i in (1, 2, 3)
        ]
    )
    sup = _supervisor(tmp_path, agent, validator)

    with pytest.raises(TargetValidationError, match="always refused"):
        drive_agent_session(sup, select_prompt="explore", write_prompt="edit", max_repicks=2)


# -- WS5: resume handoff + evidence reachability -----------------------------------
def test_select_gives_apex_and_mcp_and_write_carries_handoff(tmp_path) -> None:
    agent = _FakeAgent(
        [
            ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", script_id=5)),
            ControlEnvelope(phase="write", action="finish", reason="done", artifacts=_ARTIFACTS),
        ]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)
    sup.grant(sup.select(prompt="explore"))
    sup.write(prompt="author the spec")

    select_call, write_call = agent.calls[0], agent.calls[1]
    # select: apex identity + MCP-tool guidance replace the old pre-baked evidence file (none written).
    assert "apex_id=7" in str(select_call["prompt"])
    assert "list_tools" in str(select_call["prompt"])
    assert not select_call["add_dirs"]  # no evidence dir is granted any more
    # write: NO add_dirs — under workspace-write/acceptEdits an --add-dir is writable, which must
    # never widen the agent's scope beyond its draft.
    assert not write_call["add_dirs"]
    # write: the handoff names the (only) writable draft scope + the lease
    assert "HANDOFF" in str(write_call["prompt"])
    assert str(sup.run.draft_root("existing-5")) in str(write_call["prompt"])
    assert "folder_key=existing-5" in str(write_call["prompt"])


def test_validator_quota_reads_live_locks() -> None:
    live: set[str] = {"a"}
    validator = build_db_target_validator(
        MagicMock(), apex_domain_id=1, script_root="/x", locked_keys_provider=lambda: frozenset(live), quota=2
    )
    # Under quota -> granted.
    assert validator(FolderRequest(choice="new", new_folder_name="n")).folder_key == "new"
    # A concurrently-acquired lock pushes us to the cap; the live read (not a stale snapshot) sees it.
    live.add("b")
    with pytest.raises(TargetValidationError, match="quota exhausted"):
        validator(FolderRequest(choice="new", new_folder_name="n"))
