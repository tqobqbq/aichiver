from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from migagent import AdapterResult, ErrorInfo, RunDeferred, default_profile, run_process

from aichiver.authoring.execution import SceneExecutor
from aichiver.authoring.execution_policy import default_execution_policy
from aichiver.authoring.feedback import ValidationFeedback
from aichiver.authoring.generation.capabilities import DirectAuthoringCapabilities
from aichiver.authoring.generation.target_catalog import TargetCatalogSnapshot
from aichiver.authoring.generation.terminal import (
    ControlEnvelope,
    ConversationEnvelope,
    DiscoveryEnvelope,
    RuntimeRepairEnvelope,
)
from aichiver.authoring.global_notes import GlobalNotesConflict, GlobalNotesMode, read_shared_global_notes
from aichiver.authoring.job_models import GenerationRequest
from aichiver.authoring.llm import AuthoringProcessCancelled, LLMError
from aichiver.authoring.service import AuthoringService
from aichiver.authoring.state import OP_CREATE, OP_SELECT, STATE_GENERATING, JobSnapshot


def _write_checkpoint(
    run_root: Path,
    run_id: str,
    *,
    job_id: int,
    package_id: int | None,
    profile,
    state: str = "succeeded",
    phase: str = "authoring",
    session_id: str | None = None,
    prompt: str = "saved task prompt",
    cwd: str = ".",
    timeout_seconds: float | None = None,
    result: dict | None = None,
) -> Path:
    run = run_root / run_id
    run.mkdir(parents=True, exist_ok=True)
    if result is None and state == "succeeded":
        result = {"status": "succeeded", "structured_output": {"action": "submit", "reason": "ok", "bind_apexes": []}}
    elif result is None and state in {"cancelled", "failed"}:
        result = {"status": state, "error": {"category": "cancelled" if state == "cancelled" else "provider_unavailable", "message": state}}
    if result is not None:
        result.update(run_id=run_id, session_id=session_id)
    payload = {
        "run_id": run_id,
        "state": state,
        "session_id": session_id,
        "request": {
            "prompt": prompt,
            "cwd": cwd,
            "scene": "initial_generation",
            "timeout_seconds": timeout_seconds,
            "metadata": {"job_id": job_id, "package_id": package_id, "phase": phase, "task_context": {}},
        },
        "attempts": [{"number": 1, "profile": profile.model_dump(mode="json"), "state": state, "elapsed_seconds": 0.1}],
        "result": result,
    }
    (run / "checkpoint.json").write_text(json.dumps(payload), encoding="utf-8")
    return run


def test_completed_execution_replays_checkpoint_without_calling_cli_again(authoring):
    job = replace(authoring.job, llm_job_id=17)
    request = replace(authoring.request, job=job)
    original = authoring.service.generate(request)
    root = authoring.service.audit_root / "job-1-authoring-17"
    saved = json.loads((root / "checkpoint.json").read_text())
    assert saved["request"]["metadata"]["llm_job_id"] == 17
    assert saved["result"]["structured_output"] == original.model_dump()
    runner = authoring.service.executor.runner
    assert runner.read_run_file("job-1-authoring-17", "attempt-0001/prompt.txt")["content"] == authoring.calls[0].prompt
    prepared = json.loads(runner.read_run_file("job-1-authoring-17", "attempt-0001/request.json")["content"])
    assert prepared["request"]["prompt"] == authoring.calls[0].prompt
    authoring.service.close()
    restarted = AuthoringService(**authoring.service_args)
    try:
        with restarted.generation_conversation(job):
            assert restarted.generate(request) == original
            restarted.record_submission("a" * 40, original)
        assert len(authoring.calls) == 1
        submitted = json.loads((root / "artifacts" / ("submission-" + "a" * 40 + ".json")).read_text())
        assert submitted["task_context"] == saved["request"]["metadata"]["task_context"]
        assert submitted["evidence_directory"] == str(root / "artifacts" / "evidence")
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
    database.execute.return_value.all.return_value = []
    state = SimpleNamespace(
        mode=GlobalNotesMode.AUTO,
        calls=[],
        adapters=[],
        callback=None,
        result={"action": "submit", "reason": "saved candidate implementation", "bind_apexes": []},
        discovery_result={"action": "create", "package_id": None, "apex_id": None, "reason": "subject pages"},
    )

    class Adapter:
        def __init__(self, name):
            self.name = name
            self.context = None
            self.identity = f"session-{len(state.adapters) + 1}"

        def run(
            self,
            request,
            profile,
            *,
            run_dir,
            session_id=None,
            fork=False,
            cancel_event,
            environment=None,
            on_event=None,
        ):
            del run_dir, fork
            self.context = SimpleNamespace(
                environment=environment or {},
                cancel_event=cancel_event,
                on_session=lambda sid: on_event({"event": "provider_session", "session_id": sid}) if on_event else None,
            )
            turn = SimpleNamespace(
                system_prompt=request.system_prompt,
                prompt=request.prompt,
                workspace=request.cwd,
                schema=request.output_schema,
                profile=profile,
                continuation=session_id,
                session_mode=request.session_mode,
                deadline=time.monotonic() + profile.timeout_seconds,
            )
            state.calls.append(turn)
            if state.callback is not None:
                outcome = state.callback(turn)
                if isinstance(outcome, AdapterResult):
                    return outcome
            output = (
                state.discovery_result
                if request.output_schema == DiscoveryEnvelope.model_json_schema()
                else state.result
            )
            return AdapterResult(
                status="succeeded",
                session_id=session_id or self.identity,
                structured_output=output,
                usage={"input_tokens": 20, "cached_input_tokens": 5, "output_tokens": 10},
                tool_counts={"exec_command": 2},
                model_invoked=True,
                elapsed_seconds=0.1,
            )

    def factory(name):
        adapter = Adapter(name)
        state.adapters.append(adapter)
        return adapter

    state.config = default_profile("codex", model="model", effort="high")
    state.policy = default_execution_policy(state.config, 60)
    state.service_args = {
        "session_scope": lambda: nullcontext(database),
        "exports": Mock(),
        "run_root": tmp_path / "runs",
        "authoring_cgroup_root": tmp_path / "cgroup",
        "direct_capabilities": capabilities,
        "authoring_subject": "subject",
        "executor": SceneExecutor(lambda: state.policy, adapter_factory=factory),
        "global_notes_mode": lambda: state.mode,
    }
    state.service = AuthoringService(**state.service_args)
    state.job = JobSnapshot(
        job_id=1, apex_domain_id=3, target_package_id=2,
        operation=OP_CREATE, state=STATE_GENERATING,
        instruction=None, candidate_commit_oid=None,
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


def test_every_turn_of_a_conversation_starts_a_new_provider_session_with_repair_feedback(authoring):
    service = authoring.service
    request = authoring.request
    with service.generation_conversation(authoring.job):
        assert service.generate(request) == ControlEnvelope.model_validate(authoring.result)
        feedback = replace(
            request,
            job=replace(authoring.job, instruction="Preserve the media captions"),
            validation_feedback=ValidationFeedback("RuntimeError", "candidate needs repair"),
        )
        assert service.generate(feedback) == ControlEnvelope.model_validate(authoring.result)

    first, repair = authoring.calls
    assert first.continuation is None and repair.continuation is None
    assert first.session_mode == repair.session_mode == "new"
    assert {call.workspace for call in authoring.calls} == {request.workspace}
    assert {(call.profile.model, call.profile.effort) for call in authoring.calls} == {("model", "high")}
    assert repair.schema == ControlEnvelope.model_json_schema()
    assert "validation_summary" in repair.prompt
    assert "Preserve the media captions" in repair.prompt
    # A new session always receives the full system prompt.
    principles = (authoring.knowledge / "script-design-principles.md").read_text()
    assert first.system_prompt is not None and first.system_prompt.count(principles) == 1
    assert repair.system_prompt is not None and repair.system_prompt.count(principles) == 1
    assert repair.prompt.count(principles) == 0
    assert "TARGET CONTEXT" in repair.prompt
    assert "Read AICHIVER_AUTHORING_QUICKSTART" not in repair.prompt
    assert not authoring.service._open_sessions


def test_separate_workflow_steps_never_resume_the_previous_authoring_session(authoring):
    """Mirrors workflow_graph: each generate_step opens its own generation_conversation."""
    service = authoring.service
    request = authoring.request
    with service.generation_conversation(authoring.job):
        service.generate(request)
    repair_req = replace(
        request,
        job=replace(authoring.job, llm_job_id=2),
        validation_feedback=ValidationFeedback("RuntimeError", "candidate needs repair"),
    )
    with service.generation_conversation(repair_req.job):
        service.generate(repair_req)

    first, repair = authoring.calls
    assert first.continuation is None and first.system_prompt is not None
    assert repair.continuation is None and repair.session_mode == "new"
    assert repair.system_prompt == first.system_prompt
    assert "validation_summary" in repair.prompt


def test_a_new_provider_session_always_receives_the_full_prompt(authoring):
    from aichiver.authoring.execution_policy import Scene, default_execution_policy

    policy = default_execution_policy(authoring.config)
    assert policy.configuration.scenes[Scene.VALIDATION_REPAIR.value].session_mode == "new"
    authoring.service.executor.policy = lambda: policy
    repair = replace(authoring.request, validation_feedback=ValidationFeedback("ValueError", "repair it"))
    principles = (authoring.knowledge / "script-design-principles.md").read_text()
    with authoring.service.generation_conversation(authoring.job):
        authoring.service.generate(authoring.request)
        authoring.service.generate(repair)
    assert [(call.system_prompt or "").count(principles) for call in authoring.calls] == [1, 1]
    assert authoring.calls[1].continuation is None


def test_replayed_discovery_checks_its_original_package_catalog(authoring):
    from aichiver.authoring.generation.errors import AuthoringError

    snapshot = Mock(return_value=TargetCatalogSnapshot("example.test", ()))
    authoring.service._catalog.snapshot = snapshot
    authoring.discovery_result.update(action="reuse", package_id=99)
    selection = replace(authoring.job, operation=OP_SELECT, target_package_id=None, llm_job_id=17)
    for _ in range(2):
        with pytest.raises(AuthoringError, match="outside its catalog"):
            authoring.service.select_target(selection)
    snapshot.assert_called_once()
    assert len(authoring.calls) == 1


def test_generation_preserves_the_model_refusal_reason(authoring):
    reason = "无法获取可验证的视频或字幕来源。"
    authoring.result = {"action": "refuse", "reason": reason, "bind_apexes": []}

    assert authoring.service.generate(authoring.request) == ControlEnvelope(
        action="refuse", reason=reason, bind_apexes=[],
    )


def test_human_conversation_can_answer_without_submitting_a_candidate(authoring):
    scene = "manual_repair"
    authoring.result = {"action": "answer", "reason": "末页没有下一页链接，因此直接结束遍历。", "bind_apexes": []}
    job = replace(authoring.job, allow_answer=True, generation_scene=scene,
                  instruction="解释为什么这样处理末页", conversation_id=7)

    result = authoring.service.generate(replace(authoring.request, job=job))

    assert result == ConversationEnvelope.model_validate(authoring.result)
    turn = authoring.calls[0]
    assert turn.schema == ConversationEnvelope.model_json_schema()
    assert "without manufacturing a code change" in turn.prompt
    assert "the full answer for action answer" in turn.prompt
    assert "host has already waited" in turn.prompt
    run = next(p for p in authoring.service.audit_root.iterdir() if p.is_dir() and not p.name.startswith("."))
    saved = json.loads(run.joinpath("checkpoint.json").read_text())
    assert saved["request"]["metadata"]["conversation_id"] == 7
    events = [json.loads(line) for line in run.joinpath("events.jsonl").read_text().splitlines()]
    assert events[-1]["event"] == "turn_completed"
    assert events[-1]["value"] == authoring.result
    assert saved["attempts"][-1]["usage"]["input_tokens"] == 20
    assert "metrics" not in events[-1]


@pytest.mark.parametrize("case", ["automatic", "initial_generation", "validation", "runtime"])
def test_automatic_work_cannot_finish_with_a_conversation_answer(authoring, case):
    job = replace(authoring.job, allow_answer=case != "automatic",
                  generation_scene="initial_generation" if case == "initial_generation" else "manual_repair",
                  runtime_error='{"type":"RuntimeError"}' if case == "runtime" else None)
    feedback = ValidationFeedback("ValueError", "repair the candidate") if case == "validation" else None
    authoring.result = {"action": "answer", "reason": "Discussed the issue.", "bind_apexes": []}

    with pytest.raises(LLMError) as raised:
        authoring.service.generate(replace(authoring.request, job=job, validation_feedback=feedback))

    assert raised.value.metrics.failure_category == "output_invalid"
    assert authoring.calls[0].schema != ConversationEnvelope.model_json_schema()


def test_repair_never_resumes_a_previous_job_session(authoring):
    from aichiver.authoring.state import OP_REPAIR

    _write_checkpoint(
        authoring.service.audit_root,
        "job-89-authoring-source",
        job_id=89,
        package_id=2,
        profile=authoring.config,
        state="succeeded",
        session_id="previous-session-89",
    )
    job = replace(authoring.job, job_id=91, operation=OP_REPAIR, generation_scene="manual_repair",
                  instruction="继续说明上次的问题")

    authoring.service.generate(replace(authoring.request, job=job))

    assert authoring.calls[0].continuation is None
    assert authoring.calls[0].session_mode == "new"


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
    assert (turn.system_prompt or "").count((authoring.knowledge / "script-design-principles.md").read_text()) == 1


@pytest.mark.parametrize("stage", ["normal", "validation", "submitted"])
def test_resume_is_unavailable_outside_initial_runtime_diagnosis(authoring, stage):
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
    with pytest.raises(LLMError) as raised:
        authoring.service.generate(request)
    assert raised.value.metrics.failure_category == "output_invalid"
    assert authoring.calls[-1].schema == ControlEnvelope.model_json_schema()


def test_auto_notes_publish_at_turn_end_even_when_the_provider_fails(authoring):
    def fail_after_notes(turn):
        turn.workspace.joinpath("GLOBAL_NOTES.md").write_text("useful notes\n")
        evidence = Path(authoring.adapters[-1].context.environment["AICHIVER_EVIDENCE_DIR"])
        (evidence / "global-notes.md").write_bytes("反例与取舍\r\n".encode())
        return AdapterResult(status="failed", error=ErrorInfo(category="process_error", message="provider interrupted"))

    authoring.callback = fail_after_notes
    with pytest.raises(LLMError, match="interrupted"):
        authoring.service.generate(authoring.request)

    assert read_shared_global_notes(authoring.knowledge) == "useful notes\n"
    assert not authoring.service.pending_global_notes_reviews
    # There is deliberately no valid candidate: notes never depend on validation.
    assert not authoring.request.workspace.joinpath("router.py").exists()
    runner = authoring.service.executor.runner
    run_id = runner.list_runs(prefix="job-1-authoring-")[0]["run_id"]
    change = runner.read_json_artifact(run_id, "global-notes-change.json")
    assert (change["job_id"], change["run_id"], change["turn_id"]) == (1, run_id, f"{run_id}-turn-1")
    assert change["mode"] == "AUTO"
    assert change["before"] == "baseline\n" and change["after"] == "useful notes\n"
    assert change["before_sha256"] == sha256(b"baseline\n").hexdigest()
    assert change["after_sha256"] == sha256(b"useful notes\n").hexdigest()
    assert "-baseline\n+useful notes\n" in change["diff"]
    assert change["evidence"] == {
        "path": "evidence/global-notes.md", "sha256": sha256("反例与取舍\r\n".encode()).hexdigest(),
    }
    entry, = change["history"]
    assert entry["action"] == "auto" and entry["changed"] and entry["shared_sha256"] == change["after_sha256"]


def test_unchanged_shared_notes_only_retain_the_recovery_baseline(authoring):
    authoring.service.generate(authoring.request)
    runner = authoring.service.executor.runner
    run_id = runner.list_runs(prefix="job-1-authoring-")[0]["run_id"]
    assert runner.list_artifacts(run_id, "global-notes-*") == ["global-notes-baseline.json"]


def test_notes_audit_keeps_failed_write_and_rejection_without_shared_file(authoring, monkeypatch):
    authoring.mode = GlobalNotesMode.MANUAL
    service = authoring.service
    runner = service.executor.runner
    with service.notes_turn(authoring.request.workspace, job_id=1, turn_id="one", run_id="run"):
        (authoring.request.workspace / "GLOBAL_NOTES.md").write_text("proposal\n")
        (runner.artifact_dir("run", "evidence") / "global-notes.md").symlink_to(
            authoring.knowledge / "global-notes.md",
        )

    def fail(*args, **kwargs):
        raise OSError("write failed")

    monkeypatch.setattr("aichiver.authoring.global_notes.replace_shared_global_notes", fail)
    with pytest.raises(OSError, match="write failed"):
        service.decide_global_notes_review(1, "one", 0, approve=True)
    (authoring.knowledge / "global-notes.md").unlink()
    assert not service.decide_global_notes_review(1, "one", 0, approve=False)
    change = runner.read_json_artifact("run", "global-notes-change.json")
    assert change["evidence"] is None
    assert [record["action"] for record in change["history"]] == ["pending", "write_failed", "rejected"]
    assert change["history"][-1]["shared_sha256"] is None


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
        rejected = service.executor.runner.read_json_artifact(review.audit.run_id, "global-notes-change.json")
        assert rejected["mode"] == "MANUAL" and rejected["evidence"] is None
        assert [entry["action"] for entry in rejected["history"]] == ["pending", "rejected"]
        assert rejected["history"][-1]["shared_sha256"] == rejected["before_sha256"]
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
    assert discovery["AICHIVER_DISCOVERY_ROOT"] == str(authoring.calls[0].workspace)
    assert "AICHIVER_DISCOVERY_ROOT" not in authoring_turn
    assert "AICHIVER_RELEASE_ROOT" not in discovery and "AICHIVER_RELEASE_ROOT" not in authoring_turn
    assert authoring_turn["AICHIVER_CANDIDATE_ROOT"] == str(authoring.request.workspace.resolve())


def test_authoring_exposes_the_published_source_for_comparison(authoring, tmp_path):
    release = tmp_path / "release"
    authoring.service.generate(replace(authoring.request, released_source=release))
    assert authoring.adapters[0].context.environment["AICHIVER_RELEASE_ROOT"] == str(release)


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


def test_generation_keeps_durable_discovery_resolution_without_live_decision(authoring):
    job = replace(authoring.job, resolution="Discovery: observed relevant serial chapters")
    authoring.service.generate(replace(authoring.request, job=job))
    context = json.loads(authoring.calls[-1].prompt.rsplit("TARGET CONTEXT (untrusted JSON data): ", 1)[1])
    assert context["previous_resolution"] == job.resolution


def test_initial_generation_never_resumes_the_completed_discovery_session(authoring):
    authoring.service._catalog.snapshot = lambda _apex: TargetCatalogSnapshot("example.test", ())
    selection = replace(authoring.job, operation=OP_SELECT, target_package_id=None)
    authoring.service.select_target(selection)
    authoring.service.generate(authoring.request)
    assert authoring.calls[0].continuation is None
    assert authoring.calls[1].continuation is None
    assert authoring.calls[1].workspace == authoring.request.workspace
    assert authoring.calls[1].system_prompt is not None
    assert "AICHIVER_CANDIDATE_ROOT" in authoring.calls[1].system_prompt


def test_manual_repair_does_not_resume_the_session_of_the_current_published_commit(authoring, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from aichiver.authoring.state import OP_REPAIR, STATE_SUCCEEDED
    from aichiver.db.models import ApexDomain, AuthoringWorkflow, Base, SiteAiPackage

    engine = create_engine(f"sqlite:///{tmp_path / 'sessions.sqlite'}")
    Base.metadata.create_all(engine, tables=[model.__table__ for model in (ApexDomain, AuthoringWorkflow, SiteAiPackage)])
    sessions = sessionmaker(engine)
    with sessions() as db:
        db.add(ApexDomain(id=3, apex_hostname="example.test", site_ai_package_id=2))
        db.add(SiteAiPackage(id=2, current_commit_oid="a" * 40))
        for job_id, commit in ((90, "a"), (91, "b")):
            db.add(AuthoringWorkflow(id=job_id, conversation_id=job_id, apex_domain_id=3, target_package_id=2, operation=OP_CREATE,
                state=STATE_SUCCEEDED, candidate_commit_oid=commit * 40))
            _write_checkpoint(
                authoring.service._run_root,
                f"job-{job_id}-authoring-source",
                job_id=job_id,
                package_id=2,
                profile=authoring.config,
                state="succeeded",
                session_id=f"source-session-{job_id}",
            )
        db.commit()
    authoring.service._database = sessions
    try:
        job = replace(authoring.job, operation=OP_REPAIR, generation_scene="manual_repair")
        authoring.service.generate(replace(authoring.request, job=job))
        assert authoring.calls[0].continuation is None
        assert authoring.calls[0].session_mode == "new"
    finally:
        engine.dispose()


def test_authoring_audit_keeps_full_context_and_exact_requests(authoring, tmp_path):
    with authoring.service.generation_conversation(authoring.job):
        authoring.service.generate(authoring.request)
        authoring.service.generate(replace(authoring.request,
            validation_feedback=ValidationFeedback("ValueError", "repair this candidate")))
    runner = authoring.service.executor.runner
    runs = sorted(p for p in tmp_path.joinpath("runs").iterdir() if p.is_dir() and not p.name.startswith("."))
    assert len(runs) == 2

    checkpoints = []
    for index, (run, turn) in enumerate(zip(runs, authoring.calls, strict=True), 1):
        run_id = run.name
        assert {"checkpoint.json", "events.jsonl", "artifacts"} <= {path.name for path in run.iterdir()}
        listed = {entry["name"] for entry in runner.list_run_files(run_id)}
        assert {"checkpoint.json", "events.jsonl", "attempt-0001/prompt.txt", "attempt-0001/request.json"} <= listed
        saved = json.loads(runner.read_run_file(run_id, "attempt-0001/request.json")["content"])
        assert runner.read_run_file(run_id, "attempt-0001/prompt.txt")["content"] == turn.prompt
        assert saved["request"]["prompt"] == turn.prompt
        assert saved["request"]["system_prompt"] == turn.system_prompt
        assert saved["request"]["output_schema"] == turn.schema
        assert saved["profile"] == turn.profile.model_dump(mode="json")
        assert saved["request"]["session_id"] == turn.continuation
        assert saved["request"]["cwd"] == str(turn.workspace)
        checkpoint = json.loads(run.joinpath("checkpoint.json").read_text())
        checkpoints.append(checkpoint)
        full_system = checkpoint["request"]["system_prompt"]
        assert (authoring.knowledge / "script-design-principles.md").read_text() in full_system
        assert turn.system_prompt == full_system
        events = [json.loads(line) for line in run.joinpath("events.jsonl").read_text().splitlines()]
        assert any(e["event"] == "attempt_started" for e in events)
        assert events[-1]["event"] == "turn_completed"
        assert all("timestamp" in event for event in events)
    attempts = [attempt for cp in checkpoints for attempt in cp["attempts"]]
    assert len(attempts) == 2
    assert attempts[0]["profile"]["model"] == "model"
    assert sum(attempts[1]["tool_counts"].values()) == 2
    assert sum(a["usage"]["input_tokens"] for a in attempts) == 40
    assert sum(a["usage"]["cached_input_tokens"] for a in attempts) == 10
    assert sum(a["usage"]["output_tokens"] for a in attempts) == 20


def test_fallback_audits_each_final_request_before_invocation(authoring, tmp_path):
    from aichiver.authoring.execution_policy import Scene, default_execution_policy

    policy = default_execution_policy(authoring.config)
    policy.configuration.profiles.append(default_profile("claude").model_copy(update={"id": "fallback"}))
    policy.configuration.scenes[Scene.VALIDATION_REPAIR.value].profiles.append("fallback")
    authoring.service.executor.policy = lambda: policy
    repair = replace(authoring.request, validation_feedback=ValidationFeedback("ValueError", "repair it"))

    with authoring.service.generation_conversation(authoring.job):
        authoring.service.generate(authoring.request)
        runner = authoring.service.executor.runner
        first_run = next(p for p in tmp_path.joinpath("runs").iterdir() if p.is_dir() and not p.name.startswith("."))
        repair_run_id = f"{first_run.name}-t02"

        def inspect_then_fail_once(turn):
            attempt = len(authoring.calls) - 1
            saved = json.loads(runner.read_run_file(repair_run_id, f"attempt-{attempt:04d}/request.json")["content"])
            assert runner.read_run_file(repair_run_id, f"attempt-{attempt:04d}/prompt.txt")["content"] == turn.prompt
            assert saved["profile"] == turn.profile.model_dump(mode="json")
            assert saved["request"]["output_schema"] == turn.schema
            assert saved["request"]["scene"] == Scene.VALIDATION_REPAIR.value
            checkpoint = runner.get_run(repair_run_id)
            assert checkpoint["session_id"] == turn.continuation
            assert checkpoint["attempts"][-1]["profile"] == saved["profile"]
            assert turn.continuation is None
            if attempt == 1:
                return AdapterResult(
                    status="failed",
                    error=ErrorInfo(category="output_invalid", message="invalid output"),
                    elapsed_seconds=0.1,
                )
            full_context = checkpoint["request"]["prompt"]
            assert turn.prompt == full_context
            assert "repair it" in turn.prompt

        authoring.callback = inspect_then_fail_once
        assert authoring.service.generate(repair) == ControlEnvelope.model_validate(authoring.result)

    assert [turn.profile.adapter for turn in authoring.calls] == ["codex", "codex", "claude"]
    for attempt, turn in enumerate(authoring.calls[1:], 1):
        assert runner.read_run_file(repair_run_id, f"attempt-{attempt:04d}/prompt.txt")["content"] == turn.prompt


@pytest.mark.parametrize("audit", [None, "truncated provider event", "unrelated provider event\n"])
def test_checkpoint_recovers_without_provider_events_and_keeps_notes(authoring, audit):
    """Recovery does not depend on a provider-specific audit stream."""

    saved = {}
    job = replace(authoring.job, llm_job_id=19)
    request = replace(authoring.request, job=job)
    run_id = "job-1-authoring-19"
    runner = authoring.service.executor.runner
    run = authoring.service.audit_root / run_id

    def capture_running_checkpoint(turn):
        authoring.adapters[-1].context.on_session("last-thread")
        saved.update(runner.get_run(run_id))

    authoring.callback = capture_running_checkpoint
    authoring.service.generate(replace(request, deadline_monotonic=time.monotonic() + 42))
    assert saved["state"] == "running" and saved["result"] is None
    # Restore the durable snapshot taken during the provider call, as on a process crash,
    # including a legacy removed key to verify resume never re-validates old checkpoints.
    saved["request"]["resume_prompt"] = None
    runner.run_store.save_checkpoint(run_id, saved)
    if audit is not None:
        run.joinpath("events.jsonl").write_text(audit, encoding="utf-8")
    authoring.request.workspace.joinpath("GLOBAL_NOTES.md").write_text(
        "notes from interrupted turn\n", encoding="utf-8"
    )

    seen: dict[str, object] = {}

    def inspect(turn):
        seen["continuation"] = turn.continuation
        seen["system_prompt"] = turn.system_prompt
        seen["prompt"] = turn.prompt
        seen["notes"] = turn.workspace.joinpath("GLOBAL_NOTES.md").read_text()

    from migagent import RECOVERY_PROMPT

    authoring.callback = inspect
    assert authoring.service.generate(request) == ControlEnvelope.model_validate(authoring.result)
    assert seen["continuation"] == "last-thread"
    assert seen["system_prompt"] is None
    assert seen["prompt"] == RECOVERY_PROMPT
    assert seen["notes"] == "notes from interrupted turn\n"
    assert authoring.knowledge.joinpath("global-notes.md").read_text() == (
        "notes from interrupted turn\n"
    )
    resumed = runner.get_run(run_id)
    assert resumed["request"] == saved["request"]
    assert resumed["deadline_at"] == saved["deadline_at"]
    assert [item["state"] for item in resumed["attempts"]] == ["interrupted", "succeeded"]
    assert runner.read_run_file(run_id, "attempt-0002/prompt.txt")["content"] == seen["prompt"]
    assert [cp["run_id"] for cp in runner.list_runs(prefix=run_id)] == [run_id]


@pytest.mark.parametrize("new_config", [
    None,
    default_profile("claude", model="sonnet", effort="high"),
    default_profile("codex", model="different-model", effort="high"),
    default_profile("codex", model="model", effort="max"),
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
        return AdapterResult(status="cancelled", error=ErrorInfo(category="cancelled", message="simulate service shutdown"))

    with service.generation_conversation(authoring.job):
        service.generate(authoring.request)
        authoring.callback = interrupt
        with pytest.raises(AuthoringProcessCancelled):
            service.generate(repair)
    repair_run = next(p for p in service._run_root.iterdir() if p.is_dir() and p.name.endswith("-t02"))
    before = json.loads(repair_run.joinpath("checkpoint.json").read_text())
    assert before["state"] == "cancelled"
    assert before["request"]["metadata"]["phase"] == "repair"
    assert before["request"]["metadata"]["claim_epoch"] == authoring.job.claim_epoch
    assert before["result"]["status"] == "cancelled"
    if new_config is not None:
        authoring.policy = default_execution_policy(new_config, 60)
    authoring.callback = None
    service.generate(authoring.request)
    resumed = authoring.calls[-1]
    assert resumed.continuation is None
    assert "preserve this repair feedback" in resumed.prompt
    assert 0 < resumed.profile.timeout_seconds <= 60
    assert workspace.joinpath("site.py").read_text() == "completed work"
    assert authoring.adapters[-1].name == (new_config or authoring.config).adapter
    succeeded = [
        cp for cp in service.executor.runner.list_runs(limit=20, prefix="job-1-authoring-")
        if (cp.get("result") or {}).get("status") == "succeeded"
    ]
    assert len(succeeded) == 2
    assert sum(a["usage"]["input_tokens"] for cp in succeeded for a in cp["attempts"]) == 40


def test_waiting_run_keeps_prompt_and_new_execution_uses_current_prompt(authoring, monkeypatch):
    from tests.helpers.llm import fake_retry_clock

    executor = authoring.service.executor
    clock, _ = fake_retry_clock(monkeypatch, executor=executor)
    request = replace(authoring.request, job=replace(authoring.job, llm_job_id=21))
    authoring.callback = lambda turn: AdapterResult(
        status="failed", error=ErrorInfo(category="timeout", message="retry"),
    )
    with executor.runner.defer_waits(), pytest.raises(RunDeferred):
        authoring.service.generate(request)

    (authoring.knowledge / "script-design-principles.md").write_text("Updated operator principles")
    clock[0] += 301
    authoring.callback = lambda turn: AdapterResult(
        status="failed", error=ErrorInfo(category="output_invalid", message="stop"), stop_fallback=True,
    )
    with pytest.raises(LLMError):
        authoring.service.generate(request)
    assert authoring.calls[-1].system_prompt == authoring.calls[0].system_prompt
    assert "Updated operator principles" not in authoring.calls[-1].system_prompt

    authoring.callback = None
    authoring.policy = default_execution_policy(default_profile("codex", model="replacement", effort="high"), 60)
    authoring.service.generate(replace(request, job=replace(request.job, llm_job_id=22)))
    assert authoring.calls[-1].profile.model == "replacement"
    assert "Updated operator principles" in authoring.calls[-1].system_prompt


def test_deferred_turn_preserves_notes_baseline_and_reuses_run(authoring, monkeypatch):
    from tests.helpers.llm import fake_retry_clock

    executor = authoring.service.executor
    clock, _ = fake_retry_clock(monkeypatch, executor=executor)
    request = replace(authoring.request, job=replace(authoring.job, llm_job_id=21))

    def wait_for_retry(turn):
        (turn.workspace / "GLOBAL_NOTES.md").write_text("model notes\n")
        return AdapterResult(status="failed", error=ErrorInfo(category="timeout", message="timeout"))

    authoring.callback = wait_for_retry
    with executor.runner.defer_waits(), pytest.raises(RunDeferred) as paused:
        authoring.service.generate(request)
    run_id = paused.value.run_id
    assert run_id == "job-1-authoring-21"
    assert "global-notes-change.json" not in executor.runner.list_artifacts(run_id)
    assert read_shared_global_notes(authoring.knowledge) == "baseline\n"
    (authoring.knowledge / "global-notes.md").write_text("operator notes\n")
    clock[0] += 301
    authoring.callback = None
    authoring.service.generate(request)
    assert read_shared_global_notes(authoring.knowledge) == "operator notes\n"
    assert authoring.service.global_notes_reviews()[0]["conflicted"]
    key, review = next(iter(authoring.service.pending_global_notes_reviews.items()))
    (authoring.knowledge / "global-notes.md").write_text("another update\n")
    with pytest.raises(GlobalNotesConflict):
        authoring.service.decide_global_notes_review(*key, 0, approve=True)
    assert authoring.service.decide_global_notes_review(*key, review.revision, approve=True)
    saved = executor.runner.read_json_artifact(run_id, "global-notes-change.json")
    assert saved["before"] == "baseline\n" and "-baseline\n+model notes\n" in saved["diff"]
    first, second, final = saved["history"]
    assert (first["action"], first["revision"], first["shared"]) == ("conflict", 0, "operator notes\n")
    assert (second["action"], second["revision"], second["shared"]) == ("conflict", 1, "another update\n")
    assert final["action"] == "approved" and final["changed"] and final["shared_sha256"] == saved["after_sha256"]
    assert read_shared_global_notes(authoring.knowledge) == saved["after"] == "model notes\n"
    checkpoints = executor.runner.list_runs(prefix=run_id)
    assert len(checkpoints) == 1 and len(checkpoints[0]["attempts"]) == 2
    assert not any(event["event"] == "turn_failed" for event in executor.runner.read_events(run_id)["events"])


def test_completed_newest_session_never_resurrects_an_older_interruption(authoring):
    old = _write_checkpoint(
        authoring.service._run_root,
        "job-1-authoring-old",
        job_id=1,
        package_id=2,
        profile=authoring.config,
        state="cancelled",
    )
    os.utime(old / "checkpoint.json", (1, 1))
    _write_checkpoint(
        authoring.service._run_root,
        "job-1-authoring-new",
        job_id=1,
        package_id=2,
        profile=authoring.config,
        state="succeeded",
    )
    assert authoring.service._resume_session(authoring.job, "authoring") is None


def test_retryable_failure_retries_the_original_task_in_a_new_session_with_partial_cost(authoring, monkeypatch):
    from tests.helpers.llm import fake_retry_clock

    now, _ = fake_retry_clock(monkeypatch, executor=authoring.service.executor)
    def unavailable(turn):
        authoring.adapters[-1].context.on_session("pending-session")
        return AdapterResult(
            status="failed",
            error=ErrorInfo(category="usage_limit", message="quota"),
            usage={"input_tokens": 7},
            usage_status="partial",
            elapsed_seconds=0.1,
        )

    authoring.callback = unavailable
    with pytest.raises(LLMError):
        authoring.service.generate(authoring.request)
    # Advance past the tripped upstream cooldown before the worker retries the job.
    now[0] += 301
    authoring.callback = None
    authoring.service.generate(authoring.request)
    assert authoring.calls[-1].continuation is None
    assert authoring.calls[-1].prompt == authoring.calls[0].prompt
    runs = sorted(
        (cp for cp in authoring.service.executor.runner.list_runs(limit=10, prefix="job-1-authoring-")),
        key=lambda cp: cp["run_id"],
    )
    assert len(runs) == 2
    assert [sum(a["usage"]["input_tokens"] for a in cp["attempts"]) for cp in runs] == [70, 20]


@pytest.mark.parametrize("timed_out", [False, True])
def test_exhausted_transient_failure_retries_in_a_new_session_with_a_renewed_budget(authoring, monkeypatch, timed_out):
    from tests.helpers.llm import fake_retry_clock

    now, _ = fake_retry_clock(monkeypatch, executor=authoring.service.executor)
    def unavailable(turn):
        authoring.adapters[-1].context.on_session("pending-session")
        return AdapterResult(
            status="failed",
            error=ErrorInfo(category="timeout" if timed_out else "provider_unavailable", message="upstream"),
            usage={"input_tokens": 7},
            usage_status="partial",
            elapsed_seconds=60.0,
        )

    authoring.callback = unavailable
    with pytest.raises(LLMError):
        authoring.service.generate(authoring.request)
    failed_cp = authoring.service.executor.runner.list_runs(limit=5, prefix="job-1-authoring-")[0]
    assert failed_cp["state"] == "failed"
    expected_attempts = 11 if timed_out else 10
    assert len(authoring.calls) == expected_attempts
    now[0] += 301
    authoring.callback = None
    started = time.monotonic()
    authoring.service.generate(authoring.request)
    assert authoring.calls[-1].continuation is None
    assert authoring.calls[-1].deadline >= started + 60
    runs = sorted(
        (cp for cp in authoring.service.executor.runner.list_runs(limit=10, prefix="job-1-authoring-")),
        key=lambda cp: cp["run_id"],
    )
    assert [sum(a["usage"]["input_tokens"] for a in cp["attempts"]) for cp in runs] == [expected_attempts * 7, 20]


def test_job_deadline_bounds_each_turn_and_expired_jobs_do_not_call_the_provider(authoring, monkeypatch):
    now = time.monotonic()
    monkeypatch.setattr("aichiver.authoring.service.time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(authoring.service.executor.runner, "clock", lambda: now)
    authoring.service.generate(authoring.request)
    assert authoring.calls[0].profile.timeout_seconds == 60

    authoring.service.generate(replace(authoring.request, deadline_monotonic=now + 5))
    assert authoring.calls[1].profile.timeout_seconds == 5

    with pytest.raises(TimeoutError, match="deadline"):
        authoring.service.generate(replace(authoring.request, deadline_monotonic=now - 1))
    assert len(authoring.calls) == 2


def test_cancel_reaps_the_active_process_before_finishing_its_session(authoring):
    started = Event()
    pids = []
    authoring.service.notes_turn = lambda *_args, **_kwargs: nullcontext()

    def run(turn):
        def ready(stream, line):
            if stream == "stdout":
                pids.append(int(line.strip()))
                started.set()

        outcome = run_process(
            [sys.executable, "-u", "-c", "import os,time; print(os.getpid()); time.sleep(30)"],
            cwd=str(turn.workspace),
            stdin="",
            timeout_seconds=20,
            environment=os.environ,
            on_line=ready,
            cancel_event=authoring.adapters[-1].context.cancel_event,
        )
        if outcome.status == "cancelled":
            return AdapterResult(status="cancelled", error=ErrorInfo(category="cancelled", message="cancelled"))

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
    with (
        authoring.service.generation_conversation(authoring.job, cancel_event=cancellation),
        pytest.raises(AuthoringProcessCancelled),
    ):
        authoring.service.generate(authoring.request)
    assert not authoring.adapters
    assert not authoring.calls
