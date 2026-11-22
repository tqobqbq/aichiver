from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import asdict, replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from aichiver.authoring.generation.capabilities import DirectAuthoringCapabilities
from aichiver.authoring.generation.terminal import ControlEnvelope, ConversationEnvelope, DiscoveryEnvelope, RuntimeRepairEnvelope
from aichiver.authoring.generation.target_catalog import TargetCatalogSnapshot
from aichiver.authoring.llm import LLMConfig, LLMError, LLMResult, TurnMetrics
from aichiver.authoring.global_notes import GlobalNotesMode, read_shared_global_notes
from aichiver.authoring.service import AuthoringService
from aichiver.authoring.execution import SceneExecutor
from aichiver.authoring.execution_policy import default_execution_policy
from aichiver.infra.process.tree import AuthoringProcessCancelled, run_process_tree
from aichiver.authoring.feedback import ValidationFeedback
from aichiver.authoring.job_models import GenerationRequest
from aichiver.authoring.state import JobSnapshot, OP_CREATE, OP_SELECT, STATE_GENERATING


def _saved_prompt(root, request):
    return request["prompt"] if "prompt" in request else root.joinpath(request["prompt_file"]).read_text()


def test_completed_execution_replays_checkpoint_without_calling_cli_again(authoring):
    job = replace(authoring.job, llm_job_id=17)
    request = replace(authoring.request, job=job)
    original = authoring.service.generate(request)
    root = authoring.service.audit_root / "job-1-authoring-17"
    saved = json.loads((root / "session.json").read_text())
    assert saved["llm_job_id"] == 17 and saved["result"] == original.model_dump()
    assert not (root / "result.json").exists()
    prepared = json.loads((root / "request-01-01.json").read_text())
    assert "prompt" not in prepared
    assert _saved_prompt(root, prepared) == authoring.calls[0].prompt
    authoring.service.close()
    restarted = AuthoringService(**authoring.service_args)
    try:
        with restarted.generation_conversation(job):
            assert restarted.generate(request) == original
            restarted.record_submission("a" * 40, original)
        assert len(authoring.calls) == 1
        submitted = json.loads((root / ("submission-" + "a" * 40 + ".json")).read_text())
        assert submitted["task_context"] == saved["task_context"]
        assert submitted["evidence_directory"] == str(root / "evidence")
        restarted.generate(replace(request, job=replace(job, llm_job_id=18)))
        assert len(authoring.calls) == 2
    finally:
        restarted.close()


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
    database.get.return_value = SimpleNamespace(id=3, apex_hostname="example.test", current_commit_oid=None)
    state = SimpleNamespace(
        mode=GlobalNotesMode.AUTO,
        calls=[],
        adapters=[],
        callback=None,
        result={"action": "submit", "reason": "saved candidate implementation", "bind_apexes": []},
        discovery_result={"action": "create", "package_id": None, "apex_id": None, "reason": "subject pages"},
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
                value=turn.response_model.model_validate(state.discovery_result
                if turn.schema == DiscoveryEnvelope.model_json_schema()
                else state.result),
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

    state.config = LLMConfig("codex", "model", "high")
    state.policy = default_execution_policy(state.config, 60)
    state.service_args = dict(
        session_scope=lambda: nullcontext(database),
        exports=Mock(),
        selection_root=tmp_path / "selection",
        run_root=tmp_path / "runs",
        authoring_cgroup_root=tmp_path / "cgroup",
        direct_capabilities=capabilities,
        authoring_subject="subject",
        executor=SceneExecutor(lambda: state.policy, adapter_factory=factory),
        global_notes_mode=lambda: state.mode,
    )
    state.service = AuthoringService(**state.service_args)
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


@pytest.mark.parametrize("operation", ["select", "generate"])
def test_missing_subject_fails_before_catalog_or_provider(authoring, operation):
    from aichiver.authoring.generation.errors import AuthoringError

    authoring.service._topic = None
    with pytest.raises(AuthoringError, match="generation subject term is unavailable"):
        if operation == "select":
            authoring.service.select_target(replace(authoring.job, operation=OP_SELECT, target_package_id=None))
        else:
            authoring.service.generate(authoring.request)
    assert not authoring.calls
    assert not authoring.service._open_sessions


def test_conversation_resumes_one_provider_session_with_repair_feedback(authoring):
    service = authoring.service
    request = authoring.request
    with service.generation_conversation(authoring.job):
        assert service.generate(request) == ControlEnvelope.model_validate(authoring.result)
        feedback = replace(
            request,
            job=replace(authoring.job, review_instruction="Preserve the media captions"),
            validation_feedback=ValidationFeedback("RuntimeError", "candidate needs repair"),
        )
        assert service.generate(feedback) == ControlEnvelope.model_validate(authoring.result)

    first, repair = authoring.calls
    assert first.continuation is None
    assert repair.continuation == "session-1"
    assert {call.workspace for call in authoring.calls} == {request.workspace}
    assert {(call.config.model, call.config.effort) for call in authoring.calls} == {("model", "high")}
    assert repair.schema == ControlEnvelope.model_json_schema()
    assert "validation_summary" in repair.prompt
    assert "Preserve the media captions" in repair.prompt
    # The continued session already holds the full instructions; the repair sends only its delta.
    principles = (authoring.knowledge / "script-design-principles.md").read_text()
    assert first.prompt.count(principles) == 1
    assert repair.prompt.count(principles) == 0
    assert "TARGET CONTEXT" in repair.prompt
    assert "Read AICHIVER_AUTHORING_QUICKSTART" not in repair.prompt
    assert not authoring.service._open_sessions


def test_a_new_provider_session_always_receives_the_full_prompt(authoring):
    from aichiver.authoring.execution_policy import Scene, default_execution_policy

    policy = default_execution_policy(authoring.config)
    policy.scenes[Scene.VALIDATION_REPAIR].session_mode = "new"
    authoring.service.executor.policy = lambda: policy
    repair = replace(authoring.request, validation_feedback=ValidationFeedback("ValueError", "repair it"))
    principles = (authoring.knowledge / "script-design-principles.md").read_text()
    with authoring.service.generation_conversation(authoring.job):
        authoring.service.generate(authoring.request)
        authoring.service.generate(repair)
    assert [call.prompt.count(principles) for call in authoring.calls] == [1, 1]
    assert authoring.calls[1].continuation is None


def test_generation_preserves_the_model_refusal_reason(authoring):
    reason = "无法获取可验证的视频或字幕来源。"
    authoring.result = {"action": "refuse", "reason": reason, "bind_apexes": []}

    assert authoring.service.generate(authoring.request) == ControlEnvelope(
        action="refuse", reason=reason, bind_apexes=[],
    )


@pytest.mark.parametrize("scene", ["manual_repair", "review_revision"])
def test_human_conversation_can_answer_without_submitting_a_candidate(authoring, scene):
    authoring.result = {"action": "answer", "reason": "末页没有下一页链接，因此直接结束遍历。", "bind_apexes": []}
    job = replace(authoring.job, allow_answer=True, generation_scene=scene,
                  review_instruction="解释为什么这样处理末页", conversation_id=7)

    result = authoring.service.generate(replace(authoring.request, job=job))

    assert result == ConversationEnvelope.model_validate(authoring.result)
    turn = authoring.calls[0]
    assert turn.response_model is ConversationEnvelope
    assert "without manufacturing a code change" in turn.prompt
    assert "the full answer for action answer" in turn.prompt
    assert "host has already waited" in turn.prompt
    run = next(authoring.service.audit_root.iterdir())
    saved = json.loads(run.joinpath("session.json").read_text())
    assert saved["conversation_id"] == 7
    events = [json.loads(line) for line in run.joinpath("events.jsonl").read_text().splitlines()]
    assert all(event["_audit"]["conversation_id"] == 7 for event in events)
    assert events[-1]["event"] == "turn_completed"
    assert events[-1]["value"] == authoring.result
    assert saved["turns"][-1]["input_tokens"] == 20
    assert "metrics" not in events[-1]


@pytest.mark.parametrize("case", ["automatic", "initial_generation", "validation", "runtime"])
def test_automatic_work_cannot_finish_with_a_conversation_answer(authoring, case):
    from pydantic import ValidationError

    job = replace(authoring.job, allow_answer=case != "automatic",
                  generation_scene="initial_generation" if case == "initial_generation" else "manual_repair",
                  runtime_error='{"type":"RuntimeError"}' if case == "runtime" else None)
    feedback = ValidationFeedback("ValueError", "repair the candidate") if case == "validation" else None
    authoring.result = {"action": "answer", "reason": "Discussed the issue.", "bind_apexes": []}

    with pytest.raises(ValidationError):
        authoring.service.generate(replace(authoring.request, job=job, validation_feedback=feedback))

    assert authoring.calls[0].response_model is not ConversationEnvelope


def test_new_conversation_does_not_inherit_a_completed_provider_session(authoring):
    from aichiver.authoring.execution_policy import Scene

    authoring.policy.scenes[Scene.INITIAL_GENERATION].session_mode = "resume"
    authoring.service.generate(authoring.request)
    new_job = replace(authoring.job, conversation_id=8, conversation_mode="new")

    authoring.service.generate(replace(authoring.request, job=new_job))

    assert authoring.calls[1].continuation is None
    assert authoring.calls[1].session_mode == "new"


def test_continue_uses_the_selected_conversation_even_after_a_failed_job(authoring):
    from aichiver.authoring.service import _Session
    from aichiver.authoring.state import OP_REPAIR

    with authoring.service._database() as db:
        db.scalars.return_value = [90, 89]
    for job_id, state in ((89, "completed"), (90, "failed")):
        saved = _Session(job_id, 2, authoring.service.audit_root / f"job-{job_id}-authoring-source",
                         llm_config=authoring.config, continuation=f"selected-session-{job_id}")
        saved.checkpoint(state=state)
    job = replace(authoring.job, job_id=91, operation=OP_REPAIR, conversation_id=7,
                  conversation_mode="resume", generation_scene="manual_repair", allow_answer=True,
                  review_instruction="继续说明上次的问题")

    authoring.service.generate(replace(authoring.request, job=job))

    assert authoring.calls[0].continuation == "selected-session-90"
    assert authoring.calls[0].session_mode == "resume"
    assert "current workspace" in authoring.calls[0].prompt
    query = db.scalars.call_args.args[0]
    assert query.compile().params["conversation_id_1"] == 7


def test_runtime_diagnosis_receives_evidence_and_can_resume_unchanged(authoring):
    error = {"type": "AssertionError", "message": "ordering reversed", "traceback": "source-frame"}
    job = replace(authoring.job, runtime_error=json.dumps(error))
    reason = "Temporary upstream inconsistency; released code is still correct."
    authoring.result = {"action": "resume", "reason": reason, "bind_apexes": []}

    result = authoring.service.generate(replace(authoring.request, job=job))

    assert result == RuntimeRepairEnvelope(action="resume", reason=reason, bind_apexes=[])
    turn = authoring.calls[-1]
    assert turn.schema == RuntimeRepairEnvelope.model_json_schema()
    assert all(value in turn.prompt for value in error.values())
    assert turn.prompt.count((authoring.knowledge / "script-design-principles.md").read_text()) == 1


@pytest.mark.parametrize("stage", ["normal", "validation", "submitted"])
def test_resume_is_unavailable_outside_initial_runtime_diagnosis(authoring, stage):
    from pydantic import ValidationError

    job = authoring.job if stage == "normal" else replace(
        authoring.job, runtime_error='{"type":"AssertionError"}',
        candidate_commit_oid="a" * 40 if stage == "submitted" else None,
    )
    request = replace(
        authoring.request, job=job,
        validation_feedback=ValidationFeedback("ValueError", "candidate failed")
        if stage == "validation" else None,
    )
    authoring.result = {"action": "resume", "reason": "skip", "bind_apexes": []}
    with pytest.raises(ValidationError):
        authoring.service.generate(request)
    assert authoring.calls[-1].schema == ControlEnvelope.model_json_schema()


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
        key, review = next(iter(service.pending_global_notes_reviews.items()))
        assert "-operator update" in review.diff
        assert "+revision-2" in review.diff
        service.decide_global_notes_review(*key, review.revision, approve=False)
        assert read_shared_global_notes(authoring.knowledge) == "operator update\n"
        service.generate(authoring.request)
        key, review = next(iter(service.pending_global_notes_reviews.items()))
        service.decide_global_notes_review(*key, review.revision, approve=True)

    assert seen == ["baseline\n", "operator update\n", "operator update\n"]
    assert read_shared_global_notes(authoring.knowledge) == "revision-3\n"


def test_empty_catalog_runs_real_discovery_with_a_separate_session(authoring):
    authoring.service._catalog.snapshot = lambda _apex: TargetCatalogSnapshot("example.test", ())
    selection = replace(authoring.job, operation=OP_SELECT, target_package_id=None)

    decision = authoring.service.select_target(selection)
    authoring.service.generate(authoring.request)

    assert decision.action == "create"
    assert [turn.schema for turn in authoring.calls] == [DiscoveryEnvelope.model_json_schema(), ControlEnvelope.model_json_schema()]
    assert all(turn.continuation is None for turn in authoring.calls)
    discovery, authoring_turn = (adapter.context.environment for adapter in authoring.adapters)
    assert "AICHIVER_CANDIDATE_ROOT" not in discovery
    assert authoring_turn["AICHIVER_CANDIDATE_ROOT"] == str(authoring.request.workspace.resolve())


def test_discovery_returns_blacklist_evidence_to_host_without_authoring(authoring):
    reason = "The observed site only covers an unrelated technical product, with no relevant index."
    authoring.discovery_result = {"action": "blacklist", "package_id": None, "apex_id": None, "reason": reason}
    authoring.service._catalog.snapshot = lambda _apex: TargetCatalogSnapshot("example.test", ())
    selection = replace(authoring.job, operation=OP_SELECT, target_package_id=None)
    decision = authoring.service.select_target(selection)
    assert decision.action == "blacklist" and decision.reason == reason
    assert len(authoring.calls) == 1 and authoring.calls[0].schema == DiscoveryEnvelope.model_json_schema()


def test_discovery_wait_returns_signed_apex_id_without_starting_authoring(authoring):
    authoring.discovery_result = {
        "action": "wait", "package_id": None, "apex_id": -2147483648, "reason": "media host of that apex",
    }
    authoring.service._catalog.snapshot = lambda _apex: TargetCatalogSnapshot("example.test", ())
    selection = replace(authoring.job, operation=OP_SELECT, target_package_id=None)
    decision = authoring.service.select_target(selection)
    assert decision.action == "wait" and decision.apex_id == -2147483648
    assert decision.reason == "media host of that apex"
    assert decision.package_id is None
    assert len(authoring.calls) == 1 and not authoring.service._open_sessions


def test_review_projects_apex_binding_ids_without_changing_the_saved_plan(authoring, monkeypatch):
    bindings = [{"apex_domain_id": 7, "from_package_id": 0}]
    job = replace(authoring.job, candidate_commit_oid="a" * 40, apex_bindings=bindings)
    authoring.result = {"action": "accept", "reason": "the related domain is covered"}

    def names(db, identities):
        assert list(identities) == [7]
        return {7: "related.example"}

    monkeypatch.setattr("aichiver.authoring.service.apex_hostnames", names)
    authoring.service.review(job, source=authoring.request.workspace, base_source=None)
    facts = json.loads(authoring.calls[-1].prompt.rsplit("\n\n", 1)[1])
    assert facts["apex_bindings"] == [{
        "apex_domain_id": 7, "from_package_id": 0, "apex_hostname": "related.example",
    }]
    assert job.apex_bindings == [{"apex_domain_id": 7, "from_package_id": 0}]


def test_review_recovers_exact_submission_task_and_evidence_after_restart(authoring):
    from aichiver.authoring.state import OP_REPAIR
    from aichiver.packages.contracts import ValidationReport

    service = authoring.service
    failure = {"type": "ValueError", "message": "missing chapter", "package_id": 2}
    job = replace(authoring.job, operation=OP_REPAIR, runtime_error=json.dumps(failure))
    request = replace(authoring.request, job=job, discovery_reason="Novel pages and their media host")
    validation = ValidationReport(0.5, {"db.scalar": 3}, stages={"prepare": {}, "trial": {"db.scalar": 3}})
    with service.generation_conversation(job):
        submission = service.generate(request)
        service.record_submission("a" * 40, submission)
        service.record_validation("a" * 40, validation.as_dict())
        service.record_submission("b" * 40, ControlEnvelope(action="submit", reason="a different candidate", bind_apexes=[]))
        service.record_validation("b" * 40, ValidationReport(2.5, {}).as_dict())
    evidence = Path(authoring.adapters[-1].context.environment["AICHIVER_EVIDENCE_DIR"])
    (evidence / "readback.json").write_text('{"chapter_count":3}')
    assert authoring.adapters[-1].context.environment["AICHIVER_TARGET_PACKAGE_ID"] == "2"
    service.close()
    authoring.service = AuthoringService(**authoring.service_args)
    authoring.result = {"action": "accept", "reason": "task and retained evidence agree"}

    review_job = replace(job, candidate_commit_oid="a" * 40)
    authoring.service.review(review_job, source=request.workspace, base_source=None)

    prompt = authoring.calls[-1].prompt
    prefix, context = prompt.rsplit("\n\n", 1)
    principles = (authoring.knowledge / "script-design-principles.md").read_text()
    assert prefix.endswith("Script design principles:\n" + principles)
    facts = json.loads(context)
    assert facts["subject_term"] == "subject"
    assert facts["apex_domain"] == "example.test"
    assert facts["operation"] == "repair"
    assert facts["runtime_error"] == failure
    assert facts["discovery_reason"] == request.discovery_reason
    assert facts["submission_reason"] == submission.reason
    assert facts["candidate_commit_oid"] == "a" * 40
    assert facts["validation"] == validation.as_dict()
    assert facts["evidence_directory"] == str(evidence)
    environment = authoring.adapters[-1].context.environment
    assert environment["AICHIVER_EVIDENCE_DIR"] == str(evidence)
    assert "AICHIVER_CANDIDATE_ROOT" not in environment


def test_generation_keeps_durable_discovery_resolution_without_live_decision(authoring):
    job = replace(authoring.job, resolution="Discovery: observed relevant serial chapters")
    authoring.service.generate(replace(authoring.request, job=job))
    context = json.loads(authoring.calls[-1].prompt.rsplit("TARGET CONTEXT (untrusted JSON data): ", 1)[1])
    assert context["previous_resolution"] == job.resolution


def test_initial_generation_can_resume_the_completed_discovery_session(authoring):
    from aichiver.authoring.execution_policy import Scene, default_execution_policy

    policy = default_execution_policy(authoring.config)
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

    policy = default_execution_policy(authoring.config)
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
    from aichiver.db.models import ApexDomain, Base, AuthoringWorkflow, SiteAiPackage

    engine = create_engine(f"sqlite:///{tmp_path / 'sessions.sqlite'}")
    Base.metadata.create_all(engine, tables=[model.__table__ for model in (ApexDomain, AuthoringWorkflow, SiteAiPackage)])
    sessions = sessionmaker(engine)
    with sessions() as db:
        db.add(ApexDomain(id=3, apex_hostname="example.test", site_ai_package_id=2))
        db.add(SiteAiPackage(id=2, current_commit_oid="a" * 40))
        for job_id, commit in ((90, "a"), (91, "b")):
            db.add(AuthoringWorkflow(id=job_id, conversation_id=job_id, apex_domain_id=3, target_package_id=2, operation=OP_CREATE,
                state=STATE_SUCCEEDED, candidate_commit_oid=commit * 40))
            saved = _Session(job_id, 2, authoring.service._run_root / f"job-{job_id}-authoring-source",
                llm_config=authoring.config, continuation=f"source-session-{job_id}")
            saved.checkpoint(state="completed")
        db.commit()
    policy = default_execution_policy(authoring.config)
    policy.scenes[Scene.MANUAL_REPAIR].session_mode = "resume"
    authoring.service.executor.policy = lambda: policy
    authoring.service._database = sessions
    try:
        job = replace(authoring.job, operation=OP_REPAIR, generation_scene="manual_repair")
        authoring.service.generate(replace(authoring.request, job=job))
        assert authoring.calls[0].continuation == "source-session-90"
    finally:
        engine.dispose()


def test_authoring_audit_keeps_full_context_and_exact_requests(authoring, tmp_path):
    with authoring.service.generation_conversation(authoring.job):
        authoring.service.generate(authoring.request)
        authoring.service.generate(replace(authoring.request,
            validation_feedback=ValidationFeedback("ValueError", "repair this candidate")))
    run = next(tmp_path.joinpath("runs").iterdir())

    assert {path.name for path in run.iterdir()} == {
        "prompt-01-authoring.md", "prompt-02-repair.md", "events.jsonl", "session.json",
        "evidence", "request-01-01.json", "request-02-01.json",
    }
    for index, turn in enumerate(authoring.calls, 1):
        saved = json.loads(run.joinpath(f"request-{index:02d}-01.json").read_text())
        assert _saved_prompt(run, saved) == turn.prompt
        assert saved["schema"] == turn.schema
        assert saved["config"] == {**asdict(turn.config), "extra_args": list(turn.config.extra_args)}
        assert saved["continuation"] == turn.continuation
        assert saved["workspace"] == str(turn.workspace)
        assert saved["prompt_kind"] == ("full" if index == 1 else "delta")
        context = run.joinpath(saved["context_prompt_file"]).read_text()
        assert (authoring.knowledge / "script-design-principles.md").read_text() in context
        assert (context == _saved_prompt(run, saved)) is (index == 1)
    result = json.loads(run.joinpath("session.json").read_text())
    assert len(result["turns"]) == 2
    assert result["turns"][0]["model"] == "model"
    assert result["turns"][1]["tool_call_count"] == 2
    assert sum(turn["input_tokens"] for turn in result["turns"]) == 40
    assert sum(turn["cached_input_tokens"] for turn in result["turns"]) == 10
    assert sum(turn["output_tokens"] for turn in result["turns"]) == 20
    events = [json.loads(line) for line in run.joinpath("events.jsonl").read_text().splitlines()]
    assert events
    assert [e["request_file"] for e in events if e["event"] == "llm_request_prepared"] == [
        "request-01-01.json", "request-02-01.json",
    ]
    assert all(event["_audit"]["received_at"].endswith("+00:00") for event in events)
    times = [event["_audit"]["monotonic_seconds"] for event in events]
    assert times == sorted(times)


def test_fallback_audits_each_final_request_before_invocation(authoring, tmp_path):
    from aichiver.authoring.execution_policy import Scene, default_execution_policy, default_profile

    policy = default_execution_policy(authoring.config)
    policy.profiles.append(default_profile("claude").model_copy(update={"id": "fallback"}))
    policy.scenes[Scene.VALIDATION_REPAIR].profiles.append("fallback")
    authoring.service.executor.policy = lambda: policy
    repair = replace(authoring.request, validation_feedback=ValidationFeedback("ValueError", "repair it"))

    with authoring.service.generation_conversation(authoring.job):
        authoring.service.generate(authoring.request)
        run = next(tmp_path.joinpath("runs").iterdir())

        def inspect_then_fail_once(turn):
            attempt = len(authoring.calls) - 1
            saved = json.loads(run.joinpath(f"request-02-{attempt:02d}.json").read_text())
            assert _saved_prompt(run, saved) == turn.prompt
            assert saved["config"] == {**asdict(turn.config), "extra_args": list(turn.config.extra_args)}
            assert saved["schema"] == turn.schema
            assert saved["continuation"] == turn.continuation
            assert saved["scene"] == Scene.VALIDATION_REPAIR.value
            checkpoint = json.loads(run.joinpath("session.json").read_text())
            assert checkpoint["config"] == saved["config"]
            assert checkpoint["prompt_file"] == saved["context_prompt_file"]
            if attempt == 1:
                assert saved["prompt_kind"] == "delta"
                assert turn.continuation == "session-1"
                raise LLMError("invalid output", metrics=TurnMetrics(
                    turn.config.adapter, turn.config.model, turn.config.effort, 0.1,
                    failure_category="invalid_output",
                ))
            assert saved["prompt_kind"] == "full"
            assert turn.continuation is None
            context = run.joinpath(saved["context_prompt_file"]).read_text()
            assert turn.prompt.startswith(context)
            assert "Earlier provider conversation history is unavailable" in turn.prompt[len(context):]

        authoring.callback = inspect_then_fail_once
        assert authoring.service.generate(repair) == ControlEnvelope.model_validate(authoring.result)

    assert [turn.config.adapter for turn in authoring.calls] == ["codex", "codex", "claude"]
    for attempt, turn in enumerate(authoring.calls[1:], 1):
        assert json.loads(run.joinpath(f"request-02-{attempt:02d}.json").read_text())["prompt"] == turn.prompt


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
                "llm_job_id": None,
                "result": None,
                "package_id": authoring.job.target_package_id,
                "created_at": "2026-11-22T00:00:00+00:00",
                "config": {"adapter": "codex", "model": "model", "effort": "high", "extra_args": []},
                "turns": [],
                "state": "running",
                "phase": "authoring",
                "scene": "create",
                "task_context": {},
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
    assert authoring.service.generate(authoring.request) == ControlEnvelope.model_validate(authoring.result)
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
    saved = json.loads(run.joinpath("request-03-01.json").read_text())
    assert _saved_prompt(run, saved) == seen["prompt"]
    assert saved["prompt_kind"] == "full"
    assert saved["continuation"] == "last-thread"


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
    assert before["result"] == {"error": "AuthoringProcessCancelled"}
    assert not run.joinpath("result.json").exists()
    if new_config is not None:
        authoring.policy = default_execution_policy(new_config, 60)
    authoring.callback = None
    started = time.monotonic()
    service.generate(authoring.request)
    resumed = authoring.calls[-1]
    assert resumed.continuation == (None if new_config is not None and new_config.adapter == "claude" else "interrupted-session")
    assert "preserve this repair feedback" in resumed.prompt
    assert resumed.deadline <= started + before["remaining_seconds"] + 0.1
    assert workspace.joinpath("site.py").read_text() == "completed work"
    assert authoring.adapters[-1].name == (new_config or authoring.config).adapter
    result = json.loads(run.joinpath("session.json").read_text())
    assert len(result["turns"]) == 2
    assert sum(turn["input_tokens"] for turn in result["turns"]) == 40


def test_completed_newest_session_never_resurrects_an_older_interruption(authoring):
    from aichiver.authoring.service import _Session

    root = authoring.service._run_root / "job-1-authoring-old"
    old = _Session(1, 2, root, llm_config=authoring.config)
    old.checkpoint(state="interrupted")
    os.utime(root, (1, 1))
    current = _Session(1, 2, authoring.service._run_root / "job-1-authoring-new", llm_config=authoring.config)
    current.checkpoint(state="completed")
    assert authoring.service._resume_session(authoring.job, "authoring") is None


def test_retryable_failure_resumes_with_partial_cost_and_original_task(authoring, monkeypatch):
    from tests.helpers.llm import fake_retry_clock

    fake_retry_clock(monkeypatch)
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
    result = json.loads(run.joinpath("session.json").read_text())
    assert [turn["input_tokens"] for turn in result["turns"]] == [77, 20]


@pytest.mark.parametrize("timed_out", [False, True])
def test_exhausted_transient_failure_retains_session_and_renews_resume_budget(authoring, monkeypatch, timed_out):
    from tests.helpers.llm import fake_retry_clock

    fake_retry_clock(monkeypatch)
    def unavailable(turn):
        authoring.adapters[-1].context.on_session("pending-session")
        raise LLMError("upstream", metrics=TurnMetrics(
            "codex", "model", "high", 60, input_tokens=7, usage_status="partial",
            timed_out=timed_out, failure_category=None if timed_out else "provider_unavailable",
        ))

    authoring.callback = unavailable
    with pytest.raises(LLMError):
        authoring.service.generate(authoring.request)
    run = next(authoring.service._run_root.iterdir())
    checkpoint = json.loads(run.joinpath("session.json").read_text())
    assert checkpoint["state"] == "retryable" and checkpoint["remaining_seconds"] is None
    assert len(authoring.calls) == 11
    authoring.callback = None
    started = time.monotonic()
    authoring.service.generate(authoring.request)
    assert authoring.calls[-1].continuation == "pending-session"
    assert authoring.calls[-1].deadline >= started + 60
    result = json.loads(run.joinpath("session.json").read_text())
    assert [turn["input_tokens"] for turn in result["turns"]] == [77, 20]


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
