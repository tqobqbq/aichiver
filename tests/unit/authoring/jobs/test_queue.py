from dataclasses import replace

import pytest
from sqlalchemy import event, select

from aichiver.authoring.execution_jobs import LlmJobRepository, QueuedJob
from aichiver.authoring.notifications import subscribe
from aichiver.authoring.queue import LlmQueue
from aichiver.authoring.state import WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.enums import LlmJobPhase, LlmJobState
from aichiver.db.models import AuthoringWorkflow, LlmJob, SiteAiPackage
from tests.unit.authoring.jobs.test_parallel_workers import block_generators, jobs, release_all


def item(identity, priority):
    return QueuedJob(identity, identity, LlmJobPhase.AUTHORING, priority)


def test_full_queue_evicts_oldest_lowest_and_equal_priority_cannot_displace():
    queue = LlmQueue(3, 1)
    for identity in range(3):
        assert queue.offer(item(identity, 4))
    assert not queue.offer(item(3, 4))
    assert queue.offer(item(4, 2))
    assert len(queue) == 3 and all(job_id in queue for job_id in (1, 2, 4))
    assert [queue.pop().job_id for _ in range(3)] == [4, 1, 2]


def test_live_arrival_must_beat_lower_priority_even_with_free_capacity():
    queue = LlmQueue(4, 1)
    assert not queue.offer(item(0, 0), fast=True)
    assert queue.offer(item(1, 3))
    assert not queue.offer(item(2, 3), fast=True)
    assert not queue.offer(item(3, 4), fast=True)
    assert queue.offer(item(4, 2), fast=True)
    assert queue.offer(replace(item(4, 2), phase=LlmJobPhase.REVIEW), fast=True)
    assert len(queue) == 2
    assert queue.pop().phase == LlmJobPhase.REVIEW


def test_terminal_prefix_ignores_out_of_order_completion_until_first_gap_finishes(workflow):
    selected = jobs(workflow, 3)
    ids = [job.llm_job_id for job in selected]
    with workflow.sessions() as db:
        store = LlmJobRepository(db)
        assert store.watermarks() == (-1, 2)
        store.finish(ids[2], LlmJobState.SUCCEEDED)
        assert store.watermarks() == (-1, 2)
        store.start(ids[1])
        store.finish(ids[0], LlmJobState.CANCELLED)
        assert store.watermarks() == (0, 2)
        store.finish(ids[1], LlmJobState.FAILED)
        assert store.watermarks() == (2, 2)
        with pytest.raises(WorkflowConflict, match="finished"):
            store.finish(ids[1], LlmJobState.SUCCEEDED)
        with pytest.raises(WorkflowConflict, match="queued"):
            store.start(ids[2])
        db.commit()


def test_rolled_back_registration_returns_its_id_without_advancing_tail(workflow):
    job = workflow.begin(repair=True)
    with workflow.sessions() as db:
        store = LlmJobRepository(db)
        store.finish(job.llm_job_id, LlmJobState.SUCCEEDED)
        db.commit()
        row = db.get(AuthoringWorkflow, job.job_id)
        assert store.create(row, LlmJobPhase.AUTHORING) == 1
        db.rollback()
        assert store.watermarks() == (0, 0)
        assert store.create(db.get(AuthoringWorkflow, job.job_id), LlmJobPhase.AUTHORING) == 1
        db.commit()
        assert store.watermarks() == (0, 1)


@pytest.mark.parametrize("action", ["accept", "modify"])
def test_manual_review_and_next_phase_have_separate_execution_ids(workflow, action):
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    review = workflow.job(job.job_id)
    assert review.state == "awaiting_review" and review.llm_job_id is None
    with workflow.sessions() as db:
        executions = list(db.scalars(select(LlmJob).order_by(LlmJob.id)))
        assert [row.phase for row in executions] == [LlmJobPhase.DISCOVERY, LlmJobPhase.AUTHORING]
        assert all(row.state == LlmJobState.SUCCEEDED for row in executions)
        assert LlmJobRepository(db).watermarks() == (1, 1)
    kwargs = dict(expected_commit_oid=review.candidate_commit_oid, expected_review_epoch=review.claim_epoch)
    result = (workflow.service.accept(job.job_id, **kwargs) if action == "accept" else
              workflow.service.modify(job.job_id, instruction="Add coverage", **kwargs))
    assert result.llm_job_id == (None if action == "accept" else 2)
    with workflow.sessions() as db:
        assert db.get(LlmJob, 1).state == LlmJobState.SUCCEEDED


def test_startup_finishes_all_pages_before_dispatch_and_keeps_skips_durable(workflow, monkeypatch):
    selected = jobs(workflow, 4)
    with workflow.sessions() as db:
        db.get(AuthoringWorkflow, selected[-1].job_id).runtime_error = '{}'
        db.commit()
    service = workflow.service
    service._queue = LlmQueue(2, 0)
    service._sweep_batch_size = 1
    dispatched, pages = [], []
    original = LlmJobRepository.page

    def page(store, after, tail, limit):
        assert not dispatched
        pages.append((after, tail, limit))
        return original(store, after, tail, limit)

    monkeypatch.setattr(LlmJobRepository, "page", page)
    monkeypatch.setattr(service, "_launch", lambda identity, lane, deadline: dispatched.append(identity))
    monkeypatch.setattr(service, "_has_capacity", lambda lane, limit: lane == "authoring" and not dispatched)
    service.reconcile()
    assert dispatched == [selected[-1].job_id]
    assert len(pages) == 4 and all(tail == 3 and limit == 1 for _, tail, limit in pages)
    assert len(service._queue) == 1 and selected[1].llm_job_id in service._queue
    with workflow.sessions() as db:
        assert db.get(LlmJob, selected[0].llm_job_id).state == LlmJobState.QUEUED
        assert LlmJobRepository(db).watermarks() == (-1, 3)


def test_idle_reconcile_does_not_scan_jobs_or_dependencies_again(workflow):
    service = workflow.service
    service.reconcile()
    statements = []
    engine = workflow.sessions.kw["bind"]
    def record(_conn, _cursor, statement, *_):
        statements.append(statement)
    event.listen(engine, "before_cursor_execute", record)
    try:
        service.reconcile()
        service.reconcile()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert statements == []


def test_committed_notifications_survive_a_refresh_failure(workflow, monkeypatch):
    workflow.reconcile()
    job = workflow.begin(repair=True)
    original = LlmJobRepository.queued
    attempts = []

    def interrupted(store, identities):
        attempts.append(identities)
        if len(attempts) == 1:
            raise ConnectionError("refresh connection lost")
        return original(store, identities)

    monkeypatch.setattr(LlmJobRepository, "queued", interrupted)
    with pytest.raises(ConnectionError):
        workflow.reconcile()
    workflow.reconcile()
    assert [request.job.job_id for request in workflow.generator.requests] == [job.job_id]


def test_cancellation_during_sweep_cannot_hide_skipped_jobs(workflow, monkeypatch):
    service = workflow.service
    service._queue = LlmQueue(2, 1)
    monkeypatch.setattr(service, "_has_capacity", lambda lane, limit: False)
    cancelled = jobs(workflow, 1)[0]
    service.reconcile()
    pending = jobs(workflow, 2, first=2)
    original = LlmJobRepository.page
    cancelled_during_sweep = False

    def page(store, after, tail, limit):
        nonlocal cancelled_during_sweep
        if not cancelled_during_sweep:
            with workflow.sessions() as db:
                AuthoringJobRepository(db).finish(cancelled.job_id, state="cancelled")
                db.commit()
            cancelled_during_sweep = True
        return original(store, after, tail, limit)

    monkeypatch.setattr(LlmJobRepository, "page", page)
    service.reconcile()
    service.reconcile()
    assert len(service._queue) == len(pending)
    assert all(job.llm_job_id in service._queue for job in pending)


def test_low_watermark_rediscovers_evicted_jobs_and_running_jobs_are_not_in_queue(workflow, monkeypatch):
    selected = jobs(workflow, 4)
    with workflow.sessions() as db:
        db.get(AuthoringWorkflow, selected[-1].job_id).runtime_error = '{}'
        db.commit()
    workflow.service._queue = LlmQueue(2, 0)
    workflow.service._sweep_batch_size = 1
    started, release = block_generators(workflow, monkeypatch, selected)
    try:
        batches = [
            ((selected[3], selected[1]), -1),
            ((selected[0], selected[2]), 3),
        ]
        for batch, completed_cursor in batches:
            workflow.service.reconcile()
            assert all(started[job.job_id].wait(3) for job in batch)
            with workflow.service._running_lock:
                running = {job_id: run.finished for job_id, run in workflow.service._running.items()}
                assert len(workflow.service._queue) == 0
            assert running.keys() == {job.job_id for job in batch}
            # SQLite ignores FOR UPDATE. PostgreSQL's test_execution_cursor covers concurrent commits.
            for job in batch:
                release[job.job_id].set()
                running[job.job_id].result(timeout=5)
            with workflow.sessions() as db:
                assert LlmJobRepository(db).watermarks() == (completed_cursor, 3)
    finally:
        release_all(workflow, release)
    assert sorted(request.job.job_id for request in workflow.generator.requests) == [job.job_id for job in selected]


def test_interrupted_startup_sweep_must_finish_before_dispatch(workflow, monkeypatch):
    selected = jobs(workflow, 3)
    with workflow.sessions() as db:
        db.get(AuthoringWorkflow, selected[-1].job_id).runtime_error = '{}'
        db.commit()
    service = workflow.service
    service._queue = LlmQueue(2, 0)
    service._sweep_batch_size = 1
    original = LlmJobRepository.page
    calls = []

    def interrupted(store, after, tail, limit):
        calls.append(after)
        if len(calls) == 2:
            raise ConnectionError("sweep connection lost")
        return original(store, after, tail, limit)

    monkeypatch.setattr(LlmJobRepository, "page", interrupted)
    with pytest.raises(ConnectionError):
        service.reconcile()
    assert not workflow.generator.requests
    assert len(service._queue) == 1  # Above low water, but the scan is incomplete.
    workflow.reconcile()
    assert calls[2] == -1
    assert {request.job.job_id for request in workflow.generator.requests} == {
        selected[1].job_id, selected[2].job_id,
    }


def test_switching_pending_llm_review_to_manual_cancels_only_that_execution(workflow):
    from aichiver.authoring.execution_policy import Scene, default_execution_policy

    policy = default_execution_policy()
    policy.scenes[Scene.MANUAL_REPAIR].review_mode = "llm"
    workflow.service.execution_policy = lambda: policy
    job = workflow.begin(repair=True)
    workflow.reconcile()
    review = workflow.job(job.job_id)
    assert review.state == "awaiting_review" and review.llm_job_id == 1
    policy.scenes[Scene.MANUAL_REPAIR].review_mode = "manual"
    workflow.reconcile()
    with workflow.sessions() as db:
        assert db.get(LlmJob, 0).state == LlmJobState.SUCCEEDED
        assert db.get(LlmJob, 1).state == LlmJobState.CANCELLED
        assert LlmJobRepository(db).watermarks() == (1, 1)
    assert workflow.job(job.job_id).llm_job_id is None
    assert len(workflow.service._queue) == 0


def test_notifications_wait_for_root_commit_and_discard_rolled_back_savepoint(workflow):
    notices = []
    unsubscribe = subscribe(workflow.sessions.kw["bind"], notices.append)
    try:
        with workflow.sessions() as db:
            nested = db.begin_nested()
            db.get(SiteAiPackage, 1).runtime_paused = True
            db.flush()
            nested.rollback()
            db.commit()
            assert notices == []
            with db.begin_nested():
                db.get(SiteAiPackage, 1).runtime_paused = True
            assert notices == []
            db.commit()
            assert len(notices) == 1 and notices[0].packages == {1}
    finally:
        unsubscribe()
