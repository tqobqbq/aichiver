from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from aichiver.authoring.generation.capabilities import DirectAuthoringCapabilities
from aichiver.authoring.generation.terminal import control_envelope_schema, discovery_envelope_schema
from aichiver.authoring.generation.target_catalog import TargetCatalogSnapshot
from aichiver.authoring.llm import LLMConfig, LLMError, LLMResult, TurnMetrics
from aichiver.authoring.global_notes import GlobalNotesMode, read_shared_global_notes
from aichiver.authoring.service import AuthoringService
from aichiver.infra.process.tree import AuthoringProcessCancelled, run_process_tree
from aichiver.authoring.feedback import ValidationFeedback
from aichiver.authoring.job_models import GenerationDisposition, GenerationRequest, ResumeUnchanged, TargetKind
from aichiver.authoring.state import JobSnapshot, OP_CREATE, OP_SELECT, STATE_GENERATING


@pytest.fixture
def authoring(tmp_path: Path):
    repo = tmp_path / "repo"
    source = repo / "src"
    source.mkdir(parents=True)
    knowledge = repo / "knowledge"
    knowledge.mkdir()
    knowledge.joinpath("global-notes.md").write_text("baseline\n")
    knowledge.joinpath("script-design-principles.md").write_text("# Shared design\n唯一设计原则。\n")
    tools = [source / f"{name}.py" for name in ("proxy", "candidate", "evidence")]
    for path in tools:
        path.write_text("# authoring tool\n")
    packfiles = tmp_path / "packfiles"
    packfiles.mkdir()
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    capabilities = DirectAuthoringCapabilities(
        application_dsn="postgresql://localhost/authoring",
        artifact_packfile_root=packfiles,
        approved_knowledge_root=knowledge,
        source_read_paths=(source,),
        proxy_tool_path=tools[0],
        candidate_tool_path=tools[1],
        evidence_tool_path=tools[2],
    )
    database = Mock()
    database.get.return_value = SimpleNamespace(id=3, apex_hostname="example.test")
    state = SimpleNamespace(
        mode=GlobalNotesMode.AUTO,
        calls=[],
        adapters=[],
        callback=None,
        result={"action": "submit", "reason": "saved candidate implementation"},
    )

    class Adapter:
        def __init__(self, name, context):
            self.name = name
            self.context = context
            self.identity = f"session-{len(state.adapters) + 1}"

        def run(self, turn):
            state.calls.append(turn)
            if state.callback is not None:
                state.callback(turn)
            return LLMResult(
                value={"action": "generate", "reason": "create"}
                if turn.schema == discovery_envelope_schema()
                else state.result,
                continuation=turn.continuation or self.identity,
                metrics=TurnMetrics(
                    self.name, turn.config.model, turn.config.effort, 0.1,
                    input_tokens=20, cached_input_tokens=5, output_tokens=10,
                    tool_call_count=2, tool_name_counts={"exec_command": 2},
                    model_invoked=True,
                ),
            )

    def factory(name, context):
        adapter = Adapter(name, context)
        state.adapters.append(adapter)
        return adapter

    state.service = AuthoringService(
        session_scope=lambda: nullcontext(database),
        exports=Mock(),
        selection_root=tmp_path / "selection",
        run_root=tmp_path / "runs",
        authoring_cgroup_root=tmp_path / "cgroup",
        direct_capabilities=capabilities,
        authoring_subject="subject",
        llm_config=LLMConfig("codex", "model", "high"),
        turn_timeout_seconds=60,
        adapter_factory=factory,
        global_notes_mode=lambda: state.mode,
    )
    state.job = JobSnapshot(
        job_id=1, apex_domain_id=3, target_package_id=2,
        operation=OP_CREATE, state=STATE_GENERATING,
        review_instruction=None, candidate_commit_oid=None,
        claim_epoch=1,
    )
    state.request = GenerationRequest(
        job=state.job, workspace=candidate, validation_feedback=None,
    )
    state.knowledge = knowledge
    yield state
    state.service.close()


def test_conversation_resumes_one_provider_session_with_repair_feedback(authoring):
    service = authoring.service
    request = authoring.request
    with service.generation_conversation(authoring.job):
        assert service.generate(request) is GenerationDisposition.READY
        feedback = replace(
            request,
            job=replace(authoring.job, review_instruction="Preserve the media captions"),
            validation_feedback=ValidationFeedback("RuntimeError", "candidate needs repair"),
        )
        assert service.generate(feedback) is GenerationDisposition.READY

    first, repair = authoring.calls
    assert first.continuation is None
    assert repair.continuation == "session-1"
    assert {call.workspace for call in authoring.calls} == {request.workspace}
    assert {(call.config.model, call.config.effort) for call in authoring.calls} == {("model", "high")}
    assert repair.schema == control_envelope_schema()
    assert "validation_summary" in repair.prompt
    assert "Preserve the media captions" in repair.prompt
    principles = (authoring.knowledge / "script-design-principles.md").read_text()
    assert first.prompt.count(principles) == repair.prompt.count(principles) == 1
    assert not authoring.service._open_sessions


def test_runtime_diagnosis_receives_evidence_and_can_resume_unchanged(authoring):
    error = {"type": "AssertionError", "message": "ordering reversed", "traceback": "source-frame"}
    job = replace(authoring.job, runtime_error=json.dumps(error))
    reason = "Temporary upstream inconsistency; released code is still correct."
    authoring.result = {"action": "resume", "reason": reason}

    result = authoring.service.generate(replace(authoring.request, job=job))

    assert result == ResumeUnchanged(reason)
    turn = authoring.calls[-1]
    assert turn.schema == control_envelope_schema(allow_resume=True)
    assert all(value in turn.prompt for value in error.values())
    assert turn.prompt.count((authoring.knowledge / "script-design-principles.md").read_text()) == 1


@pytest.mark.parametrize("stage", ["normal", "validation", "submitted"])
def test_resume_is_unavailable_outside_initial_runtime_diagnosis(authoring, stage):
    from aichiver.authoring.service import AuthoringError

    job = authoring.job if stage == "normal" else replace(
        authoring.job, runtime_error='{"type":"AssertionError"}',
        candidate_commit_oid="a" * 40 if stage == "submitted" else None,
    )
    request = replace(
        authoring.request, job=job,
        validation_feedback=ValidationFeedback("ValueError", "candidate failed")
        if stage == "validation" else None,
    )
    authoring.result = {"action": "resume", "reason": "skip"}
    with pytest.raises(AuthoringError, match="resume is only available"):
        authoring.service.generate(request)
    assert authoring.calls[-1].schema == control_envelope_schema()


def test_auto_notes_publish_at_turn_end_even_when_the_provider_fails(authoring):
    def fail_after_notes(turn):
        turn.workspace.joinpath("GLOBAL_NOTES.md").write_text("useful notes\n")
        raise LLMError("provider interrupted")

    authoring.callback = fail_after_notes
    with pytest.raises(LLMError, match="interrupted"):
        authoring.service.generate(authoring.request)

    assert read_shared_global_notes(authoring.knowledge) == "useful notes\n"
    assert not authoring.service.pending_global_notes_reviews
    # There is deliberately no valid candidate: notes never depend on validation.
    assert not authoring.request.workspace.joinpath("router.py").exists()


def test_notes_read_the_current_baseline_and_mode_for_every_turn(authoring):
    seen = []

    def edit(turn):
        path = turn.workspace / "GLOBAL_NOTES.md"
        seen.append(path.read_text())
        path.write_text(f"revision-{len(seen)}\n")

    authoring.callback = edit
    service = authoring.service
    with service.generation_conversation(authoring.job):
        service.generate(authoring.request)
        assert read_shared_global_notes(authoring.knowledge) == "revision-1\n"
        authoring.knowledge.joinpath("global-notes.md").write_text("operator update\n")
        authoring.mode = GlobalNotesMode.MANUAL
        service.generate(authoring.request)
        assert read_shared_global_notes(authoring.knowledge) == "operator update\n"
        review = next(iter(service.pending_global_notes_reviews.values()))
        assert "-operator update" in review.diff
        assert "+revision-2" in review.diff
        review.reject()
        assert read_shared_global_notes(authoring.knowledge) == "operator update\n"
        service.generate(authoring.request)
        review = list(service.pending_global_notes_reviews.values())[-1]
        review.approve()

    assert seen == ["baseline\n", "operator update\n", "operator update\n"]
    assert read_shared_global_notes(authoring.knowledge) == "revision-3\n"


def test_empty_catalog_runs_real_discovery_with_a_separate_session(authoring):
    authoring.service._catalog.snapshot = lambda _apex: TargetCatalogSnapshot("example.test", ())
    selection = replace(authoring.job, operation=OP_SELECT, target_package_id=None)

    decision = authoring.service.select_target(selection)
    authoring.service.generate(authoring.request)

    assert decision.kind is TargetKind.CREATE
    assert [turn.schema for turn in authoring.calls] == [discovery_envelope_schema(), control_envelope_schema()]
    assert all(turn.continuation is None for turn in authoring.calls)
    discovery, authoring_turn = (adapter.context.environment for adapter in authoring.adapters)
    assert "AICHIVER_CANDIDATE_ROOT" not in discovery
    assert authoring_turn["AICHIVER_CANDIDATE_ROOT"] == str(authoring.request.workspace.resolve())


def test_initial_generation_can_resume_the_completed_discovery_session(authoring):
    from aichiver.authoring.execution_policy import Scene, default_execution_policy

    policy = default_execution_policy(authoring.service.llm_config)
    policy.scenes[Scene.INITIAL_GENERATION].session_mode = "resume"
    authoring.service.executor.policy = lambda: policy
    authoring.service._catalog.snapshot = lambda _apex: TargetCatalogSnapshot("example.test", ())
    selection = replace(authoring.job, operation=OP_SELECT, target_package_id=None)
    authoring.service.select_target(selection)
    authoring.service.generate(authoring.request)
    assert authoring.calls[0].continuation is None
    assert authoring.calls[1].continuation == "session-1"
    assert authoring.calls[1].workspace == authoring.request.workspace


def test_session_policy_edits_apply_to_the_next_repair_in_an_open_conversation(authoring):
    from aichiver.authoring.execution_policy import Scene, default_execution_policy

    policy = default_execution_policy(authoring.service.llm_config)
    authoring.service.executor.policy = lambda: policy
    repair = replace(authoring.request, validation_feedback=ValidationFeedback("ValueError", "repair it"))
    with authoring.service.generation_conversation(authoring.job):
        authoring.service.generate(authoring.request)
        policy.scenes[Scene.VALIDATION_REPAIR].session_mode = "new"
        authoring.service.generate(repair)
        policy.scenes[Scene.VALIDATION_REPAIR].session_mode = "resume"
        authoring.service.generate(repair)
    assert [turn.continuation for turn in authoring.calls] == [None, None, "session-2"]


def test_manual_repair_resumes_the_session_for_the_current_published_commit(authoring, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from aichiver.authoring.execution_policy import Scene, default_execution_policy
    from aichiver.authoring.service import _Session
    from aichiver.authoring.state import OP_REPAIR, STATE_SUCCEEDED
    from aichiver.db.models import ApexDomain, Base, LlmJob, SiteAiPackage

    engine = create_engine(f"sqlite:///{tmp_path / 'sessions.sqlite'}")
    Base.metadata.create_all(engine, tables=[model.__table__ for model in (ApexDomain, LlmJob, SiteAiPackage)])
    sessions = sessionmaker(engine)
    with sessions() as db:
        db.add(ApexDomain(id=3, apex_hostname="example.test", site_ai_package_id=2))
        db.add(SiteAiPackage(id=2, is_active=False, current_commit_oid="a" * 40))
        for job_id, commit in ((90, "a"), (91, "b")):
            db.add(LlmJob(id=job_id, apex_domain_id=3, target_package_id=2, operation=OP_CREATE,
                state=STATE_SUCCEEDED, candidate_commit_oid=commit * 40))
            saved = _Session(job_id, 2, authoring.service._run_root / f"job-{job_id}-authoring-source",
                llm_config=authoring.service.llm_config, continuation=f"source-session-{job_id}")
            saved.checkpoint(state="completed")
        db.commit()
    policy = default_execution_policy(authoring.service.llm_config)
    policy.scenes[Scene.MANUAL_REPAIR].session_mode = "resume"
    authoring.service.executor.policy = lambda: policy
    authoring.service._database = sessions
    try:
        job = replace(authoring.job, operation=OP_REPAIR, generation_scene="manual_repair")
        authoring.service.generate(replace(authoring.request, job=job))
        assert authoring.calls[0].continuation == "source-session-90"
    finally:
        engine.dispose()


def test_authoring_audit_contains_only_prompts_events_and_one_result(authoring, tmp_path):
    with authoring.service.generation_conversation(authoring.job):
        authoring.service.generate(authoring.request)
        authoring.service.generate(authoring.request)
    run = next(tmp_path.joinpath("runs").iterdir())

    assert {path.name for path in run.iterdir()} == {
        "prompt-01-authoring.md", "prompt-02-authoring.md", "events.jsonl", "result.json", "session.json",
    }
    result = json.loads(run.joinpath("result.json").read_text())
    assert len(result["turns"]) == 2
    assert result["turns"][0]["model"] == "model"
    assert result["turns"][1]["tool_call_count"] == 2
    assert sum(turn["input_tokens"] for turn in result["turns"]) == 40
    assert sum(turn["cached_input_tokens"] for turn in result["turns"]) == 10
    assert sum(turn["output_tokens"] for turn in result["turns"]) == 20


@pytest.mark.parametrize("audit", [None, "truncated provider event", "unrelated provider event\n"])
def test_checkpoint_recovers_without_provider_events_and_keeps_notes(authoring, audit):
    """Recovery does not depend on a provider-specific audit stream."""

    run = authoring.service._run_root / "job-1-authoring-recovery"
    run.mkdir(parents=True)
    prompt = "saved task prompt"
    run.joinpath("prompt-02-authoring.md").write_text(prompt, encoding="utf-8")
    if audit is not None:
        run.joinpath("events.jsonl").write_text(audit, encoding="utf-8")
    run.joinpath("session.json").write_text(
        json.dumps(
            {
                "job_id": authoring.job.job_id,
                "package_id": authoring.job.target_package_id,
                "config": {"adapter": "codex", "model": "model", "effort": "high"},
                "turns": [],
                "state": "running",
                "phase": "authoring",
                "turn_count": 2,
                "continuation": "last-thread",
                "prompt_file": "prompt-02-authoring.md",
                "remaining_seconds": 42.0,
            }
        ),
        encoding="utf-8",
    )
    authoring.request.workspace.joinpath("GLOBAL_NOTES.md").write_text(
        "notes from interrupted turn\n", encoding="utf-8"
    )

    seen: dict[str, object] = {}

    def inspect(turn):
        seen["continuation"] = turn.continuation
        seen["prompt"] = turn.prompt
        seen["notes"] = turn.workspace.joinpath("GLOBAL_NOTES.md").read_text()

    authoring.callback = inspect
    assert authoring.service.generate(authoring.request) is GenerationDisposition.READY
    assert seen["continuation"] == "last-thread"
    assert seen["prompt"] == prompt + (
        "\n\nThis authoring attempt is resuming after an interrupted process. "
        "The existing workspace is the current work product: inspect it, preserve "
        "completed work, and continue from its actual state. Do not restart or "
        "discard valid work merely because the previous process ended."
    )
    assert seen["notes"] == "notes from interrupted turn\n"
    assert authoring.knowledge.joinpath("global-notes.md").read_text() == (
        "notes from interrupted turn\n"
    )


@pytest.mark.parametrize("new_config", [
    None,
    LLMConfig("claude", "sonnet", "high"),
    LLMConfig("codex", "different-model", "high"),
    LLMConfig("codex", "model", "max"),
])
def test_interrupted_repair_wins_over_prior_result_and_config_switch_keeps_work(authoring, new_config):
    service = authoring.service
    workspace = authoring.request.workspace
    workspace.joinpath("site.py").write_text("completed work")
    repair = replace(
        authoring.request,
        validation_feedback=ValidationFeedback("ValueError", "preserve this repair feedback"),
    )

    def interrupt(turn):
        authoring.adapters[-1].context.on_session("interrupted-session")
        raise AuthoringProcessCancelled("simulate service shutdown")

    with service.generation_conversation(authoring.job):
        service.generate(authoring.request)
        authoring.callback = interrupt
        with pytest.raises(AuthoringProcessCancelled):
            service.generate(repair)
    run = next(service._run_root.iterdir())
    before = json.loads(run.joinpath("session.json").read_text())
    assert before["state"] == "interrupted" and before["phase"] == "repair"
    assert before["claim_epoch"] == authoring.job.claim_epoch
    assert json.loads(run.joinpath("result.json").read_text())["status"] == "completed"
    if new_config is not None:
        service.llm_config = new_config
    authoring.callback = None
    started = time.monotonic()
    service.generate(authoring.request)
    resumed = authoring.calls[-1]
    assert resumed.continuation == (None if new_config is not None and new_config.adapter == "claude" else "interrupted-session")
    assert "preserve this repair feedback" in resumed.prompt
    assert resumed.deadline <= started + before["remaining_seconds"] + 0.1
    assert workspace.joinpath("site.py").read_text() == "completed work"
    assert authoring.adapters[-1].name == service.llm_config.adapter
    result = json.loads(run.joinpath("result.json").read_text())
    assert len(result["turns"]) == 2
    assert sum(turn["input_tokens"] for turn in result["turns"]) == 40


def test_completed_newest_session_never_resurrects_an_older_interruption(authoring):
    from aichiver.authoring.service import _Session

    root = authoring.service._run_root / "job-1-authoring-old"
    old = _Session(1, 2, root, llm_config=authoring.service.llm_config)
    old.checkpoint(state="interrupted")
    os.utime(root, (1, 1))
    current = _Session(1, 2, authoring.service._run_root / "job-1-authoring-new", llm_config=authoring.service.llm_config)
    current.checkpoint(state="completed")
    assert authoring.service._resume_session(authoring.job, "authoring") is None


def test_retryable_failure_resumes_with_partial_cost_and_original_task(authoring):
    def unavailable(turn):
        authoring.adapters[-1].context.on_session("pending-session")
        raise LLMError("quota", metrics=TurnMetrics(
            "codex", "model", "high", 0.1, input_tokens=7, usage_status="partial", failure_category="usage_limit",
        ))

    authoring.callback = unavailable
    with pytest.raises(LLMError):
        authoring.service.generate(authoring.request)
    authoring.callback = None
    authoring.service.generate(authoring.request)
    assert authoring.calls[-1].continuation == "pending-session"
    run = next(authoring.service._run_root.iterdir())
    result = json.loads(run.joinpath("result.json").read_text())
    assert [turn["input_tokens"] for turn in result["turns"]] == [7, 20]


def test_job_deadline_bounds_each_turn_and_expired_jobs_do_not_call_the_provider(authoring):
    started = time.monotonic()
    authoring.service.generate(authoring.request)
    assert started + 60 <= authoring.calls[0].deadline <= time.monotonic() + 60

    deadline = time.monotonic() + 5
    authoring.service.generate(replace(authoring.request, deadline_monotonic=deadline))
    assert authoring.calls[1].deadline == deadline

    with pytest.raises(TimeoutError, match="deadline"):
        authoring.service.generate(replace(authoring.request, deadline_monotonic=time.monotonic() - 1))
    assert len(authoring.calls) == 2


def test_cancel_reaps_the_active_process_before_finishing_its_session(authoring):
    started = Event()
    pids = []
    authoring.service.notes_turn = lambda *_args, **_kwargs: nullcontext()

    def run(turn):
        def ready(line):
            pids.append(int(line.strip()))
            started.set()

        run_process_tree(
            [sys.executable, "-u", "-c", "import os,time; print(os.getpid()); time.sleep(30)"],
            input="", timeout=20, env=os.environ,
            stdout_line_observer=ready,
            cancel_event=authoring.adapters[-1].context.cancel_event,
        )

    authoring.callback = run
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(authoring.service.generate, authoring.request)
        try:
            assert started.wait(timeout=3)
            authoring.service.cancel(authoring.job.job_id)
            with pytest.raises(AuthoringProcessCancelled):
                future.result(timeout=3)
        finally:
            authoring.service.cancel(authoring.job.job_id)
    assert not authoring.service._open_sessions
    assert not Path(f"/proc/{pids[0]}").exists()


def test_cancel_between_discovery_and_generation_cannot_start_another_turn(authoring):
    cancellation = Event()
    cancellation.set()
    with authoring.service.generation_conversation(authoring.job, cancel_event=cancellation):
        with pytest.raises(AuthoringProcessCancelled):
            authoring.service.generate(authoring.request)
    assert not authoring.adapters
    assert not authoring.calls
