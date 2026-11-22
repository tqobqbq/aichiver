from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from aichiver.authoring.generation.terminal import DiscoveryEnvelope
from aichiver.authoring.jobs import WorkflowService
from aichiver.authoring.state import WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import ApexDomain, AuthoringWorkflow, SiteAiPackage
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
    workflow.generator.target = DiscoveryEnvelope(action="wait", package_id=None, apex_id=2, reason="related apex")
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
        candidate_validator=old.candidate_validator,
        repository=workflow.repository, exports=old.exports, workspaces=workflow.workspaces,
        frontend_storage=old.frontend_storage, generator=workflow.generator,
    )
    try:
        assert restarted.run_once(source.job_id) is False
        workflow.generator.target = DiscoveryEnvelope(action="create", package_id=None, apex_id=None, reason="new site")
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
        workflow.generator.target = DiscoveryEnvelope(action="reuse", package_id=candidate.target_package_id, apex_id=None, reason="same site")
        # Resident reconciliation must wake persisted dependencies before filling slots.
        for _ in range(3):  # Wake dependency, run Discovery, then run Authoring.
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
        workflow.generator.target = DiscoveryEnvelope(action="create", package_id=None, apex_id=None, reason="new site")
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
    workflow.generator.target = DiscoveryEnvelope(action="skip", package_id=None, apex_id=None, reason="no relevant source")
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
    workflow.generator.target = DiscoveryEnvelope(action="skip", package_id=None, apex_id=None, reason="no relevant source")
    assert workflow.service.run_once(source.job_id)
    assert len(workflow.generator.discovery) == 2


@pytest.mark.parametrize("apex_id", [1, 3])
def test_invalid_dependency_is_rejected_without_persisting_a_wait(workflow, apex_id):
    source, _ = pair(workflow)
    workflow.generator.target = DiscoveryEnvelope(action="wait", package_id=None, apex_id=apex_id, reason="related apex")
    with pytest.raises(ValueError, match="cycle|no generated package"):
        workflow.service.run_once(source.job_id)
    assert workflow.job(source.job_id).state == "failed"
    assert workflow.job(source.job_id).wait_for_apex_id is None


@pytest.mark.parametrize("availability", ["paused", "unpublished"])
def test_unavailable_cached_reuse_is_cleared_and_rediscovered(workflow, availability):
    with workflow.sessions() as db:
        package = db.get(SiteAiPackage, 1)
        if availability == "paused":
            package.runtime_paused = True
        else:
            package.current_commit_oid = None
        db.commit()
    job = workflow.begin()
    assert workflow.service.run_once(job.job_id)
    deferred = workflow.job(job.job_id)
    assert deferred.state == "queued" and deferred.operation == "select"
    assert deferred.target_package_id is None
    assert "reconsider the target" in deferred.resolution
    assert job.job_id not in workflow.service._selections
    assert not workflow.generator.requests and not workflow.runtime.events
    workflow.generator.target = DiscoveryEnvelope(
        action="create", package_id=None, apex_id=None, reason="use an independent package",
    )
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == "awaiting_review"
    assert workflow.job(job.job_id).operation == "create"
    assert len(workflow.generator.discovery) == 2


def test_paused_repair_writer_keeps_cached_reuse_until_the_writer_settles(workflow):
    with workflow.sessions() as db:
        store = AuthoringJobRepository(db)
        writer = store.runtime_failure(1, workflow.initial, apex_domain_id=1, context={"type": "AssertionError"})
        job = store.begin_apex_workflow(1)
        db.commit()
    assert workflow.service.run_once(job.job_id) is False
    waiting = workflow.job(job.job_id)
    assert waiting.state == "generating" and waiting.target_package_id is None
    assert workflow.service._selections[job.job_id] == workflow.generator.target
    assert len(workflow.generator.discovery) == 1
    with workflow.sessions() as db:
        AuthoringJobRepository(db).finish(writer.job_id, state="failed", reason="repair unavailable")
        db.commit()
    assert workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == "queued"
    assert job.job_id not in workflow.service._selections
    assert len(workflow.generator.discovery) == 1
    workflow.generator.target = DiscoveryEnvelope(
        action="skip", package_id=None, apex_id=None, reason="no usable target",
    )
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == "cancelled"
    assert len(workflow.generator.discovery) == 2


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
        job = db.get(AuthoringWorkflow, source.job_id)
        job.state, job.wait_for_apex_id = state, dependency
        with pytest.raises(IntegrityError, match="ck_authoring_workflows_discovery_dependency"):
            db.flush()
