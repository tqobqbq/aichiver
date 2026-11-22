from tests.helpers.routing import route, state
"""Review controls and publication stay responsive during concurrent authoring."""
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Event

import pytest

import aichiver.authoring.jobs as jobs_module
from aichiver.authoring.execution_policy import Scene
from aichiver.authoring.generation.terminal import DiscoveryEnvelope
from aichiver.authoring.job_models import PublicationOutcomeUnknown
from aichiver.authoring.state import WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import ApexDomain, SiteAiPackage


class ObservedLock:
    """Signal an actual failed nonblocking acquire, not a timing guess."""

    def __init__(self, lock):
        self.lock = lock
        self.contended = Event()

    def acquire(self, blocking=True, timeout=-1):
        if self.lock.acquire(False):
            return True
        self.contended.set()
        return self.lock.acquire(blocking, timeout)

    def release(self):
        self.lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *args):
        self.release()


def second_job(env, package_id=2):
    env.repository.retain_revision(package_id, env.initial)
    with env.sessions() as db:
        db.add(SiteAiPackage(id=package_id, current_commit_oid=env.initial))
        db.flush()
        db.add(ApexDomain(id=package_id, apex_hostname=f'package{package_id}.example', site_ai_package_id=package_id))
        db.commit()
        job = AuthoringJobRepository(db).begin_repair(package_id, package_id)
        db.commit()
    env.generator.target = DiscoveryEnvelope(action="reuse", package_id=package_id, apex_id=None, reason="same site")
    return job


@pytest.mark.parametrize('action,state', [('accept', 'publishing'), ('modify', 'generating'), ('reject', 'rejected')])
def test_other_job_review_and_publication_finish_while_generation_runs(workflow, monkeypatch, action, state):
    env = workflow
    reviewed_job = env.begin()
    env.service.run_once(reviewed_job.job_id)
    review = env.job(reviewed_job.job_id)
    generating_job = second_job(env)
    started, release = Event(), Event()
    generate = env.generator.generate

    def blocking_generate(request):
        assert request.job.job_id == generating_job.job_id
        started.set()
        assert release.wait(5)
        return generate(request)

    monkeypatch.setattr(env.generator, 'generate', blocking_generate)
    kwargs = {'expected_commit_oid': review.candidate_commit_oid, 'expected_review_epoch': review.claim_epoch}
    if action == 'modify':
        kwargs['instruction'] = 'Improve extraction'
    with ThreadPoolExecutor(max_workers=3) as pool:
        generation = pool.submit(env.service.run_once, generating_job.job_id)
        try:
            assert started.wait(5)
            reviewing = pool.submit(getattr(env.service, action), review.job_id, **kwargs)
            assert reviewing.result(timeout=2).state == state
            assert not generation.done()
            if action == 'accept':
                publication = pool.submit(env.service.run_once, review.job_id)
                assert publication.result(timeout=2)
                assert env.job(review.job_id).state == 'succeeded'
                assert len(env.runtime.prepares) == 1
                assert not generation.done()
        finally:
            release.set()
        assert generation.result(timeout=3)


@pytest.mark.parametrize('invalidate_epoch', [False, True])
def test_same_job_waits_unlocked_and_rechecks_review_identity(workflow, monkeypatch, invalidate_epoch):
    env = workflow
    ready, release, waiting = Event(), Event(), Event()

    class ObservedFuture(Future):
        def result(self, timeout=None):
            if not self.done():
                waiting.set()
            return super().result(timeout)

    monkeypatch.setattr(jobs_module, 'Future', ObservedFuture)
    advance = env.service._advance

    def blocked_wind_down(*args):
        result = advance(*args)
        if env.job(args[0]).state != 'awaiting_review':
            return result
        ready.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(env.service, '_advance', blocked_wind_down)
    job = env.begin()
    with ThreadPoolExecutor(max_workers=2) as pool:
        generation = pool.submit(env.service.run_once, job.job_id)
        try:
            assert ready.wait(5)
            review = env.job(job.job_id)
            assert review.state == 'awaiting_review'
            reviewing = pool.submit(env.service.accept, job.job_id,
                                    expected_commit_oid=review.candidate_commit_oid,
                                    expected_review_epoch=review.claim_epoch)
            assert waiting.wait(2)
            assert not reviewing.done()
            assert env.service._running_lock.acquire(False)
            env.service._running_lock.release()
            if invalidate_epoch:
                with env.sessions() as db:
                    AuthoringJobRepository(db).take_claim(job.job_id)
                    db.commit()
        finally:
            release.set()
        assert generation.result(timeout=3)
        if invalidate_epoch:
            with pytest.raises(WorkflowConflict, match='review identity is stale'):
                reviewing.result(timeout=3)
            assert env.job(job.job_id).state == 'awaiting_review'
        else:
            assert reviewing.result(timeout=3).state == 'publishing'


def test_duplicate_approval_has_one_winner(workflow):
    env = workflow
    job = env.begin()
    env.service.run_once(job.job_id)
    review = env.job(job.job_id)
    start = Barrier(2)

    def approve():
        start.wait(timeout=3)
        return env.service.accept(job.job_id, expected_commit_oid=review.candidate_commit_oid,
                                  expected_review_epoch=review.claim_epoch)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(approve) for _ in range(2)]
        accepted, conflicts = [], []
        for result in results:
            try:
                accepted.append(result.result(timeout=3))
            except WorkflowConflict as exc:
                conflicts.append(str(exc))
    assert len(accepted) == len(conflicts) == 1
    assert accepted[0].state == 'publishing'
    assert conflicts == ['review identity is stale']
    assert not env.runtime.prepares


def test_delete_waits_for_rejection_cleanup(workflow, monkeypatch):
    env = workflow
    env.generator.target = DiscoveryEnvelope(action="create", package_id=None, apex_id=None, reason="new site")
    job = env.begin()
    env.service.run_once(job.job_id)
    review = env.job(job.job_id)
    package_lock = ObservedLock(env.service._package_operations[review.target_package_id])
    monkeypatch.setitem(env.service._package_operations, review.target_package_id, package_lock)
    cleaning, release = Event(), Event()
    cleanup = env.service._cleanup_job

    def blocked_cleanup(job, **kwargs):
        cleaning.set()
        assert release.wait(5)
        return cleanup(job, **kwargs)

    monkeypatch.setattr(env.service, '_cleanup_job', blocked_cleanup)
    with ThreadPoolExecutor(max_workers=2) as pool:
        rejecting = pool.submit(env.service.reject, job.job_id,
                                expected_commit_oid=review.candidate_commit_oid,
                                expected_review_epoch=review.claim_epoch)
        try:
            assert cleaning.wait(3)
            assert env.job(job.job_id).state == 'rejected'
            deleting = pool.submit(env.service.delete_package, review.target_package_id)
            assert package_lock.contended.wait(3)
            assert not deleting.done()
            with env.sessions() as db:
                assert db.get(SiteAiPackage, review.target_package_id) is not None
        finally:
            release.set()
        assert rejecting.result(timeout=3).state == 'rejected'
        assert deleting.result(timeout=3)['deleted']


def test_create_publication_finishes_before_delete_drains_accepted_call(workflow, monkeypatch):
    env = workflow
    env.generator.target = DiscoveryEnvelope(action="create", package_id=None, apex_id=None, reason="new site")
    job = env.begin()
    env.service.run_once(job.job_id)
    review = env.job(job.job_id)
    env.service.accept(job.job_id, expected_commit_oid=review.candidate_commit_oid,
                       expected_review_epoch=review.claim_epoch)
    package_id = review.target_package_id
    operation_lock = ObservedLock(env.service._package_operations[package_id])
    monkeypatch.setitem(env.service._package_operations, package_id, operation_lock)
    activated, release, source_requested, call_finished, draining = (Event() for _ in range(5))
    prepare, original_drain = env.runtime.prepare, env.runtime.drain

    def blocked_prepare(*args, **kwargs):
        prepare(*args, **kwargs)
        activated.set()
        assert release.wait(5)

    @contextmanager
    def drain(package_id, **kwargs):
        draining.set()
        assert call_finished.wait(3), 'deletion blocked the accepted call behind publication cleanup'
        with original_drain(package_id, **kwargs):
            yield

    def accepted_call():
        assert activated.wait(3)
        source_requested.set()
        env.service.exports.materialize(package_id=package_id, commit_oid=review.candidate_commit_oid)
        call_finished.set()

    monkeypatch.setattr(env.runtime, 'prepare', blocked_prepare)
    monkeypatch.setattr(env.runtime, 'drain', drain)
    with ThreadPoolExecutor(max_workers=3) as pool:
        publishing = pool.submit(env.service.run_once, job.job_id)
        resolving = pool.submit(accepted_call)
        try:
            assert source_requested.wait(3)
            deleting = pool.submit(env.service.delete_package, package_id)
            assert operation_lock.contended.wait(3)
            assert not draining.is_set(), 'deletion drained while publication held the export lock'
        finally:
            release.set()
        assert publishing.result(timeout=3)
        resolving.result(timeout=3)
        with pytest.raises(WorkflowConflict, match='referenced by a current apex'):
            deleting.result(timeout=3)
    assert env.job(job.job_id).state == 'succeeded'
    assert env.job(job.job_id).candidate_commit_oid == review.candidate_commit_oid


def test_review_changing_an_admitted_job_redispatches_it_to_publication(workflow, monkeypatch):
    env = workflow
    job = env.begin()
    env.service.run_once(job.job_id)
    review = env.job(job.job_id)
    policy = env.service.execution_policy()
    monkeypatch.setattr(env.service, 'execution_policy', lambda: policy)
    job_lock = ObservedLock(env.service._job_locks[job.job_id])
    monkeypatch.setitem(env.service._job_locks, job.job_id, job_lock)
    reviewing, release = Event(), Event()
    original_review = AuthoringJobRepository.review

    def blocked_review(store, *args, **kwargs):
        reviewing.set()
        assert release.wait(5)
        return original_review(store, *args, **kwargs)

    monkeypatch.setattr(AuthoringJobRepository, 'review', blocked_review)
    with ThreadPoolExecutor(max_workers=1) as pool:
        approving = pool.submit(env.service.accept, job.job_id,
                                expected_commit_oid=review.candidate_commit_oid,
                                expected_review_epoch=review.claim_epoch)
        try:
            assert reviewing.wait(3)
            policy.scenes[Scene.INITIAL_GENERATION].review_mode = 'llm'
            env.service.reconcile()
            assert job_lock.contended.wait(3)
            with env.service._running_lock:
                assert env.service._running[job.job_id].lane == 'publication'
        finally:
            release.set()
        assert approving.result(timeout=3).state == 'publishing'
    env.wait_for_workers()
    # The host-only review admission already owns the publication slot.
    env.reconcile()
    assert env.job(job.job_id).state == 'succeeded'
    assert len(env.runtime.prepares) == 1


def test_cancel_fences_a_same_job_review_waiting_for_process_exit(workflow, monkeypatch):
    env = workflow
    ready, release, waiting, cancelled = Event(), Event(), Event(), Event()

    class ObservedFuture(Future):
        def result(self, timeout=None):
            if not self.done():
                waiting.set()
            return super().result(timeout)

    monkeypatch.setattr(jobs_module, 'Future', ObservedFuture)
    monkeypatch.setattr(env.generator, 'cancel', lambda job_id: cancelled.set())
    advance = env.service._advance

    def blocked_wind_down(*args):
        result = advance(*args)
        if env.job(args[0]).state != 'awaiting_review':
            return result
        ready.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(env.service, '_advance', blocked_wind_down)
    job = env.begin()
    with ThreadPoolExecutor(max_workers=3) as pool:
        generation = pool.submit(env.service.run_once, job.job_id)
        try:
            assert ready.wait(5)
            review = env.job(job.job_id)
            approving = pool.submit(env.service.accept, job.job_id,
                                    expected_commit_oid=review.candidate_commit_oid,
                                    expected_review_epoch=review.claim_epoch)
            assert waiting.wait(2)
            cancelling = pool.submit(env.service.cancel, job.job_id)
            assert cancelled.wait(2)
            assert not approving.done() and not cancelling.done()
            assert env.job(job.job_id).state == 'cancelling'
        finally:
            release.set()
        assert generation.result(timeout=3)
        assert cancelling.result(timeout=3).state == 'cancelled'
        with pytest.raises(WorkflowConflict, match='review identity is stale'):
            approving.result(timeout=3)
    assert not env.runtime.blocked
    assert not env.runtime.prepares
    with env.sessions() as db:
        assert (state(db.get(SiteAiPackage, 1)) == "ready")


def test_reconcile_advances_publication_and_older_generation_in_independent_slots(workflow):
    env = workflow
    queued = env.begin(repair=True)
    ready = second_job(env)
    env.service.run_once(ready.job_id)
    review = env.job(ready.job_id)
    env.service.accept(ready.job_id, expected_commit_oid=review.candidate_commit_oid,
                       expected_review_epoch=review.claim_epoch)
    env.generator.target = DiscoveryEnvelope(action="reuse", package_id=1, apex_id=None, reason="same site")
    env.reconcile()
    assert env.job(ready.job_id).state == 'succeeded'
    assert env.job(queued.job_id).state == 'awaiting_review'
    assert len(env.generator.requests) == 2
    assert len(env.runtime.prepares) == 1


def test_uncertain_publication_does_not_starve_other_jobs_or_change_publication_facts(workflow, monkeypatch, caplog):
    env = workflow
    publishing_job = env.begin()
    env.service.run_once(publishing_job.job_id)
    review = env.job(publishing_job.job_id)
    accepted = env.service.accept(publishing_job.job_id, expected_commit_oid=review.candidate_commit_oid,
                                   expected_review_epoch=review.claim_epoch)
    queued_job = second_job(env)
    attempts = []

    def uncertain_publication(job, token, deadline):
        attempts.append(job.job_id)
        raise PublicationOutcomeUnknown('activation acknowledgement is unavailable')

    monkeypatch.setattr(env.service, '_publish', uncertain_publication)
    env.reconcile()
    remaining = env.job(publishing_job.job_id)
    assert attempts == [publishing_job.job_id]
    assert remaining.state == 'publishing'
    assert remaining.candidate_commit_oid == accepted.candidate_commit_oid
    assert remaining.activation_expected_current_package_id == accepted.activation_expected_current_package_id
    assert remaining.activation_expected_current_commit_oid == accepted.activation_expected_current_commit_oid
    with env.sessions() as db:
        package = db.get(SiteAiPackage, 1)
        assert not (state(package) == "ready")
        assert package.current_commit_oid == env.initial
        assert route(db.get(ApexDomain, 1)).binding_pending
    assert env.job(queued_job.job_id).state == 'awaiting_review'
    assert len(env.generator.requests) == 2
    assert not env.runtime.prepares
    assert 'did not advance' in caplog.text


@pytest.mark.parametrize('terminal_action', ['cancel', 'reject'])
def test_reconcile_settles_cancel_or_terminal_drain_before_publication(workflow, monkeypatch, terminal_action):
    env = workflow
    ready = env.begin()
    env.service.run_once(ready.job_id)
    review = env.job(ready.job_id)
    env.service.accept(ready.job_id, expected_commit_oid=review.candidate_commit_oid,
                       expected_review_epoch=review.claim_epoch)
    cleanup_job = second_job(env)
    env.service.run_once(cleanup_job.job_id)
    cleanup_review = env.job(cleanup_job.job_id)
    with env.sessions() as db:
        store = AuthoringJobRepository(db)
        if terminal_action == 'cancel':
            store.request_cancel(cleanup_job.job_id)
        else:
            store.review(cleanup_job.job_id, action='reject',
                         expected_commit_oid=cleanup_review.candidate_commit_oid,
                         expected_review_epoch=cleanup_review.claim_epoch)
        db.commit()
    assert env.runtime.blocked == {1, 2}
    cleaning, release = Event(), Event()
    cleanup = env.service._cleanup_job

    def blocked_cleanup(job, **kwargs):
        if job.job_id == cleanup_job.job_id:
            cleaning.set()
            assert release.wait(5)
        return cleanup(job, **kwargs)

    monkeypatch.setattr(env.service, '_cleanup_job', blocked_cleanup)
    env.service.reconcile()
    try:
        assert cleaning.wait(3)
        assert env.job(ready.job_id).state == 'publishing'
        assert not env.runtime.prepares
    finally:
        release.set()
        env.wait_for_workers()
    assert env.runtime.blocked == {1}
    assert env.job(ready.job_id).state == 'publishing'
    assert not env.runtime.prepares
    with env.sessions() as db:
        assert (state(db.get(SiteAiPackage, 2)) == "ready")
        assert not route(db.get(ApexDomain, 2)).binding_pending
    env.reconcile()
    assert env.job(ready.job_id).state == 'succeeded'


def test_reconcile_maintains_every_manual_review_drain(workflow):
    env = workflow
    first = env.begin()
    env.service.run_once(first.job_id)
    second = second_job(env)
    env.service.run_once(second.job_id)
    env.service._release_drain(first.job_id)
    env.service._release_drain(second.job_id)
    assert not env.runtime.blocked
    env.reconcile()
    env.reconcile()
    assert env.runtime.blocked == {1, 2}
    assert env.job(first.job_id).state == env.job(second.job_id).state == 'awaiting_review'
    assert len(env.generator.requests) == 2


def test_reconcile_publishes_newly_accepted_review_while_authoring_capacity_is_full(workflow, monkeypatch):
    env = workflow
    reviewed_job = env.begin()
    env.service.run_once(reviewed_job.job_id)
    review = env.job(reviewed_job.job_id)
    generating_job = second_job(env)
    queued_job = second_job(env, 3)
    env.generator.target = DiscoveryEnvelope(action="reuse", package_id=2, apex_id=None, reason="same site")
    policy = env.service.execution_policy()
    policy = policy.model_copy(update={
        'concurrency': policy.concurrency.model_copy(update={'authoring': 1}),
    })
    monkeypatch.setattr(env.service, 'execution_policy', lambda: policy)
    started, release, published = Event(), Event(), Event()
    generate = env.generator.generate
    publish = env.service._publish

    def blocking_generate(request):
        assert request.job.job_id == generating_job.job_id
        started.set()
        assert release.wait(5)
        return generate(request)

    def observed_publish(*args):
        publish(*args)
        published.set()

    monkeypatch.setattr(env.generator, 'generate', blocking_generate)
    monkeypatch.setattr(env.service, '_publish', observed_publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        reconciling = pool.submit(env.service.reconcile)
        try:
            assert started.wait(5)
            approving = pool.submit(env.service.accept, review.job_id,
                                    expected_commit_oid=review.candidate_commit_oid,
                                    expected_review_epoch=review.claim_epoch)
            assert approving.result(timeout=2).state == 'publishing'
            reconciling.result(timeout=2)
            env.service.reconcile()
            assert published.wait(3)
            assert env.job(reviewed_job.job_id).state == 'succeeded'
            assert env.job(generating_job.job_id).state == 'generating'
            assert env.job(queued_job.job_id).state == 'queued'
        finally:
            release.set()
            env.wait_for_workers()
        reconciling.result(timeout=3)
    assert env.job(generating_job.job_id).state == 'awaiting_review'
    assert env.job(queued_job.job_id).state == 'queued'
    assert len(env.runtime.prepares) == 1


@pytest.mark.parametrize('close_first', [False, True])
def test_review_and_close_are_serialized_at_admission(workflow, monkeypatch, close_first):
    env = workflow
    job = env.begin()
    env.service.run_once(job.job_id)
    review = env.job(job.job_id)
    kwargs = {'expected_commit_oid': review.candidate_commit_oid, 'expected_review_epoch': review.claim_epoch}
    if close_first:
        env.service.close()
        with pytest.raises(WorkflowConflict, match='service is closed'):
            env.service.accept(job.job_id, **kwargs)
        assert env.job(job.job_id).state == 'awaiting_review'
    else:
        started, release, stopping = Event(), Event(), Event()
        write = env.service._write
        request_stop = env.service.request_stop

        def blocked_review_write(operation):
            started.set()
            assert release.wait(5)
            return write(operation)

        def observed_request_stop():
            request_stop()
            stopping.set()

        monkeypatch.setattr(env.service, '_write', blocked_review_write)
        monkeypatch.setattr(env.service, 'request_stop', observed_request_stop)
        with ThreadPoolExecutor(max_workers=2) as pool:
            approving = pool.submit(env.service.accept, job.job_id, **kwargs)
            try:
                assert started.wait(3)
                closing = pool.submit(env.service.close)
                assert stopping.wait(3)
                assert not closing.done()
                assert env.service._running_lock.acquire(False)
                env.service._running_lock.release()
            finally:
                release.set()
            assert approving.result(timeout=3).state == 'publishing'
            closing.result(timeout=3)
        assert env.job(job.job_id).state == 'publishing'
    assert not env.runtime.blocked
    with env.sessions() as db:
        assert not (state(db.get(SiteAiPackage, 1)) == "ready")
    assert not env.runtime.prepares
