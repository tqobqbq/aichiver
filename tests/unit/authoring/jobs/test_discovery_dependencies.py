from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from aichiver.authoring.job_models import TargetDecision, TargetKind
from aichiver.authoring.jobs import WorkflowService
from aichiver.authoring.state import WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from aichiver.packages.console.service import SiteAiConsoleService
from aichiver.packages.routing import apex_routes, package_state


def pair(workflow):
    with workflow.sessions() as db:
        db.get(ApexDomain, 1).site_ai_package_id = 0
        db.add_all([
            ApexDomain(id=2, apex_hostname="related.test", site_ai_package_id=0),
            ApexDomain(id=3, apex_hostname="unrelated.test", site_ai_package_id=0),
        ])
        db.flush()
        store = AuthoringJobRepository(db)
        source = store.begin_apex_workflow(1)
        target = store.begin_apex_workflow(2)
        db.commit()
    return source, target


def wait(workflow, source):
    workflow.generator.target = TargetDecision(TargetKind.WAIT, apex_domain_id=2)
    assert workflow.service.run_once(source.job_id)
    return workflow.job(source.job_id)


def test_wait_is_durable_cancelable_and_uses_no_worker_or_package_writer(workflow):
    source, target = pair(workflow)
    waiting = wait(workflow, source)
    assert waiting.state == "waiting_dependency" and waiting.wait_for_apex_id == 2
    assert waiting.target_package_id is None and waiting.operation == "select"
    assert not workflow.generator.requests and not workflow.runtime.events
    assert not workflow.service._running and not workflow.service._selections
    for _ in range(2):
        assert workflow.service.run_once(source.job_id) is False
    assert len(workflow.generator.discovery) == 1
    with workflow.sessions() as db:
        routes = apex_routes(db, ["example.com", "unrelated.test"])
        assert routes["example.com"].state == "waiting"
        assert routes["unrelated.test"].state == "ready"
        assert package_state(db, 0) == "ready"
        with pytest.raises(WorkflowConflict):
            AuthoringJobRepository(db).take_claim(source.job_id)
        console = SiteAiConsoleService(layout=None, exports=None, workflow=workflow.service)
        payload = console.job(db, source.job_id)
        assert payload["wait_for_apex_id"] == 2 and payload["allowed_actions"] == ["cancel"]
    workflow.service.cancel(source.job_id)
    assert workflow.job(source.job_id).wait_for_apex_id is None
    assert workflow.job(source.job_id).state == "cancelled"
    assert workflow.job(target.job_id).state == "queued"


def test_restart_and_publication_rediscover_and_reuse_the_same_package(workflow):
    source, target = pair(workflow)
    wait(workflow, source)
    old = workflow.service
    old.close()
    restarted = WorkflowService(
        session_scope=workflow.sessions, package_runtime=workflow.runtime,
        repository=workflow.repository, exports=old.exports, workspaces=workflow.workspaces,
        frontend_storage=old.frontend_storage, generator=workflow.generator,
    )
    try:
        assert restarted.run_once(source.job_id) is False
        workflow.generator.target = TargetDecision(TargetKind.CREATE)
        restarted.run_once(target.job_id)
        candidate = workflow.job(target.job_id)
        assert candidate.state == "awaiting_review"
        assert restarted.run_once(source.job_id) is False
        restarted.accept(
            target.job_id, expected_commit_oid=candidate.candidate_commit_oid,
            expected_review_epoch=candidate.claim_epoch,
        )
        restarted.run_once(target.job_id)
        assert workflow.job(target.job_id).state == "succeeded"
        workflow.generator.target = TargetDecision(TargetKind.EXISTING, candidate.target_package_id)
        # Resident reconciliation must wake persisted dependencies before filling slots.
        restarted.reconcile()
        for thread in tuple(restarted._threads):
            thread.join(timeout=5)
            assert not thread.is_alive()
        updated = workflow.job(source.job_id)
        assert updated.state == "awaiting_review" and updated.wait_for_apex_id is None
        assert updated.operation == "reuse" and updated.target_package_id == candidate.target_package_id
        assert len([job for job, _ in workflow.generator.discovery if job == source.job_id]) == 2
        restarted.accept(
            source.job_id, expected_commit_oid=updated.candidate_commit_oid,
            expected_review_epoch=updated.claim_epoch,
        )
        restarted.run_once(source.job_id)
        with workflow.sessions() as db:
            assert db.get(ApexDomain, 1).site_ai_package_id == db.get(ApexDomain, 2).site_ai_package_id
    finally:
        restarted.close()


@pytest.mark.parametrize("outcome", ["failed", "cancelled", "rejected", "blacklisted", "deleted"])
def test_terminal_or_removed_target_wakes_waiters_without_repeating_wait(workflow, outcome):
    source, target = pair(workflow)
    wait(workflow, source)
    if outcome == "rejected":
        workflow.generator.target = TargetDecision(TargetKind.CREATE)
        workflow.service.run_once(target.job_id)
        candidate = workflow.job(target.job_id)
        workflow.service.reject(
            target.job_id, expected_commit_oid=candidate.candidate_commit_oid,
            expected_review_epoch=candidate.claim_epoch,
        )
    else:
        with workflow.sessions() as db:
            store = AuthoringJobRepository(db)
            store.finish(target.job_id, state="failed" if outcome == "failed" else "cancelled")
            if outcome == "blacklisted":
                store.blacklist_apex(2)
            elif outcome == "deleted":
                db.delete(db.get(ApexDomain, 2))
            db.commit()
    workflow.generator.target = TargetDecision(TargetKind.NONE)
    assert workflow.service.run_once(source.job_id)
    assert workflow.job(source.job_id).state == "cancelled"
    assert workflow.job(source.job_id).wait_for_apex_id is None
    assert len(workflow.generator.discovery) == (3 if outcome == "rejected" else 2)


def test_target_settles_before_wait_registration_requeues_discovery(workflow):
    source, target = pair(workflow)
    with workflow.sessions() as db:
        AuthoringJobRepository(db).finish(target.job_id, state="failed", reason="provider failure")
        db.commit()
    after = wait(workflow, source)
    assert after.state == "queued" and after.wait_for_apex_id is None
    workflow.generator.target = TargetDecision(TargetKind.NONE)
    assert workflow.service.run_once(source.job_id)
    assert len(workflow.generator.discovery) == 2


@pytest.mark.parametrize("apex_id", [1, 3])
def test_invalid_dependency_is_rejected_without_persisting_a_wait(workflow, apex_id):
    source, _ = pair(workflow)
    workflow.generator.target = TargetDecision(TargetKind.WAIT, apex_domain_id=apex_id)
    with pytest.raises(ValueError, match="cycle|no generated package"):
        workflow.service.run_once(source.job_id)
    assert workflow.job(source.job_id).state == "failed"
    assert workflow.job(source.job_id).wait_for_apex_id is None


def test_dependency_and_wakeup_rollback_remain_recoverable(workflow):
    source, target = pair(workflow)
    with workflow.sessions() as db:
        store = AuthoringJobRepository(db)
        token, _ = store.take_claim(source.job_id)
        store.start_generation(token)
        db.commit()
    with workflow.sessions() as db:
        AuthoringJobRepository(db).wait_for_apex(token, 2)
        db.rollback()
    assert workflow.job(source.job_id).state == "generating"
    with workflow.sessions() as db:
        store = AuthoringJobRepository(db)
        store.wait_for_apex(token, 2)
        db.commit()
        store.finish(target.job_id, state="failed")
        db.commit()
        assert store.wake_dependencies() == 1
        db.rollback()
    assert workflow.job(source.job_id).state == "waiting_dependency"
    with workflow.sessions() as db:
        assert AuthoringJobRepository(db).wake_dependencies() == 1
        db.commit()
    assert workflow.job(source.job_id).state == "queued"


@pytest.mark.parametrize("state,dependency", [("queued", 2), ("waiting_dependency", None), ("waiting_dependency", 1)])
def test_schema_rejects_partial_or_self_dependencies(workflow, state, dependency):
    source, _ = pair(workflow)
    with workflow.sessions() as db:
        job = db.get(LlmJob, source.job_id)
        job.state, job.wait_for_apex_id = state, dependency
        with pytest.raises(IntegrityError, match="ck_llm_jobs_discovery_dependency"):
            db.flush()
