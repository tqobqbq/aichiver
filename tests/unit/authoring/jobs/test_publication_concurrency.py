from tests.helpers.routing import route, state
"""Publication stays responsive during concurrent authoring."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest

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


def test_create_publication_finishes_before_delete_drains_accepted_call(workflow, monkeypatch):
    env = workflow
    env.generator.target = DiscoveryEnvelope(action="create", package_id=None, apex_id=None, reason="new site")
    job = env.begin()
    env.service.run_once(job.job_id)
    candidate = env.job(job.job_id)
    package_id = candidate.target_package_id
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
        env.service.exports.materialize(package_id=package_id, commit_oid=candidate.candidate_commit_oid)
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
    assert env.job(job.job_id).candidate_commit_oid == candidate.candidate_commit_oid


def test_reconcile_advances_publication_and_older_generation_in_independent_slots(workflow):
    env = workflow
    queued = env.begin(repair=True)
    ready = second_job(env)
    env.service.run_once(ready.job_id)
    env.generator.target = DiscoveryEnvelope(action="reuse", package_id=1, apex_id=None, reason="same site")
    env.reconcile()
    assert env.job(ready.job_id).state == 'succeeded'
    assert env.job(queued.job_id).state == 'publishing'
    assert len(env.generator.requests) == 2
    assert len(env.runtime.prepares) == 1


def test_uncertain_publication_does_not_starve_other_jobs_or_change_publication_facts(workflow, monkeypatch, caplog):
    env = workflow
    publishing_job = env.begin()
    env.service.run_once(publishing_job.job_id)
    candidate = env.job(publishing_job.job_id)
    accepted = candidate
    queued_job = second_job(env)
    attempts = []

    def uncertain_publication(ctx, job, token, deadline):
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
    assert env.job(queued_job.job_id).state == 'publishing'
    assert len(env.generator.requests) == 2
    assert not env.runtime.prepares
    assert 'did not advance' in caplog.text


def test_reconcile_publishes_validated_candidate_while_authoring_capacity_is_full(workflow, monkeypatch):
    env = workflow
    reviewed_job = env.begin()
    env.service.run_once(reviewed_job.job_id)
    generating_job = second_job(env)
    queued_job = second_job(env, 3)
    env.generator.target = DiscoveryEnvelope(action="reuse", package_id=2, apex_id=None, reason="same site")
    policy = env.service.execution_policy().model_copy(deep=True)
    policy.configuration.concurrency.scopes['authoring'] = 1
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
            assert published.wait(3)
            assert env.job(reviewed_job.job_id).state == 'succeeded'
            assert env.job(generating_job.job_id).state == 'generating'
            assert env.job(queued_job.job_id).state == 'queued'
        finally:
            release.set()
            env.wait_for_workers()
        reconciling.result(timeout=3)
    assert env.job(generating_job.job_id).state == 'publishing'
    assert env.job(queued_job.job_id).state == 'queued'
    assert len(env.runtime.prepares) == 1

