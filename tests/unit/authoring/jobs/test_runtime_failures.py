from __future__ import annotations
from tests.helpers.routing import route, state

import json

import pytest
from sqlalchemy import select

from aichiver.authoring.generation.terminal import RuntimeRepairEnvelope
from aichiver.authoring.runtime_failures import runtime_failure_handler
from aichiver.authoring.state import STATE_FAILED, STATE_SUCCEEDED, WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, AuthoringWorkflow, SiteAiPackage
from aichiver.packages.contracts import Invocation, PackageCallFailed
from aichiver.packages.source.contracts import RuntimeSnapshot
from site_package_sdk import ProcessUrlRequest


def fail(workflow, *, package_id=1, revision=None):
    request = ProcessUrlRequest(
        url="https://example.com/item/1", url_id=7, apex_domain_id=1, apex_hostname="example.com",
    )
    invocation = Invocation(package_id, "router", "process_url", {"request": request}, url=request.url)
    runtime_failure_handler(workflow.sessions)(
        RuntimeSnapshot(package_id, workflow.workspaces.layout.default_package_root,
                        (revision or workflow.initial) if package_id else "deployment"),
        invocation, PackageCallFailed("AssertionError", "ordering: expected descending; observed ascent", "source-frame"),
    )
    with workflow.sessions() as db:
        jobs = db.scalars(select(AuthoringWorkflow)).all()
        return None if not jobs else AuthoringJobRepository(db).get_job(jobs[0].id)


def test_runtime_error_pauses_current_release_and_preserves_first_evidence(workflow):
    job = fail(workflow)
    assert job.operation == "repair"
    assert json.loads(job.runtime_error)["type"] == "AssertionError"
    assert json.loads(job.runtime_error)["traceback"] == "source-frame"
    assert fail(workflow).job_id == job.job_id
    with workflow.sessions() as db:
        package = db.get(SiteAiPackage, 1)
        assert package.runtime_paused and state(package) == "waiting"
        assert package.current_commit_oid == workflow.initial
        assert route(db.get(ApexDomain, 1)).state == "waiting"
        assert len(db.scalars(select(AuthoringWorkflow)).all()) == 1


def test_resume_uses_released_source_without_committing_candidate_edits(workflow, monkeypatch):
    job = fail(workflow)
    def diagnose(request):
        (request.workspace / "router.py").write_text("candidate_edits_must_not_run = True\n")
        return RuntimeRepairEnvelope(
            action="resume", reason="Observed temporary upstream outage; original rule still holds.", bind_apexes=[],
        )
    monkeypatch.setattr(workflow.generator, "generate", diagnose)
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == STATE_SUCCEEDED
    assert "temporary upstream" in workflow.job(job.job_id).resolution
    assert not workflow.runtime.validations and not workflow.runtime.prepares
    with workflow.sessions() as db:
        package = db.get(SiteAiPackage, 1)
        assert (state(package) == "ready") and not package.runtime_paused
        assert package.current_commit_oid == workflow.initial
        assert not route(db.get(ApexDomain, 1)).binding_pending


@pytest.mark.parametrize("decision", ("failure", "refuse", "cancel"))
def test_unsolved_runtime_failure_stays_paused(workflow, monkeypatch, decision):
    job = fail(workflow)
    if decision == "failure":
        def unavailable(request):
            raise RuntimeError("provider unavailable")
        monkeypatch.setattr(workflow.generator, "generate", unavailable)
        with pytest.raises(RuntimeError, match="provider unavailable"):
            workflow.service.run_once(job.job_id)
        assert workflow.job(job.job_id).state == STATE_FAILED
    elif decision == "refuse":
        workflow.generator.stop = True
        workflow.service.run_once(job.job_id)
    else:
        workflow.service.cancel(job.job_id)
    with workflow.sessions() as db:
        package = db.get(SiteAiPackage, 1)
        assert package.runtime_paused and not (state(package) == "ready")
        assert package.current_commit_oid == workflow.initial


def test_runtime_repair_only_resumes_after_validated_activation(workflow):
    job = fail(workflow)
    workflow.service.run_once(job.job_id)
    candidate = workflow.job(job.job_id)
    assert candidate.state == "publishing"
    with workflow.sessions() as db:
        assert db.get(SiteAiPackage, 1).runtime_paused
        assert not (state(db.get(SiteAiPackage, 1)) == "ready")
    workflow.service.run_once(job.job_id)
    with workflow.sessions() as db:
        package = db.get(SiteAiPackage, 1)
        assert (state(package) == "ready") and not package.runtime_paused
        assert package.current_commit_oid == candidate.candidate_commit_oid
    assert len(workflow.runtime.validations) == len(workflow.runtime.prepares) == 1


def zero_failure(workflow, *, revision="deployment", apex_domain_id=None):
    with workflow.sessions() as db:
        job = AuthoringJobRepository(db).runtime_failure(
            0, revision, apex_domain_id=apex_domain_id,
            context={"type": "AssertionError", "message": "batched unknown failures"},
        )
        db.commit()
        return job


def use_zero(workflow):
    with workflow.sessions() as db:
        db.get(ApexDomain, 1).site_ai_package_id = 0
        db.add(ApexDomain(id=2, apex_hostname="other.example", site_ai_package_id=0))
        db.commit()


def test_deployment_batch_repairs_zero_and_resume_keeps_deployment_active(workflow, monkeypatch):
    use_zero(workflow)
    job = zero_failure(workflow)
    assert job.operation == "repair" and job.target_package_id == 0
    assert zero_failure(workflow, apex_domain_id=2).job_id == job.job_id
    with workflow.sessions() as db:
        assert db.get(ApexDomain, 1).status == ApexDomainStatus.ACTIVE
        assert db.get(ApexDomain, 2).status == ApexDomainStatus.ACTIVE
        package = db.get(SiteAiPackage, 0)
        assert state(package) == "waiting" and not package.runtime_paused
        assert len(db.scalars(select(SiteAiPackage)).all()) == 2

    def resume(request):
        with workflow.sessions() as db:
            package = db.get(SiteAiPackage, 0)
            assert package.runtime_paused and not (state(package) == "ready")
        return RuntimeRepairEnvelope(action="resume", reason="Transient failure.", bind_apexes=[])

    monkeypatch.setattr(workflow.generator, "generate", resume)
    workflow.service.run_once(job.job_id)
    with workflow.sessions() as db:
        apex = db.get(ApexDomain, 1)
        assert apex.status == ApexDomainStatus.ACTIVE and apex.site_ai_package_id == 0
        package = db.get(SiteAiPackage, 0)
        assert (state(package) == "ready") and not package.runtime_paused
        assert package.current_commit_oid is None


def test_package_zero_publishes_in_place_and_next_repair_uses_current_commit(workflow):
    use_zero(workflow)
    deployment_file = workflow.workspaces.layout.default_package_root / "retained.txt"
    deployment_file.write_text("deployment baseline")
    job = zero_failure(workflow)
    workflow.service.run_once(job.job_id)
    candidate = workflow.job(job.job_id)
    assert candidate.state == "publishing"
    first_source = workflow.runtime.validations[-1].source
    assert first_source.joinpath("retained.txt").read_text() == "deployment baseline"
    with workflow.sessions() as db:
        package = db.get(SiteAiPackage, 0)
        assert package.current_commit_oid is None and package.runtime_paused
    workflow.service.run_once(job.job_id)
    with workflow.sessions() as db:
        package = db.get(SiteAiPackage, 0)
        assert package.current_commit_oid == candidate.candidate_commit_oid
        assert (state(package) == "ready") and not package.runtime_paused
        assert db.get(ApexDomain, 1).site_ai_package_id == 0
        assert db.get(ApexDomain, 2).site_ai_package_id == 0
        assert len(db.scalars(select(SiteAiPackage)).all()) == 2
    assert workflow.runtime.validations[-1].package_id == workflow.runtime.prepares[-1].package_id == 0
    assert zero_failure(workflow) is None  # old deployment error cannot pause the new release
    deployment_file.write_text("changed deployment must not become the repair baseline")
    second = zero_failure(workflow, revision=candidate.candidate_commit_oid)
    workflow.service.run_once(second.job_id)
    assert workflow.runtime.validations[-1].source.joinpath("retained.txt").read_text() == "deployment baseline"


def test_cancel_manual_initial_zero_repair_returns_to_deployment(workflow):
    use_zero(workflow)
    with workflow.sessions() as db:
        job = AuthoringJobRepository(db).begin_repair(1, 0)
        db.commit()
    workflow.service.cancel(job.job_id)
    with workflow.sessions() as db:
        package = db.get(SiteAiPackage, 0)
        assert package.current_commit_oid is None and (state(package) == "ready") and not package.runtime_paused


def test_failed_zero_repair_keeps_shared_release_paused(workflow):
    use_zero(workflow)
    job = zero_failure(workflow)
    workflow.generator.stop = True
    workflow.service.run_once(job.job_id)
    with workflow.sessions() as db:
        package = db.get(SiteAiPackage, 0)
        assert package.runtime_paused and not (state(package) == "ready")


def test_zero_batch_does_not_depend_on_an_idle_apex(workflow):
    use_zero(workflow)
    with workflow.sessions() as db:
        unrelated = AuthoringJobRepository(db).begin_apex_workflow(1)
        db.commit()
    job = zero_failure(workflow)
    assert job.job_id != unrelated.job_id
    assert job.apex_domain_id is None and job.target_package_id == 0


def test_stale_failure_does_not_pause_new_release(workflow):
    assert fail(workflow, revision="obsolete") is None
    with workflow.sessions() as db:
        assert (state(db.get(SiteAiPackage, 1)) == "ready")


def test_no_change_resume_is_not_available_after_a_candidate_was_submitted(workflow):
    job = fail(workflow)
    workflow.service.run_once(job.job_id)
    candidate = workflow.job(job.job_id)
    from aichiver.authoring.state import ClaimToken
    with workflow.sessions() as db:
        with pytest.raises(WorkflowConflict, match="unsubmitted"):
            AuthoringJobRepository(db).resume_current(ClaimToken(job.job_id, candidate.claim_epoch), "skip")


def test_runtime_failure_does_not_attach_to_independent_discovery(workflow):
    discovery = workflow.begin()
    with workflow.sessions() as db:
        repair = AuthoringJobRepository(db).runtime_failure(
            1, workflow.initial, apex_domain_id=1,
            context={"type": "AssertionError", "message": "live structure changed"},
        )
        db.commit()
        assert repair.operation == "repair" and repair.target_package_id == 1
        assert repair.job_id != discovery.job_id
        assert db.get(AuthoringWorkflow, discovery.job_id).runtime_error is None
        assert state(db.get(SiteAiPackage, 1)) == "waiting"
        assert route(db.get(ApexDomain, 1)).binding_pending


def test_package_repair_survives_blacklisting_context_apex_and_can_publish(workflow):
    with workflow.sessions() as db:
        db.add(ApexDomain(id=2, apex_hostname="shared.example", site_ai_package_id=1))
        db.commit()
    job = fail(workflow)
    workflow.service.blacklist_apex(1)
    assert workflow.job(job.job_id).state == "queued"
    workflow.service.run_once(job.job_id)
    candidate = workflow.job(job.job_id)
    workflow.service.run_once(job.job_id)
    with workflow.sessions() as db:
        assert db.get(ApexDomain, 1).site_ai_package_id == 0
        assert db.get(ApexDomain, 2).site_ai_package_id == 1
        assert state(db.get(SiteAiPackage, 1)) == "ready"
        assert db.get(SiteAiPackage, 1).current_commit_oid == candidate.candidate_commit_oid


@pytest.mark.parametrize("kind", ["cancel", "timeout", "host"])
@pytest.mark.parametrize("package_id", [0, 1])
def test_host_stop_timeout_and_host_failure_never_create_script_repair(workflow, kind, package_id):
    from aichiver.packages.contracts import PackageCallCancelled, PackageCallTimedOut, HostProcessingError
    from unittest.mock import Mock
    error = {"cancel": PackageCallCancelled, "timeout": PackageCallTimedOut, "host": HostProcessingError}[kind]("intentional host event")
    sessions = Mock(wraps=workflow.sessions)
    runtime_failure_handler(sessions)(
        RuntimeSnapshot(package_id, workflow.workspaces.layout.default_package_root, workflow.initial),
        Invocation(package_id, "router", "process_url"), error,
    )
    sessions.assert_not_called()
    with workflow.sessions() as db:
        assert not db.scalars(select(AuthoringWorkflow)).all()
        assert not db.get(SiteAiPackage, package_id).runtime_paused

def test_resuming_failed_diagnosis_releases_pause_only_at_publication(workflow):
    job = fail(workflow)
    workflow.generator.stop = True
    workflow.service.run_once(job.job_id)
    workflow.generator.stop = False
    task = workflow.service.engine.resume(f"job-{job.job_id}")
    assert task.state == "queued"
    workflow.reconcile()
    candidate = workflow.job(job.job_id)
    assert candidate.state == "publishing" and candidate.runtime_error == job.runtime_error
    with workflow.sessions() as db:
        assert db.get(SiteAiPackage, 1).runtime_paused
    workflow.reconcile()
    assert workflow.job(job.job_id).state == "succeeded"
    with workflow.sessions() as db:
        package = db.get(SiteAiPackage, 1)
        assert not package.runtime_paused and state(package) == "ready"
        assert package.current_commit_oid == candidate.candidate_commit_oid
        assert route(db.get(ApexDomain, 1)).state == "ready"
    history = workflow.service.engine.get(task.id).history
    assert [entry.status for entry in history] == ["failed", "succeeded", "succeeded", "succeeded"]


@pytest.mark.parametrize("package_id", [0, 1])
def test_rerun_with_new_profile_keeps_runtime_diagnosis(workflow, package_id):
    if package_id == 0:
        use_zero(workflow)
        job = zero_failure(workflow)
    else:
        job = fail(workflow)
    workflow.generator.stop = True
    workflow.service.run_once(job.job_id)
    workflow.generator.stop = False
    task = workflow.service.engine.rerun(f"job-{job.job_id}", profile_id="replacement")
    new = workflow.job(task.context["job_id"])
    assert task.routing["profile_id"] == "replacement"
    assert new.job_id != job.job_id and new.llm_job_id != job.llm_job_id
    assert new.runtime_error == job.runtime_error
    assert new.generation_scene == "runtime_diagnosis" and not new.allow_answer
    assert new.target_package_id == package_id
    workflow.service.run_once(new.job_id)
    assert workflow.generator.requests[-1].job.runtime_error == job.runtime_error


def test_rerun_does_not_apply_an_old_failure_to_a_new_release(workflow):
    from migagent import TaskStateError

    job = fail(workflow)
    workflow.generator.stop = True
    workflow.service.run_once(job.job_id)
    with workflow.sessions() as db:
        db.get(SiteAiPackage, 1).current_commit_oid = "0" * 40
        db.commit()
    with pytest.raises(TaskStateError, match="different release"):
        workflow.service.engine.rerun(f"job-{job.job_id}", profile_id="replacement")
    assert workflow.job(job.job_id).state == STATE_FAILED
