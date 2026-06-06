from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from webarchiver.site_ai.agent_lease import (
    ControlEnvelope,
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
    ok = ControlEnvelope(phase="write", action="finish", reason="done")
    assert ok.action == "finish"


def test_folder_request_validates_choice_payload() -> None:
    with pytest.raises(ValidationError):
        FolderRequest(choice="existing")
    with pytest.raises(ValidationError):
        FolderRequest(choice="new")
    with pytest.raises(ValidationError):
        FolderRequest(choice="package")
    with pytest.raises(ValidationError):
        FolderRequest(choice="apex")
    assert FolderRequest(choice="existing", folder_id=5).folder_id == 5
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

    def __call__(self, *, phase, sandbox, cwd, resume_session, prompt, output_schema) -> AgentTurnResult:
        self.calls.append({"phase": phase, "sandbox": sandbox, "cwd": str(cwd), "resume": resume_session})
        return AgentTurnResult(envelope=self.envelopes.pop(0), session_id="sess-1")


def _existing_validator(request: FolderRequest) -> ResolvedTarget:
    return ResolvedTarget(folder_key=f"existing-{request.folder_id}", source_dir=None)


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
            ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", folder_id=123)),
            ControlEnvelope(phase="write", action="finish", reason="done", generated_spec_path="generated_spec.json"),
        ]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)

    envelope = sup.select(evidence={"urls": 3}, prompt="explore")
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
    agent = _FakeAgent([ControlEnvelope(phase="write", action="finish", reason="done")])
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
    envelope = ControlEnvelope(phase="select", action="request_folder", reason="x", folder=FolderRequest(choice="existing", folder_id=999))

    with pytest.raises(TargetValidationError):
        sup.grant(envelope)
    assert sup.lease is None
    assert not sup.run.draft_root("existing-999").exists()


def test_supervisor_discard_removes_draft(tmp_path) -> None:
    agent = _FakeAgent(
        [ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", folder_id=5))]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)
    lease = sup.grant(sup.select(evidence={}, prompt="explore"))
    assert sup.run.draft_root("existing-5").exists()

    sup.discard()
    assert lease.state is LeaseState.DISCARDED
    assert not sup.run.draft_root("existing-5").exists()


def test_supervisor_switch_revokes_old_and_grants_new(tmp_path) -> None:
    agent = _FakeAgent(
        [ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", folder_id=1))]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)
    first = sup.grant(sup.select(evidence={}, prompt="explore"))

    switch_envelope = ControlEnvelope(
        phase="write", action="request_switch", reason="wrong family", switch_target=FolderRequest(choice="existing", folder_id=2)
    )
    second = sup.switch(switch_envelope)

    assert first.state is LeaseState.REVOKED
    assert second.state is LeaseState.ACTIVE
    assert second.folder_key == "existing-2"


def test_supervisor_write_requires_active_lease(tmp_path) -> None:
    sup = _supervisor(tmp_path, _FakeAgent([]), _existing_validator)
    with pytest.raises(SupervisorStateError):
        sup.write(prompt="edit")


def test_drive_session_no_write(tmp_path) -> None:
    agent = _FakeAgent([ControlEnvelope(phase="select", action="no_write", reason="site needs no crawler")])
    sup = _supervisor(tmp_path, agent, _existing_validator)
    outcome = drive_agent_session(sup, evidence={}, select_prompt="explore", write_prompt="edit")
    assert outcome.decision == "no_write"
    assert outcome.lease is None


def test_drive_session_finishes_after_grant(tmp_path) -> None:
    agent = _FakeAgent(
        [
            ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="new", new_folder_name="example_com")),
            ControlEnvelope(phase="write", action="finish", reason="done", generated_spec_path="generated_spec.json"),
        ]
    )
    sup = _supervisor(tmp_path, agent, lambda req: ResolvedTarget(folder_key="new", source_dir=None))
    outcome = drive_agent_session(sup, evidence={}, select_prompt="explore", write_prompt="edit")
    assert outcome.decision == "finished"
    assert outcome.lease is not None and outcome.lease.state is LeaseState.FINISHED


def test_drive_session_handles_one_switch_then_finish(tmp_path) -> None:
    agent = _FakeAgent(
        [
            ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", folder_id=1)),
            ControlEnvelope(phase="write", action="request_switch", reason="wrong family", switch_target=FolderRequest(choice="existing", folder_id=2)),
            ControlEnvelope(phase="write", action="finish", reason="done"),
        ]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)
    outcome = drive_agent_session(sup, evidence={}, select_prompt="explore", write_prompt="edit")
    assert outcome.decision == "finished"
    assert outcome.lease.folder_key == "existing-2"


def test_drive_session_enforces_max_switches(tmp_path) -> None:
    switch = ControlEnvelope(phase="write", action="request_switch", reason="again", switch_target=FolderRequest(choice="existing", folder_id=2))
    agent = _FakeAgent(
        [
            ControlEnvelope(phase="select", action="request_folder", reason="pick", folder=FolderRequest(choice="existing", folder_id=1)),
            switch,
            switch,
        ]
    )
    sup = _supervisor(tmp_path, agent, _existing_validator)
    with pytest.raises(SupervisorStateError, match="max scope switches"):
        drive_agent_session(sup, evidence={}, select_prompt="explore", write_prompt="edit", max_switches=1)
