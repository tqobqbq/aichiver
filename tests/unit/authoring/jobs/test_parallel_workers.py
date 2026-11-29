from tests.helpers.routing import state
"""Bounded real workflows with event-controlled generators, never live LLMs."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event, current_thread
from unittest.mock import Mock
import time

import pytest
from migagent import RunDeferred

from aichiver.authoring.execution_policy import default_execution_policy
from aichiver.authoring.generation.terminal import DiscoveryEnvelope
from aichiver.authoring.state import WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import ApexDomain, SiteAiPackage
from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable


def jobs(env, count, *, first=1, selection=False):
    result = []
    for package_id in range(first, first + count):
        if package_id != 1:
            env.repository.retain_revision(package_id, env.initial)
        with env.sessions() as db:
            if package_id != 1:
                db.add(SiteAiPackage(id=package_id, current_commit_oid=env.initial))
                db.flush()
                db.add(ApexDomain(id=package_id, apex_hostname=f"p{package_id}.example", site_ai_package_id=package_id))
                db.commit()
            store = AuthoringJobRepository(db)
            result.append(store.begin_apex_workflow(package_id) if selection else store.begin_repair(package_id, package_id))
            db.commit()
    return result


def policy_limit(env, limit):
    def make(value):
        policy = default_execution_policy()
        policy.configuration.concurrency.scopes["authoring"] = value
        return policy

    current = [make(limit)]
    env.service.execution_policy = lambda: current[0]

    def change(value):
        current[0] = make(value)

    return change


def block_generators(env, monkeypatch, selected):
    started = {job.job_id: Event() for job in selected}
    release = {job.job_id: Event() for job in selected}
    original = env.generator.generate

    def generate(request):
        started[request.job.job_id].set()
        assert release[request.job.job_id].wait(5), "test did not release its generator"
        return original(request)

    monkeypatch.setattr(env.generator, "generate", generate)
    return started, release


def release_all(env, release):
    for event in release.values():
        event.set()
    env.wait_for_workers()


def test_deferred_call_releases_worker_and_resumes_original_run(workflow, monkeypatch):
    policy_limit(workflow, 1)
    first, second = jobs(workflow, 2, selection=True)
    deferred = RunDeferred(time.time() + 600, run_id="deferred-discovery")
    calls = []

    def select(job, *, run_id=None, **_):
        calls.append((job.job_id, run_id))
        if job.job_id == first.job_id and run_id is None:
            raise deferred
        return DiscoveryEnvelope(action="skip", package_id=None, apex_id=None, reason="no site")

    monkeypatch.setattr(workflow.generator, "select_target", select)
    workflow.reconcile()
    assert workflow.service.get_workflow_run(first.job_id).pending_run_id == deferred.run_id
    workflow.reconcile()
    assert calls == [(first.job_id, None), (second.job_id, None)]
    monkeypatch.setattr(time, "time", lambda: deferred.next_run_at + 1)
    workflow.reconcile()
    assert calls[-1] == (first.job_id, deferred.run_id)
    assert workflow.job(first.job_id).state == "cancelled"


def test_default_five_llm_slots_and_publication_progress_independently(workflow, monkeypatch):
    env = workflow
    publishing = jobs(env, 1)[0]
    env.service.run_once(publishing.job_id)
    reviewed = env.job(publishing.job_id)
    env.service.accept(publishing.job_id, expected_commit_oid=reviewed.candidate_commit_oid,
                       expected_review_epoch=reviewed.claim_epoch)
    selected = jobs(env, 6, first=2)
    started, release = block_generators(env, monkeypatch, selected)
    published = Event()
    prepare = env.runtime.prepare

    def publish(*args, **kwargs):
        prepare(*args, **kwargs)
        published.set()

    monkeypatch.setattr(env.runtime, "prepare", publish)
    try:
        with ThreadPoolExecutor(max_workers=1) as caller:
            caller.submit(env.service.reconcile).result(timeout=2)
        assert all(started[job.job_id].wait(3) for job in selected[:5])
        assert not started[selected[5].job_id].is_set()
        assert published.wait(3), "publication waited behind five occupied LLM slots"
        assert env.job(publishing.job_id).state == "succeeded"
        assert env.job(publishing.job_id).candidate_commit_oid == reviewed.candidate_commit_oid
        assert env.job(selected[5].job_id).state == "queued"
        env.service.reconcile()
        assert all(env.job(job.job_id).claim_epoch == 1 for job in selected[:5])
        assert all(not release[job.job_id].is_set() for job in selected[:5])
    finally:
        release_all(env, release)


def test_lower_limit_keeps_in_flight_jobs_and_stops_new_admission(workflow, monkeypatch):
    env = workflow
    change = policy_limit(env, 2)
    selected = jobs(env, 3)
    started, release = block_generators(env, monkeypatch, selected)
    try:
        env.service.reconcile()
        assert started[selected[0].job_id].wait(3) and started[selected[1].job_id].wait(3)
        change(1)
        env.service.reconcile()
        assert not started[selected[2].job_id].is_set()
        with env.service._running_lock:
            first_finished = env.service._running[selected[0].job_id].finished
        release[selected[0].job_id].set()
        first_finished.result(timeout=3)
        env.service.reconcile()
        assert not started[selected[2].job_id].is_set()
        assert env.job(selected[1].job_id).state == "generating"
        release[selected[1].job_id].set()
        env.wait_for_workers()
        env.service.reconcile()
        assert started[selected[2].job_id].wait(3)
    finally:
        release_all(env, release)


def test_increased_limit_wakes_direct_caller_without_finishing_old_job(workflow, monkeypatch):
    env = workflow
    change = policy_limit(env, 1)
    selected = jobs(env, 2)
    started, release = block_generators(env, monkeypatch, selected)
    try:
        env.service.reconcile()
        assert started[selected[0].job_id].wait(3)
        with ThreadPoolExecutor(max_workers=1) as callers:
            second = callers.submit(env.service.run_once, selected[1].job_id,
                                    deadline_monotonic=time.monotonic() + 4)
            change(2)
            try:
                assert started[selected[1].job_id].wait(2)
                assert not release[selected[0].job_id].is_set()
            finally:
                release[selected[1].job_id].set()
            assert second.result(timeout=3)
    finally:
        release_all(env, release)


def test_same_job_has_one_claim_and_one_conversation(workflow, monkeypatch):
    env = workflow
    selected = jobs(env, 1)
    started, release = block_generators(env, monkeypatch, selected)
    job = selected[0]
    try:
        env.service.reconcile()
        assert started[job.job_id].wait(3)
        with ThreadPoolExecutor(max_workers=1) as callers:
            duplicate = callers.submit(env.service.run_once, job.job_id)
            env.service.reconcile()
            release[job.job_id].set()
            assert duplicate.result(timeout=3) is False
        env.wait_for_workers()
        assert env.job(job.job_id).claim_epoch == 1
        assert len(env.generator.requests) == 1
    finally:
        release_all(env, release)


def test_same_package_selection_contention_defers_without_failing(workflow, monkeypatch):
    env = workflow
    selected = jobs(env, 2, selection=True)
    monkeypatch.setattr(env.generator, "select_target", lambda *a, **kw: DiscoveryEnvelope(action="reuse", package_id=1, apex_id=None, reason="same site"))
    started, release = block_generators(env, monkeypatch, selected)
    first, second = selected
    try:
        # Fix the winning claim so the losing caller's result is deterministic.
        with ThreadPoolExecutor(max_workers=2) as callers:
            owner = callers.submit(env.service.run_once, first.job_id)
            assert started[first.job_id].wait(3)
            deferred = callers.submit(env.service.run_once, second.job_id)
            assert deferred.result(timeout=2) is False
            waiting = env.job(second.job_id)
            assert waiting.state == "generating" and waiting.operation == "select"
            assert waiting.target_package_id is None
            assert env.runtime.blocked == {1}
            assert not started[second.job_id].is_set()
            release[first.job_id].set()
            assert owner.result(timeout=3)
        review = env.job(first.job_id)
        env.service.reject(first.job_id, expected_commit_oid=review.candidate_commit_oid,
                           expected_review_epoch=review.claim_epoch)
        release[second.job_id].set()
        assert env.service.run_once(second.job_id)
        assert env.job(second.job_id).state == "awaiting_review"
        assert len(env.generator.requests) == 2
    finally:
        release_all(env, release)


def test_waiting_for_started_business_call_releases_llm_capacity(workflow, monkeypatch):
    env = workflow
    policy_limit(env, 1)
    first, second = jobs(env, 2)
    waiting, release = Event(), Event()
    original = env.runtime.drain

    @contextmanager
    def drain(package_id, *, on_wait=None):
        if package_id == 1:
            on_wait()
            waiting.set()
            assert release.wait(5)
        with original(package_id):
            yield

    monkeypatch.setattr(env.runtime, "drain", drain)
    try:
        env.service.reconcile()
        assert waiting.wait(3)
        env.service.reconcile()
        deadline = time.monotonic() + 3
        while env.job(second.job_id).state != "awaiting_review" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert env.job(second.job_id).state == "awaiting_review"
        with env.sessions() as db:
            assert state(db.get(SiteAiPackage, 1)) == "waiting"
    finally:
        release.set()
        env.wait_for_workers()


def test_cancel_only_its_job_and_close_stops_all_remaining_workers(workflow, monkeypatch):
    env = workflow
    selected = jobs(env, 2)
    started = {job.job_id: Event() for job in selected}
    cancelled = {job.job_id: Event() for job in selected}

    def generate(request):
        started[request.job.job_id].set()
        assert cancelled[request.job.job_id].wait(5)
        raise RuntimeError("controlled cancellation")

    monkeypatch.setattr(env.generator, "generate", generate)
    monkeypatch.setattr(env.generator, "cancel", lambda job_id: cancelled[job_id].set())
    env.service.reconcile()
    assert all(event.wait(3) for event in started.values())
    first, second = selected
    assert env.service.cancel(first.job_id).state == "cancelled"
    assert not cancelled[second.job_id].is_set()
    assert env.job(second.job_id).state == "generating"
    env.service.close()
    assert cancelled[second.job_id].is_set()
    assert env.job(second.job_id).state == "generating"
    assert not env.service._running and not env.runtime.blocked
    assert all(not thread.is_alive() for thread in env.service._threads)
    with env.sessions() as db:
        assert (state(db.get(SiteAiPackage, 1)) == "ready")
        assert not (state(db.get(SiteAiPackage, 2)) == "ready")
    with pytest.raises(WorkflowConflict, match="closed"):
        env.service.reconcile()


def test_fatal_worker_broadcasts_stop_and_next_reconcile_reports_leadership(workflow, monkeypatch):
    env = workflow
    selected = jobs(env, 2)
    started, fail, stopped = Event(), Event(), Event()
    first, second = selected

    def advance(job_id, deadline, cancellation):
        if job_id == first.job_id:
            assert started.wait(3)
            assert fail.wait(3)
            raise CoordinatorLeadershipUnavailable("test leadership loss")
        started.set()
        assert stopped.wait(3)
        return False

    monkeypatch.setattr(env.service, "_advance", advance)
    monkeypatch.setattr(env.generator, "cancel", lambda job_id: stopped.set())
    env.service.reconcile()
    assert started.wait(3)
    fail.set()
    assert stopped.wait(3)
    env.wait_for_workers()
    with pytest.raises(CoordinatorLeadershipUnavailable, match="test leadership loss"):
        env.service.reconcile()
    assert not env.service._running


def test_close_waits_for_direct_call_before_worker_registration(workflow, monkeypatch):
    env = workflow
    job = jobs(env, 1)[0]
    reading, release, stopping = Event(), Event(), Event()
    read, stop = env.service._read, env.service.request_stop

    def blocked_read(operation):
        reading.set()
        assert release.wait(3)
        return read(operation)

    def request_stop():
        stop()
        stopping.set()

    monkeypatch.setattr(env.service, "_read", blocked_read)
    monkeypatch.setattr(env.service, "request_stop", request_stop)
    with ThreadPoolExecutor(max_workers=2) as callers:
        calling = callers.submit(env.service.run_once, job.job_id)
        assert reading.wait(3)
        closing = callers.submit(env.service.close)
        try:
            assert stopping.wait(3)
            assert not closing.done(), "close released resources during an admitted DB read"
        finally:
            release.set()
        with pytest.raises(WorkflowConflict, match="closed"):
            calling.result(timeout=3)
        closing.result(timeout=3)
    assert not env.generator.requests


def test_cancel_retries_the_run_identity_after_a_turn_finishes(workflow, monkeypatch):
    env = workflow
    job = jobs(env, 1)[0]
    first_started, finish_first = Event(), Event()
    cancel_selected_old, allow_cancel = Event(), Event()
    second_started, second_cancelled = Event(), Event()
    calls = []

    def advance(job_id, deadline, cancellation):
        calls.append(job_id)
        if len(calls) == 1:
            first_started.set()
            assert finish_first.wait(3)
            return False
        second_started.set()
        assert cancellation.wait(3), "cancellation only signalled the retired turn"
        second_cancelled.set()
        return True

    monkeypatch.setattr(env.service, "_advance", advance)
    env.service.reconcile()
    assert first_started.wait(3)
    with env.service._running_lock:
        old = env.service._running[job.job_id]
    original_fence = old.cancellation.fence

    class DelayedCanceller:
        def __enter__(self):
            if current_thread().name.startswith("cancel-old-turn"):
                cancel_selected_old.set()
                assert allow_cancel.wait(3)
            original_fence.acquire()

        def __exit__(self, *args):
            original_fence.release()

    old.cancellation.fence = DelayedCanceller()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="cancel-old-turn") as callers:
        cancelling = callers.submit(env.service.cancel, job.job_id)
        try:
            assert cancel_selected_old.wait(3)
            finish_first.set()
            old.finished.result(timeout=3)
            env.service.reconcile()
            assert second_started.wait(3)
        finally:
            allow_cancel.set()
            finish_first.set()
        assert cancelling.result(timeout=3).state == "cancelled"
    assert second_cancelled.is_set()
    env.wait_for_workers()
    assert len(calls) == 2


def test_delete_allows_accepted_call_to_materialize_its_export(workflow, monkeypatch):
    env = workflow
    env.repository.retain_revision(2, env.initial)
    with env.sessions() as db:
        db.add(SiteAiPackage(id=2, current_commit_oid=env.initial))
        db.commit()
    draining, call_finished = Event(), Event()
    original_drain = env.runtime.drain

    @contextmanager
    def drain(package_id):
        draining.set()
        assert call_finished.wait(2), "delete held the export lock while draining its accepted call"
        with original_drain(package_id):
            yield

    def accepted_call():
        assert draining.wait(3)
        env.service.exports.materialize(package_id=2, commit_oid=env.initial)
        call_finished.set()

    monkeypatch.setattr(env.runtime, "drain", drain)
    with ThreadPoolExecutor(max_workers=2) as callers:
        resolving = callers.submit(accepted_call)
        deleting = callers.submit(env.service.delete_package, 2)
        assert deleting.result(timeout=4)["deleted"]
        resolving.result(timeout=3)
    with env.sessions() as db:
        assert db.get(SiteAiPackage, 2) is None


def test_reconcile_reads_one_policy_for_all_manual_review_jobs(workflow, monkeypatch):
    for job in jobs(workflow, 3):
        workflow.service.run_once(job.job_id)
        assert workflow.job(job.job_id).state == "awaiting_review"
    policy = Mock(return_value=default_execution_policy())
    monkeypatch.setattr(workflow.service, "execution_policy", policy)

    workflow.service.reconcile()

    policy.assert_called_once_with()
