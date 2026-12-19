from dataclasses import replace

import pytest
from migagent.dispatch import CandidateQueue
from sqlalchemy import event, select

from aichiver.authoring.execution_jobs import LlmJobRepository
from aichiver.authoring.notifications import subscribe
from aichiver.authoring.state import WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.enums import LlmJobPhase, LlmJobState
from aichiver.db.models import AuthoringWorkflow, LlmJob, SiteAiPackage
from tests.unit.authoring.jobs.test_parallel_workers import (
    block_generators,
    jobs,
    release_all,
)


def test_only_queued_tickets_appear_during_out_of_order_completion(workflow):
    selected = jobs(workflow, 3)
    ids = [job.llm_job_id for job in selected]
    with workflow.sessions() as db:
        store = LlmJobRepository(db)
        assert [item.job_id for item in store.page(-1, ids[-1], 10)] == ids
        store.finish(ids[2], LlmJobState.SUCCEEDED)
        assert [item.job_id for item in store.page(-1, ids[-1], 10)] == ids[:2]
        store.start(ids[1])
        store.finish(ids[0], LlmJobState.CANCELLED)
        assert store.queued_tail() is None
        store.finish(ids[1], LlmJobState.FAILED)
        assert not store.page(-1, ids[-1], 10)
        with pytest.raises(WorkflowConflict, match="finished"):
            store.finish(ids[1], LlmJobState.SUCCEEDED)
        with pytest.raises(WorkflowConflict, match="queued"):
            store.start(ids[2])
        db.commit()


def test_rolled_back_registration_does_not_leave_an_active_ticket(workflow):
    job = workflow.begin(repair=True)
    with workflow.sessions() as db:
        store = LlmJobRepository(db)
        store.finish(job.llm_job_id, LlmJobState.SUCCEEDED)
        db.commit()
        row = db.get(AuthoringWorkflow, job.job_id)
        rolled_back = store.create(row, LlmJobPhase.AUTHORING)
        db.rollback()
        assert db.get(LlmJob, rolled_back) is None
        assert store.queued_tail() is None
        committed = store.create(db.get(AuthoringWorkflow, job.job_id), LlmJobPhase.AUTHORING)
        db.commit()
        assert store.queued_tail() == committed


def test_publication_requires_no_extra_llm_execution(workflow):
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    candidate = workflow.job(job.job_id)
    assert candidate.state == "publishing" and candidate.llm_job_id is None
    with workflow.sessions() as db:
        executions = list(db.scalars(select(LlmJob).order_by(LlmJob.id)))
        assert [row.phase for row in executions] == [LlmJobPhase.DISCOVERY, LlmJobPhase.AUTHORING]
        assert all(row.state == LlmJobState.SUCCEEDED for row in executions)
        previous = executions[-1].id
        assert LlmJobRepository(db).queued_tail() is None
    workflow.reconcile()
    assert workflow.job(job.job_id).state == "succeeded"
    with workflow.sessions() as db:
        assert db.get(LlmJob, previous).state == LlmJobState.SUCCEEDED


def test_startup_finishes_all_pages_before_dispatch_and_keeps_skips_durable(workflow, monkeypatch):
    selected = jobs(workflow, 4)
    with workflow.sessions() as db:
        db.get(AuthoringWorkflow, selected[-1].job_id).runtime_error = '{}'
        db.commit()
    service = workflow.service
    service._queue = CandidateQueue(2, 0)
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
    assert len(pages) == 4 and all(tail == selected[-1].llm_job_id and limit == 1 for _, tail, limit in pages)
    assert len(service._queue) == 1 and selected[1].llm_job_id in service._queue
    with workflow.sessions() as db:
        assert db.get(LlmJob, selected[0].llm_job_id).state == LlmJobState.QUEUED
        assert LlmJobRepository(db).queued_tail() == selected[-1].llm_job_id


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


def test_due_repair_filling_the_queue_preserves_evicted_work(workflow):
    normal, repair = jobs(workflow, 2)
    service = workflow.service
    service._queue = CandidateQueue(1, 0)
    now = 10.0
    with workflow.sessions() as db:
        store = LlmJobRepository(db)
        normal_item, repair_item = store.page(-1, store.queued_tail(), 2)
    service._queue.offer(normal_item)
    service._deferred[repair.job_id] = (replace(repair_item, priority=0), now)
    service._release_due_deferred(now)
    assert service._queue.pop().workflow_id == repair.job_id
    assert service._backlog
    with workflow.sessions() as db:
        LlmJobRepository(db).start(repair.llm_job_id)
        db.commit()
    service._sweep()
    assert service._queue.pop().workflow_id == normal.job_id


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
    service._queue = CandidateQueue(2, 1)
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
    workflow.service._queue = CandidateQueue(2, 0)
    workflow.service._sweep_batch_size = 1
    started, release = block_generators(workflow, monkeypatch, selected)
    try:
        remaining = {job.llm_job_id for job in selected}
        for batch in ((selected[3], selected[1]), (selected[0], selected[2])):
            workflow.service.reconcile()
            assert all(started[job.job_id].wait(3) for job in batch)
            with workflow.service._running_lock:
                running = {job_id: run.finished for job_id, run in workflow.service._running.items() if run.lane == "authoring"}
                assert len(workflow.service._queue) == 0
            assert running.keys() == {job.job_id for job in batch}
            # SQLite ignores FOR UPDATE. PostgreSQL's test_execution_cursor covers concurrent commits.
            for job in batch:
                release[job.job_id].set()
                running[job.job_id].result(timeout=5)
            remaining.difference_update(job.llm_job_id for job in batch)
            with workflow.sessions() as db:
                assert {row.job_id for row in LlmJobRepository(db).page(-1, selected[-1].llm_job_id, 10)} == remaining
    finally:
        release_all(workflow, release)
    assert sorted(request.job.job_id for request in workflow.generator.requests) == [job.job_id for job in selected]


def test_interrupted_startup_sweep_must_finish_before_dispatch(workflow, monkeypatch):
    selected = jobs(workflow, 3)
    with workflow.sessions() as db:
        db.get(AuthoringWorkflow, selected[-1].job_id).runtime_error = '{}'
        db.commit()
    service = workflow.service
    service._queue = CandidateQueue(2, 0)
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
