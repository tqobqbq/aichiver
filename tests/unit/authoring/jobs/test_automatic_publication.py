import pytest

from aichiver.authoring.llm import LLMError
from aichiver.authoring.state import WorkflowConflict
from aichiver.db.models import SiteAiPackage
from aichiver.packages.contracts import HostProcessingError


@pytest.mark.parametrize("repair", [False, True])
def test_automatic_publication_uses_the_exact_validated_commit(workflow, repair):
    job = workflow.begin(repair=repair)
    workflow.reconcile()
    if not repair:
        workflow.reconcile()
    candidate = workflow.job(job.job_id)
    assert candidate.state == "publishing"
    assert candidate.llm_job_id is None
    assert len(workflow.runtime.validations) == 1
    assert not workflow.runtime.prepares
    with pytest.raises(WorkflowConflict, match="publishing"):
        workflow.service.cancel(job.job_id)
    workflow.reconcile()
    assert workflow.job(job.job_id).state == "succeeded"
    assert len(workflow.runtime.prepares) == 1
    assert workflow.runtime.prepares[0].revision == workflow.runtime.validations[0].revision == candidate.candidate_commit_oid
    flow = workflow.service.get_workflow_run(job.job_id)
    steps = ["generate", "validate", "publish"]
    assert [entry.step for entry in flow.history] == (steps if repair else ["discovery", *steps])


def test_failed_prepare_requires_fresh_validation_before_publication(workflow):
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    workflow.runtime.prepare_failure = True
    workflow.service.run_once(job.job_id)
    with workflow.sessions() as db:
        assert db.get(SiteAiPackage, 1).current_commit_oid == workflow.initial
    workflow.runtime.prepare_failure = False
    workflow.service.run_once(job.job_id)
    workflow.reconcile()
    assert workflow.job(job.job_id).state == "succeeded"
    revisions = [candidate.revision for candidate in workflow.runtime.validations]
    assert len(set(revisions)) == 2
    assert [candidate.revision for candidate in workflow.runtime.prepares] == revisions


def test_cancelling_failed_repair_discards_workspace_but_keeps_history(workflow, monkeypatch):
    job = workflow.begin(repair=True)
    def fail(request):
        raise LLMError("interrupted", retryable=True)

    monkeypatch.setattr(workflow.generator, "generate", fail)
    with pytest.raises(LLMError):
        workflow.service.run_once(job.job_id)
    assert workflow.workspaces.recovery_available(job.job_id)
    failed = workflow.service.get_workflow_run(job.job_id)
    assert workflow.service.cancel(job.job_id).state == "cancelled"
    assert job.job_id not in workflow.workspaces.job_ids()
    cancelled = workflow.service.get_workflow_run(job.job_id)
    assert cancelled.state == "cancelled"
    assert cancelled.history == failed.history and cancelled.history[-1].status == "failed"
    assert cancelled.error == failed.error
    with pytest.raises(WorkflowConflict):
        workflow.service.resume_failed(job.job_id)

@pytest.mark.parametrize("failure", [HostProcessingError, OSError])
def test_host_activation_failure_revalidates_exact_candidate_on_restart(workflow, monkeypatch, failure):
    job = workflow.begin(repair=True)
    workflow.service.run_once(job.job_id)
    candidate = workflow.job(job.job_id).candidate_commit_oid
    def unavailable(*args, **kwargs):
        raise failure("host unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(workflow.runtime, "prepare", unavailable)
        with pytest.raises(failure):
            workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == "failed"
    assert workflow.service.resume_failed(job.job_id).state == "validating"
    workflow.reconcile()
    workflow.reconcile()
    assert workflow.job(job.job_id).state == "succeeded"
    assert len(workflow.generator.requests) == 1
    assert [item.revision for item in workflow.runtime.validations] == [candidate, candidate]
    assert workflow.runtime.prepares[0].revision == candidate


def test_repeated_prepare_failure_for_unchanged_commit_stops_repair_loop(workflow, monkeypatch):
    job = workflow.begin(repair=True)
    generate = workflow.generator.generate
    def unchanged(request):
        result = generate(request)
        (request.workspace / "router.py").write_text("def select(url, function_name, kwargs): return None\n")
        return result

    monkeypatch.setattr(workflow.generator, "generate", unchanged)
    workflow.runtime.prepare_failure = True
    workflow.service.run_once(job.job_id)
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).generation_scene == "activation_repair"
    workflow.service.run_once(job.job_id)
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == "failed"
    assert len(workflow.generator.requests) == 2
    assert workflow.workspaces.recovery_available(job.job_id)
    workflow.runtime.prepare_failure = False
    monkeypatch.setattr(workflow.generator, "generate", generate)
    assert workflow.service.resume_failed(job.job_id).state == "queued"
    workflow.reconcile()
    workflow.reconcile()
    assert len(workflow.generator.requests) == 3
    assert workflow.job(job.job_id).state == "succeeded"


def test_queued_task_is_visible_and_cancellable_before_first_dispatch(workflow):
    job = workflow.begin()
    engine = workflow.service.engine
    task = engine.get(f"job-{job.job_id}")
    assert task.state == "queued" and task.current_step == "discovery"
    assert task.resource_key == "apex:1"
    assert engine.cancel(task.id).state == "cancelled"
    workflow.reconcile()
    assert workflow.job(job.job_id).state == "cancelled"
    assert not workflow.generator.discovery


def test_loss_of_worker_immediately_after_publication_leaves_a_complete_task(workflow, monkeypatch):
    class WorkerLost(BaseException):
        pass

    job = workflow.begin(repair=True)
    workflow.service.run_once(job.job_id)
    prepare = workflow.runtime.prepare

    def stop_after_commit(*args, **kwargs):
        prepare(*args, **kwargs)
        raise WorkerLost

    monkeypatch.setattr(workflow.runtime, "prepare", stop_after_commit)
    with pytest.raises(WorkerLost):
        workflow.service.run_once(job.job_id)

    task = workflow.service.get_workflow_run(job.job_id)
    published = workflow.job(job.job_id)
    assert task.state == published.state == "succeeded"
    assert task.history[-1].step == "publish"
    with workflow.sessions() as db:
        assert db.get(SiteAiPackage, 1).current_commit_oid == published.candidate_commit_oid
    workflow.reconcile()
    assert len(workflow.runtime.prepares) == 1


def test_rollback_after_activation_discards_the_provisional_success(workflow, monkeypatch):
    job = workflow.begin(repair=True)
    service = workflow.service
    service.run_once(job.job_id)

    def rollback(snapshot, *, before_commit, **kwargs):
        with workflow.sessions() as db:
            before_commit(db)
            with service.workflow_store.in_transaction(db):
                assert service.get_workflow_run(job.job_id).state == "succeeded"
            db.rollback()
        raise ValueError("rolled back after activation")

    with monkeypatch.context() as patch:
        patch.setattr(workflow.runtime, "prepare", rollback)
        with pytest.raises(ValueError, match="rolled back after activation"):
            service.run_once(job.job_id)
    task = service.get_workflow_run(job.job_id)
    assert task.state == workflow.job(job.job_id).state == "failed"
    assert task.current_step == "publish"
    assert [step.status for step in task.history] == ["succeeded", "succeeded", "failed"]
    with workflow.sessions() as db:
        assert db.get(SiteAiPackage, 1).current_commit_oid == workflow.initial
    assert service.resume_failed(job.job_id).state == "validating"
    service.run_once(job.job_id)
    service.run_once(job.job_id)
    task = service.get_workflow_run(job.job_id)
    assert task.state == "succeeded"
    assert sum((step.transition or {}).get("kind") == "done" for step in task.history) == 1
    assert len(workflow.generator.requests) == 1


def test_lost_failure_commit_ack_cannot_restart_a_failed_job(workflow, monkeypatch):
    from aichiver.authoring.job_models import CoordinationCommitOutcomeUnknown
    from aichiver.authoring.store import AuthoringJobRepository

    job = workflow.begin(repair=True)
    workflow.generator.stop = True
    finish = AuthoringJobRepository.finish
    commit = workflow.sessions.class_.commit

    def mark_failure(store, *args, **kwargs):
        result = finish(store, *args, **kwargs)
        store.db.info["lose_ack"] = True
        return result

    def lose_ack(db):
        commit(db)
        if db.info.pop("lose_ack", False):
            raise ConnectionError("lost confirmation")

    with monkeypatch.context() as patch:
        patch.setattr(AuthoringJobRepository, "finish", mark_failure)
        patch.setattr(workflow.sessions.class_, "commit", lose_ack)
        with pytest.raises(CoordinationCommitOutcomeUnknown):
            workflow.service.run_once(job.job_id)

    workflow.reconcile()
    task = workflow.service.get_workflow_run(job.job_id)
    assert task.state == workflow.job(job.job_id).state == "failed"
    assert len(task.history) == len(workflow.generator.requests) == 1
    assert not workflow.runtime.blocked


def test_checkpoint_write_failure_never_requests_a_script_rewrite(workflow, monkeypatch):
    job = workflow.begin(repair=True)
    service = workflow.service
    service.run_once(job.job_id)
    candidate = workflow.job(job.job_id).candidate_commit_oid
    save = service.workflow_store.save_task

    def fail_publication(task):
        if task.state == "succeeded":
            raise OSError("checkpoint unavailable")
        return save(task)

    with monkeypatch.context() as patch:
        patch.setattr(service.workflow_store, "save_task", fail_publication)
        with pytest.raises(HostProcessingError, match="checkpoint unavailable"):
            service.run_once(job.job_id)
    task = service.get_workflow_run(job.job_id)
    assert task.state == workflow.job(job.job_id).state == "failed"
    assert task.history[-1].step == "publish"
    with workflow.sessions() as db:
        assert db.get(SiteAiPackage, 1).current_commit_oid == workflow.initial

    assert service.engine.resume(task.id).current_step == "validate"
    workflow.reconcile()
    workflow.reconcile()
    assert workflow.job(job.job_id).state == "succeeded"
    assert [item.revision for item in workflow.runtime.validations] == [candidate, candidate]
    assert len(workflow.generator.requests) == 1
