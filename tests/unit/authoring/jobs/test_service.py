from __future__ import annotations
from tests.helpers.routing import route, state
import time
import pytest
from sqlalchemy import select, text
from aichiver.db.models import ApexDomain, AuthoringWorkflow, SiteAiPackage
from aichiver.authoring.generation.terminal import DiscoveryEnvelope


def test_discovery_blacklist_finishes_without_generating_and_prevents_reauthoring(workflow):
    from aichiver.authoring.store import AuthoringJobRepository
    from aichiver.authoring.state import WorkflowConflict
    from aichiver.db.models import ApexBlacklistEntry, ApexDomain
    import pytest

    env = workflow
    reason = "Observed technical reference has no topic pages or useful discovery paths."
    env.generator.target = DiscoveryEnvelope(action="blacklist", package_id=None, apex_id=None, reason=reason)
    job = env.begin()
    assert env.service.run_once(job.job_id)
    ended = env.job(job.job_id)
    assert ended.state == "cancelled" and reason in ended.resolution
    assert not env.generator.requests and not env.runtime.validations
    with env.sessions() as db:
        apex = db.get(ApexDomain, 1)
        assert db.get(ApexBlacklistEntry, 1) is not None
        assert apex.site_ai_package_id == 0 and not route(apex).binding_pending
        assert route(apex).pending_package_id is None
        apex.success_count = 100
        assert AuthoringJobRepository(db).maybe_create_automatic(apex) is None
        with pytest.raises(WorkflowConflict, match="blacklisted"):
            AuthoringJobRepository(db).begin_apex_workflow(1)


def test_blacklist_api_cancels_candidate_and_rebinds_without_altering_shared_package(workflow):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from aichiver.api.domains import router
    from aichiver.api.deps import db_session
    from aichiver.api.packages.dependencies import console_service
    from aichiver.db.models import ApexDomain, ApexBlacklistEntry, SiteAiPackage
    from types import SimpleNamespace

    env = workflow
    job = env.begin()
    env.service.run_once(job.job_id)
    assert env.job(job.job_id).state == "awaiting_review"
    app = FastAPI()
    app.include_router(router)
    def session():
        with env.sessions() as db:
            yield db
    app.dependency_overrides[db_session] = session
    app.dependency_overrides[console_service] = lambda: SimpleNamespace(workflow=env.service)
    with TestClient(app) as client:
        response = client.post('/api/domains/1/blacklist')
        assert response.status_code == 200, response.text
        assert response.json()['site_ai_package_id'] == 0
        assert client.get('/api/domains').json()['items'][0]['blacklisted'] is True
        assert env.job(job.job_id).state == 'cancelled'
        with env.sessions() as db:
            apex = db.get(ApexDomain, 1)
            assert apex.site_ai_package_id == 0 and not route(apex).binding_pending
            assert db.get(SiteAiPackage, 1).current_commit_oid == env.initial
            assert (state(db.get(SiteAiPackage, 1)) == "ready")
            assert db.get(ApexBlacklistEntry, 1) is not None
        assert client.post('/api/domains/1/blacklist').status_code == 200
        assert client.delete('/api/domains/1/blacklist').status_code == 200
        assert client.get('/api/domains').json()['items'][0]['blacklisted'] is False
        assert client.post('/api/domains/999/blacklist').status_code == 404
from aichiver.authoring.state import WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository


def test_refusal_reason_survives_cleanup_and_is_visible_in_console_payloads(workflow):
    from aichiver.packages.console.service import SiteAiConsoleService

    workflow.generator.stop = True
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    result = workflow.job(job.job_id)
    assert result.state == "failed"
    assert result.resolution == "模型拒绝生成：No verifiable source is available."
    assert result.candidate_commit_oid is None
    assert workflow.runtime.blocked == set()
    assert not workflow.runtime.validations
    console = SiteAiConsoleService(layout=None, exports=None, workflow=workflow.service)
    with workflow.sessions() as db:
        assert console.job(db, job.job_id)["resolution"] == result.resolution
        assert console.list_jobs(db, before_id=None, limit=20).rows[0]["resolution"] == result.resolution
        # A later terminal cleanup cannot overwrite the first outcome.
        repeated = AuthoringJobRepository(db).finish(job.job_id, state="failed", reason="later")
        assert repeated.resolution == result.resolution
        assert (state(db.get(SiteAiPackage, 1)) == "ready")
        assert not route(db.get(ApexDomain, 1)).binding_pending


def test_existing_authoring_drains_before_inactive_and_retains_boundary_until_reject(
    workflow,
):
    env = workflow
    initial = env.begin()
    assert initial.state == "queued"
    env.service.run_once(initial.job_id)
    review = env.job(initial.job_id)
    assert review.state == "awaiting_review"
    assert env.runtime.events == [("drain", 1, "waiting")]
    assert env.runtime.blocked == {1}
    assert env.lifecycle.validations[0].revision == review.candidate_commit_oid
    assert env.lifecycle.validations[0].source != env.generator.requests[0].workspace
    result = env.service.reject(
        review.job_id,
        expected_commit_oid=review.candidate_commit_oid,
        expected_review_epoch=review.claim_epoch,
    )
    assert result.state == "rejected"
    assert env.runtime.blocked == set()
    with env.sessions() as db:
        package = db.get(SiteAiPackage, 1)
        assert (state(package) == "ready") and package.current_commit_oid == env.initial
        apex = db.get(ApexDomain, 1)
        assert (
            not route(apex).binding_pending and route(apex).pending_package_id is None
        )


def test_modify_reuses_drain_and_requires_new_exact_review(workflow):
    env = workflow
    job = env.begin()
    env.service.run_once(job.job_id)
    before = env.job(job.job_id)
    env.service.modify(
        job.job_id,
        instruction="improve discovery",
        expected_commit_oid=before.candidate_commit_oid,
        expected_review_epoch=before.claim_epoch,
    )
    env.service.run_once(job.job_id)
    after = env.job(job.job_id)
    assert (
        after.state == "awaiting_review"
        and after.candidate_commit_oid != before.candidate_commit_oid
    )
    assert env.runtime.events == [("drain", 1, "waiting")]
    with pytest.raises(WorkflowConflict, match="review identity"):
        env.service.accept(
            job.job_id,
            expected_commit_oid=before.candidate_commit_oid,
            expected_review_epoch=before.claim_epoch,
        )
    assert env.job(job.job_id).state == "awaiting_review"


@pytest.mark.parametrize("acknowledgement_lost", [False, True])
def test_activation_commits_exact_review_and_readback_recovers_lost_ack(
    workflow, acknowledgement_lost
):
    env = workflow
    job = env.begin()
    env.service.run_once(job.job_id)
    review = env.job(job.job_id)
    env.lifecycle.acknowledgement_lost = acknowledgement_lost
    env.service.accept(
        job.job_id,
        expected_commit_oid=review.candidate_commit_oid,
        expected_review_epoch=review.claim_epoch,
    )
    env.service.run_once(job.job_id)
    assert env.job(job.job_id).state == "succeeded"
    assert env.lifecycle.prepares[0].revision == review.candidate_commit_oid
    assert env.runtime.events == [("drain", 1, "waiting"), ("release", 1)]
    with env.sessions() as db:
        package = db.get(SiteAiPackage, 1)
        assert (
            (state(package) == "ready")
            and package.current_commit_oid == review.candidate_commit_oid
        )
        assert db.scalar(text("SELECT count(*) FROM lifecycle_effects")) == 1


def test_prepare_rollback_keeps_old_source_inactive_for_revision_and_new_review(
    workflow,
):
    env = workflow
    job = env.begin()
    env.service.run_once(job.job_id)
    review = env.job(job.job_id)
    env.service.accept(
        job.job_id,
        expected_commit_oid=review.candidate_commit_oid,
        expected_review_epoch=review.claim_epoch,
    )
    env.lifecycle.prepare_failure = True
    env.service.run_once(job.job_id)
    assert env.job(job.job_id).state == "generating"
    assert env.runtime.blocked == {1}
    with env.sessions() as db:
        assert db.get(SiteAiPackage, 1).current_commit_oid == env.initial
        assert db.scalar(text("SELECT count(*) FROM lifecycle_effects")) == 0
    env.service.cancel(job.job_id)
    assert env.job(job.job_id).state == "cancelled"
    assert env.runtime.blocked == set()


def test_validation_feedback_is_returned_to_same_workspace(workflow):
    env = workflow
    env.lifecycle.validation_failures = 1
    job = env.begin()
    deadline = time.monotonic() + 30
    env.service.run_once(job.job_id, deadline_monotonic=deadline)
    first, second = env.generator.requests
    assert first.workspace == second.workspace
    assert first.validation_feedback is None
    assert "candidate trial needs repair" in second.validation_feedback.message
    assert all(
        request.deadline_monotonic == deadline for request in env.generator.requests
    )
    assert env.generator.discovery == [(job.job_id, deadline)]
    assert env.job(job.job_id).state == "awaiting_review"


def test_repair_skips_discovery_and_cancel_restores_current_source(workflow):
    env = workflow
    job = env.begin(repair=True)
    env.service.run_once(job.job_id)
    assert env.generator.discovery == []
    env.service.cancel(job.job_id)
    with env.sessions() as db:
        assert (state(db.get(SiteAiPackage, 1)) == "ready")
    assert env.job(job.job_id).state == "cancelled"


def test_new_package_is_inactive_without_an_old_cell_to_drain(workflow):
    env = workflow
    env.generator.target = DiscoveryEnvelope(action="create", package_id=None, apex_id=None, reason="new site")
    job = env.begin()
    env.service.run_once(job.job_id)
    review = env.job(job.job_id)
    assert review.operation == "create"
    assert env.runtime.events == []
    with env.sessions() as db:
        assert not (state(db.get(SiteAiPackage, review.target_package_id)) == "ready")
        assert (state(db.get(SiteAiPackage, 1)) == "ready")


def test_shutdown_preserves_durable_inactive_update(workflow):
    env = workflow
    job = env.begin()
    env.service.run_once(job.job_id)
    env.service.close()
    assert env.runtime.blocked == set()
    with env.sessions() as db:
        assert not (state(db.get(SiteAiPackage, 1)) == "ready")
    assert env.job(job.job_id).state == "awaiting_review"


def test_automatic_authoring_and_counter_are_one_transaction(workflow):
    env = workflow
    with env.sessions() as db:
        apex = db.get(ApexDomain, 1)
        apex.success_count = 1
        assert AuthoringJobRepository(db).maybe_create_automatic(apex) is None
        apex.failure_count = 1
        created = AuthoringJobRepository(db).maybe_create_automatic(apex)
        assert created.state == "queued" and apex.automatic_authoring_count == 1
        assert AuthoringJobRepository(db).maybe_create_automatic(apex) is None
        db.rollback()
    with env.sessions() as db:
        assert db.get(ApexDomain, 1).automatic_authoring_count == 0
        assert db.scalar(select(AuthoringWorkflow.id)) is None


def test_delete_rejects_current_apex_after_draining_then_restores_callability(workflow):
    env = workflow
    with pytest.raises(WorkflowConflict, match="current apex"):
        env.service.delete_package(1)
    assert env.runtime.events == [("drain", 1, "ready"), ("release", 1)]
    with env.sessions() as db:
        assert (state(db.get(SiteAiPackage, 1)) == "ready")


def test_delete_unreferenced_package_cleans_facts_after_drain(workflow):
    env = workflow
    with env.sessions() as db:
        db.get(ApexDomain, 1).site_ai_package_id = 0
        db.commit()
    assert env.service.delete_package(1) == {"package_id": 1, "deleted": True}
    with env.sessions() as db:
        assert db.get(SiteAiPackage, 1) is None
    assert env.runtime.events == [("drain", 1, "ready"), ("release", 1)]
    assert env.repository.revision_refs(1) == []


def test_cache_cleanup_failure_does_not_undo_deleted_package(workflow, monkeypatch):
    env = workflow
    with env.sessions() as db:
        db.get(ApexDomain, 1).site_ai_package_id = 0
        db.commit()

    def unavailable(_):
        raise OSError("cache is unavailable")

    monkeypatch.setattr(env.service.exports, "discard_package", unavailable)
    assert env.service.delete_package(1)["deleted"]
    with env.sessions() as db:
        assert db.get(SiteAiPackage, 1) is None
    assert not env.runtime.blocked


def test_cancel_interrupts_generation_before_restoring_old_package(
    workflow, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    env = workflow
    started, cancelled = Event(), Event()
    finishes, discards = [], []
    finish = AuthoringJobRepository.finish
    discard = env.workspaces.discard_job

    def finish_once(store, job_id, **kwargs):
        finishes.append(job_id)
        return finish(store, job_id, **kwargs)

    def discard_once(job_id):
        discards.append(job_id)
        return discard(job_id)

    def blocking_turn(request):
        started.set()
        assert cancelled.wait(5)
        with env.sessions() as db:
            assert db.get(AuthoringWorkflow, request.job.job_id).state == "cancelling"
            assert (state(db.get(SiteAiPackage, 1)) == "ready") is False
        raise RuntimeError("authoring turn cancelled")

    monkeypatch.setattr(env.generator, "generate", blocking_turn)
    monkeypatch.setattr(env.generator, "cancel", lambda job_id: cancelled.set())
    monkeypatch.setattr(AuthoringJobRepository, "finish", finish_once)
    monkeypatch.setattr(env.workspaces, "discard_job", discard_once)
    job = env.begin()
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(env.service.run_once, job.job_id)
        assert started.wait(5)
        before = time.monotonic()
        result = env.service.cancel(job.job_id)
        assert time.monotonic() - before < 2
        assert running.result(timeout=2)
    assert result.state == "cancelled"
    with env.sessions() as db:
        assert (state(db.get(SiteAiPackage, 1)) == "ready")
        assert not route(db.get(ApexDomain, 1)).binding_pending
    assert not env.runtime.blocked
    assert finishes == discards == [job.job_id]
    assert env.runtime.events == [("drain", 1, "waiting"), ("release", 1)]


@pytest.mark.parametrize("failure", ["finish", "commit_ack", "cleanup"])
def test_cancel_recovers_failed_worker_settlement(workflow, monkeypatch, failure):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from aichiver.authoring.job_models import CoordinationCommitOutcomeUnknown

    env = workflow
    started, cancelled = Event(), Event()
    finishes, discards = [], []
    finish = AuthoringJobRepository.finish
    commit = env.sessions.class_.commit
    discard = env.workspaces.discard_job

    def blocking_turn(request):
        started.set()
        assert cancelled.wait(5)
        with env.sessions() as db:
            assert not (state(db.get(SiteAiPackage, 1)) == "ready")
        raise RuntimeError("authoring turn cancelled")

    def interrupted_finish(store, job_id, **kwargs):
        finishes.append(job_id)
        if len(finishes) == 1 and failure == "finish":
            raise RuntimeError("finish temporarily unavailable")
        result = finish(store, job_id, **kwargs)
        if len(finishes) == 1 and failure == "commit_ack":
            store.db.info["lose_cancel_ack"] = True
        return result

    def interrupted_commit(db):
        commit(db)
        if db.info.pop("lose_cancel_ack", False):
            raise ConnectionError("commit acknowledgement lost")

    def interrupted_discard(job_id):
        discards.append(job_id)
        if len(discards) == 1 and failure == "cleanup":
            raise OSError("workspace temporarily unavailable")
        return discard(job_id)

    monkeypatch.setattr(env.generator, "generate", blocking_turn)
    monkeypatch.setattr(env.generator, "cancel", lambda job_id: cancelled.set())
    monkeypatch.setattr(AuthoringJobRepository, "finish", interrupted_finish)
    monkeypatch.setattr(env.sessions.class_, "commit", interrupted_commit)
    monkeypatch.setattr(env.workspaces, "discard_job", interrupted_discard)
    job = env.begin()
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(env.service.run_once, job.job_id)
        assert started.wait(5)
        result = env.service.cancel(job.job_id)
        if failure == "cleanup":
            assert running.result(timeout=2)
        else:
            error = CoordinationCommitOutcomeUnknown if failure == "commit_ack" else RuntimeError
            with pytest.raises(error):
                running.result(timeout=2)

    assert result.state == "cancelled"
    assert len(finishes) == (1 if failure == "cleanup" else 2)
    assert len(discards) == (2 if failure == "cleanup" else 1)
    assert env.runtime.events == [("drain", 1, "waiting"), ("release", 1)]
    assert not env.repository.job_claim_refs(job.job_id)
    assert not env.workspaces.layout.candidate(job.job_id).exists()
    with env.sessions() as db:
        assert (state(db.get(SiteAiPackage, 1)) == "ready")
        assert db.get(SiteAiPackage, 1).current_commit_oid == env.initial
        assert not route(db.get(ApexDomain, 1)).binding_pending


@pytest.mark.parametrize("restore_drain", [False, True])
def test_reconcile_only_rereads_review_when_restoring_its_drain(
    workflow, monkeypatch, restore_drain,
):
    env = workflow
    job = env.begin()
    env.service.run_once(job.job_id)
    if restore_drain:
        env.service._release_drain(job.job_id)
    events = len(env.runtime.events)

    reads = []
    get_job = AuthoringJobRepository.get_job

    def read_job(store, job_id):
        reads.append(job_id)
        return get_job(store, job_id)

    def unnecessary_run(*args, **kwargs):
        pytest.fail("stable review does not use the synchronous runner")

    monkeypatch.setattr(AuthoringJobRepository, "get_job", read_job)
    monkeypatch.setattr(env.service, "run_once", unnecessary_run)
    env.reconcile()
    env.reconcile()
    assert env.runtime.blocked == {1}
    assert len(env.runtime.events) == events + int(restore_drain)
    assert reads == ([job.job_id] if restore_drain else [])


def test_reconcile_finishes_cancel_that_committed_before_process_exit(workflow):
    env = workflow
    job = env.begin()
    env.service.run_once(job.job_id)
    with env.sessions() as db:
        AuthoringJobRepository(db).request_cancel(job.job_id)
        db.commit()
    assert env.job(job.job_id).state == "cancelling"
    env.reconcile()
    with env.sessions() as db:
        assert (state(db.get(SiteAiPackage, 1)) == "ready")
        assert not route(db.get(ApexDomain, 1)).binding_pending
    assert not env.runtime.blocked


def test_reconcile_releases_a_drain_after_terminal_commit_acknowledgement_loss(
    workflow,
):
    env = workflow
    job = env.begin()
    env.service.run_once(job.job_id)
    review = env.job(job.job_id)
    # The review transaction committed, but the caller did not receive its ACK.
    with env.sessions() as db:
        AuthoringJobRepository(db).review(
            job.job_id,
            action="reject",
            expected_commit_oid=review.candidate_commit_oid,
            expected_review_epoch=review.claim_epoch,
        )
        db.commit()
    assert env.runtime.blocked == {1}
    env.reconcile()
    assert env.job(job.job_id).state == "rejected"
    assert not env.runtime.blocked
    with env.sessions() as db:
        assert (state(db.get(SiteAiPackage, 1)) == "ready")


def test_generator_stop_restores_package_after_conversation_exit(workflow, monkeypatch):
    from contextlib import contextmanager

    env = workflow
    env.generator.stop = True
    exited = []

    @contextmanager
    def conversation(job, *, cancel_event=None):
        try:
            yield
        finally:
            with env.sessions() as db:
                assert not (state(db.get(SiteAiPackage, 1)) == "ready")
            assert env.runtime.blocked == {1}
            exited.append(True)

    monkeypatch.setattr(env.generator, "generation_conversation", conversation)
    job = env.begin()
    env.service.run_once(job.job_id)
    assert exited == [True]
    assert env.job(job.job_id).state == "failed"
    with env.sessions() as db:
        assert (state(db.get(SiteAiPackage, 1)) == "ready")
    assert not env.runtime.blocked


def test_terminal_stale_review_does_not_drain_current_package(workflow):
    env = workflow
    job = env.begin()
    env.service.run_once(job.job_id)
    review = env.job(job.job_id)
    env.service.reject(
        job.job_id,
        expected_commit_oid=review.candidate_commit_oid,
        expected_review_epoch=review.claim_epoch,
    )
    before = tuple(env.runtime.events)
    with pytest.raises(WorkflowConflict, match="review identity"):
        env.service.accept(
            job.job_id,
            expected_commit_oid=review.candidate_commit_oid,
            expected_review_epoch=review.claim_epoch,
        )
    assert tuple(env.runtime.events) == before
    assert not env.runtime.blocked


def test_shutdown_signals_generation_and_leaves_job_resumable(workflow, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    env = workflow
    started, stopped = Event(), Event()

    def blocking_turn(request):
        started.set()
        assert stopped.wait(5)
        raise RuntimeError("service stopping")

    monkeypatch.setattr(env.generator, "generate", blocking_turn)
    monkeypatch.setattr(env.generator, "cancel", lambda job_id: stopped.set())
    job = env.begin()
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(env.service.run_once, job.job_id)
        assert started.wait(5)
        env.service.request_stop()
        assert running.result(timeout=2)
    env.service.close()
    assert env.job(job.job_id).state == "generating"
    with env.sessions() as db:
        assert not (state(db.get(SiteAiPackage, 1)) == "ready")
        assert route(db.get(ApexDomain, 1)).binding_pending
    with pytest.raises(WorkflowConflict, match="closed"):
        env.service.run_once(job.job_id)
    assert not env.runtime.blocked


def test_run_deadline_includes_waiting_for_another_authoring_turn(
    workflow, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    env = workflow
    started, stopped = Event(), Event()

    def blocking_turn(request):
        started.set()
        assert stopped.wait(5)
        raise RuntimeError("authoring cancelled")

    monkeypatch.setattr(env.generator, "generate", blocking_turn)
    monkeypatch.setattr(env.generator, "cancel", lambda job_id: stopped.set())
    job = env.begin()
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(env.service.run_once, job.job_id)
        assert started.wait(5)
        with pytest.raises(TimeoutError, match="while waiting"):
            env.service.run_once(job.job_id, deadline_monotonic=time.monotonic() + 0.02)
        env.service.cancel(job.job_id)
        assert running.result(timeout=2)


@pytest.mark.parametrize(
    ("failure", "acknowledgement_lost", "registered"),
    [
        (False, False, True),
        (False, True, True),
        (True, False, True),
        (False, False, False),
    ],
)
def test_publication_reclaims_only_noncurrent_frontend_bytes(
    workflow,
    tmp_path,
    monkeypatch,
    failure,
    acknowledgement_lost,
    registered,
):
    from aichiver.packages.frontend.materialize import FrontendRegistrationIdentity

    env = workflow
    browser = tmp_path / "old-browser" / "frontend"
    browser.mkdir(parents=True)
    (browser / "index.html").write_text("old")
    env.service.frontend_storage.materialize(
        package_id=1,
        source_root=browser.parent,
        registration=FrontendRegistrationIdentity("console", "frontend"),
        package_revision=env.initial,
    )
    with env.sessions() as db:
        package = db.get(SiteAiPackage, 1)
        package.frontend_registered_name = "console"
        db.commit()
    generate = env.generator.generate

    def frontend_candidate(request):
        result = generate(request)
        if registered:
            (request.workspace / "frontend.json").write_text(
                '{"name":"console","static_root":"frontend"}'
            )
            target = request.workspace / "frontend"
            target.mkdir(exist_ok=True)
            (target / "index.html").write_text("new")
        return result

    monkeypatch.setattr(env.generator, "generate", frontend_candidate)
    job = env.begin()
    env.service.run_once(job.job_id)
    review = env.job(job.job_id)
    env.service.accept(
        job.job_id,
        expected_commit_oid=review.candidate_commit_oid,
        expected_review_epoch=review.claim_epoch,
    )
    env.lifecycle.prepare_failure = failure
    env.lifecycle.acknowledgement_lost = acknowledgement_lost
    env.service.run_once(job.job_id)
    expected = (
        [env.initial]
        if failure
        else ([review.candidate_commit_oid] if registered else [])
    )
    assert env.service.frontend_storage.revisions(1) == expected
    assert env.job(job.job_id).state == ("generating" if failure else "succeeded")
    with env.sessions() as db:
        assert db.get(SiteAiPackage, 1).frontend_registered_name == ("console" if failure or registered else None)
