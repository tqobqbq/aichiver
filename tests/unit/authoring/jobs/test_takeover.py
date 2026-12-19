import pytest
from migagent import TaskStateError
from sqlalchemy import select

from aichiver.authoring.llm import LLMError
from aichiver.authoring.state import WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import LlmJob, SiteAiPackage


def interrupted(workflow, monkeypatch, *, repair=True):
    job = workflow.begin(repair=repair)

    def fail(request):
        (request.workspace / "old.txt").write_text("unfinished")
        raise LLMError("interrupted", retryable=True)

    with monkeypatch.context() as patch:
        patch.setattr(workflow.generator, "generate", fail)
        with pytest.raises(LLMError):
            workflow.service.run_once(job.job_id)
    assert workflow.workspaces.recovery_available(job.job_id)
    return job


@pytest.mark.parametrize("repair", [True, False])
def test_takeover_waits_for_commit_and_prevents_stale_publication(workflow, monkeypatch, repair):
    first = interrupted(workflow, monkeypatch, repair=repair)
    service = workflow.service
    failed = service.get_workflow_run(first.job_id)
    with workflow.sessions() as db:
        store = AuthoringJobRepository(db)
        # SQLite needs an explicit outer transaction before the first SAVEPOINT.
        db.connection().exec_driver_sql("BEGIN")
        with db.begin_nested():
            if repair:
                store.begin_repair(1, 1)
            else:
                store.begin_apex_workflow(1)
            assert store.get_job(first.job_id).state == "cancelled"
        assert workflow.workspaces.recovery_available(first.job_id)
        db.rollback()
    assert workflow.job(first.job_id).state == "failed"
    assert service.get_workflow_run(first.job_id) == failed
    assert workflow.workspaces.recovery_available(first.job_id)

    second = workflow.begin(repair=repair)
    assert workflow.job(first.job_id).state == "cancelled"
    assert first.job_id not in workflow.workspaces.job_ids()
    cancelled = service.get_workflow_run(first.job_id)
    assert cancelled.state == "cancelled" and cancelled.history == failed.history
    assert cancelled.error == failed.error and cancelled.history[-1].status == "failed"
    assert str(second.job_id) in cancelled.reason
    with workflow.sessions() as db:
        attempts = db.scalars(select(LlmJob).where(LlmJob.workflow_id == first.job_id).order_by(LlmJob.id)).all()
        assert attempts[-1].state == "failed"
    service.run_once(second.job_id)
    service.run_once(second.job_id)
    published = workflow.job(second.job_id)
    assert published.state == "succeeded"
    assert not (workflow.runtime.prepares[-1].source / "old.txt").exists()
    with pytest.raises(WorkflowConflict):
        service.resume_failed(first.job_id)
    with pytest.raises(TaskStateError):
        service.engine.resume(failed.id)
    with workflow.sessions() as db:
        assert db.get(SiteAiPackage, 1).current_commit_oid == published.candidate_commit_oid


def test_discovery_only_supersedes_context_repair_when_it_wins_the_package(workflow, monkeypatch):
    repair = interrupted(workflow, monkeypatch)
    discovery = workflow.begin()
    assert workflow.job(repair.job_id).state == "failed"
    assert workflow.workspaces.recovery_available(repair.job_id)
    workflow.reconcile()
    assert workflow.job(discovery.job_id).target_package_id == 1
    assert workflow.job(repair.job_id).state == "cancelled"
    assert not workflow.workspaces.recovery_available(repair.job_id)


def test_failed_repair_checks_baseline_even_with_retained_workspace(workflow, monkeypatch):
    job = interrupted(workflow, monkeypatch)
    with workflow.sessions() as db:
        db.get(SiteAiPackage, 1).current_commit_oid = "0" * 40
        db.commit()
    with pytest.raises(WorkflowConflict, match="baseline changed"):
        workflow.service.resume_failed(job.job_id)
    assert workflow.job(job.job_id).state == "failed"
    assert workflow.workspaces.recovery_available(job.job_id)


def test_restarting_twice_keeps_each_execution_and_republishes_normally(workflow, monkeypatch):
    job = interrupted(workflow, monkeypatch)
    service = workflow.service
    service.resume_failed(job.job_id)
    workflow.generator.stop = True
    service.run_once(job.job_id)
    workflow.generator.stop = False
    service.engine.resume(f"job-{job.job_id}")
    workflow.reconcile()
    workflow.reconcile()
    assert workflow.job(job.job_id).state == "succeeded"
    history = service.get_workflow_run(job.job_id).history
    assert [step.status for step in history] == ["failed", "failed", "succeeded", "succeeded", "succeeded"]
    assert "interrupted" in history[0].error and "拒绝" in history[1].error
    with workflow.sessions() as db:
        executions = db.scalars(select(LlmJob).where(LlmJob.workflow_id == job.job_id).order_by(LlmJob.id))
        # A refusal is a completed model call and a failed business step.
        assert [row.state for row in executions] == ["failed", "succeeded", "succeeded"]


def test_migagent_rerun_only_replaces_failed_job_after_successful_submission(workflow, monkeypatch):
    first = interrupted(workflow, monkeypatch)
    engine = workflow.service.engine
    task_id = f"job-{first.job_id}"
    failed = engine.update(task_id, profile_id="replacement")
    with pytest.raises(ValueError, match="priority"):
        engine.rerun(task_id, priority=True)
    assert engine.get(task_id) == failed
    assert workflow.workspaces.recovery_available(first.job_id)
    second = engine.rerun(task_id)
    assert second.retry_of == task_id and second.routing["profile_id"] == "replacement"
    assert engine.get(task_id).state == "cancelled"
    assert first.job_id not in workflow.workspaces.job_ids()
    with pytest.raises(TaskStateError):
        engine.update(task_id, profile_id="stale")
    assert engine.get(task_id).history == failed.history
