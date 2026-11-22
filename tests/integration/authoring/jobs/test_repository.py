from __future__ import annotations
from tests.helpers.routing import state

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from queue import Queue
from threading import Barrier, Event
import time

import pytest
from sqlalchemy import func, select, text

from aichiver.db.models import ApexDomain, CrawlPlan, AuthoringWorkflow, SiteAiPackage
from aichiver.packages.deletion import delete_package_facts
from aichiver.authoring.state import ClaimToken, WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository


@pytest.fixture
def sessions(postgres_session_factory):
    with postgres_session_factory() as db:
        db.add_all(
            [
                SiteAiPackage(id=0),
                SiteAiPackage(current_commit_oid="1" * 40),
                SiteAiPackage(current_commit_oid="2" * 40),
            ]
        )
        db.flush()
        db.add_all(
            [
                ApexDomain(id=1, apex_hostname="one.example", site_ai_package_id=1),
                ApexDomain(id=2, apex_hostname="two.example", site_ai_package_id=2),
            ]
        )
        db.commit()
    return postgres_session_factory


def _wait_until_lock_blocked(sessions, backend_id: int) -> None:
    with (
        sessions.kw["bind"]
        .connect()
        .execution_options(isolation_level="AUTOCOMMIT") as observer
    ):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            wait = observer.scalar(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": backend_id},
            )
            if wait == "Lock":
                return
            Event().wait(0.01)
    raise AssertionError("the second writer did not wait for the first")


@pytest.mark.parametrize(
    ("begin_second", "message"),
    [
        (
            lambda store: store.begin_apex_workflow(1),
            "apex already has an unfinished workflow",
        ),
        (
            lambda store: store.begin_repair(3, 1),
            "package already has an unfinished writer",
        ),
    ],
)
def test_row_locks_admit_one_unfinished_writer_per_apex_and_package(
    sessions, begin_second, message
):
    with sessions() as db:
        db.add(ApexDomain(id=3, apex_hostname="three.example", site_ai_package_id=1))
        db.commit()
    backend_ids = Queue()

    def second_writer():
        with sessions() as db:
            backend_ids.put(db.scalar(text("SELECT pg_backend_pid()")))
            begin_second(AuthoringJobRepository(db))
            db.commit()

    with sessions() as first:
        store = AuthoringJobRepository(first)
        if message.startswith("apex"):
            store.begin_apex_workflow(1)
        else:
            store.begin_repair(1, 1)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(second_writer)
            try:
                _wait_until_lock_blocked(sessions, backend_ids.get(timeout=5))
            finally:
                first.commit()
            with pytest.raises(WorkflowConflict, match=message):
                pending.result(timeout=5)
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(AuthoringWorkflow)) == 1


def test_reclaimed_job_rejects_the_stale_epoch(sessions):
    with sessions() as db:
        store = AuthoringJobRepository(db)
        job = store.begin_apex_workflow(1)
        first, _ = store.take_claim(job.job_id)
        second, _ = store.take_claim(job.job_id)
        db.commit()

    assert second.epoch == first.epoch + 1
    with sessions() as db:
        with pytest.raises(WorkflowConflict):
            AuthoringJobRepository(db).start_generation(first)
        assert AuthoringJobRepository(db).start_generation(second).claim_epoch == second.epoch


def _review_job(sessions):
    with sessions() as db:
        store = AuthoringJobRepository(db)
        job = store.begin_repair(1, 1)
        token, _ = store.take_claim(job.job_id)
        store.start_generation(token)
        store.begin_update(token)
        store.mark_validating(token, "a" * 40)
        review = store.mark_awaiting_review(token, "a" * 40)
        db.commit()
        return review


@pytest.mark.parametrize("method,source,target", [
    ("mark_validating", "generating", "validating"),
    ("request_validation_repair", "generating", "generating"),
    ("request_validation_repair", "validating", "generating"),
    ("require_manual_review", "awaiting_review", "awaiting_review"),
    ("rollback_activation", "publishing", "generating"),
])
def test_named_transitions_reject_stale_epochs_and_wrong_states(sessions, method, source, target):
    job = _review_job(sessions)
    arguments = {
        "mark_validating": ("b" * 40, []), "request_validation_repair": (),
        "require_manual_review": ("review limit reached",), "rollback_activation": ("prepare rolled back",),
    }[method]
    with sessions() as db:
        store = AuthoringJobRepository(db)
        row = db.get(AuthoringWorkflow, job.job_id)
        row.state = source
        db.flush()
        with pytest.raises(WorkflowConflict):
            getattr(store, method)(ClaimToken(job.job_id, job.claim_epoch + 1), *arguments)
        row.state = "queued"
        db.flush()
        token = ClaimToken(job.job_id, job.claim_epoch)
        with pytest.raises(WorkflowConflict):
            getattr(store, method)(token, *arguments)
        row.state = source
        row.review_rounds = 2
        row.activation_expected_current_package_id = 1
        row.activation_expected_current_commit_oid = "1" * 40
        db.flush()
        after = getattr(store, method)(token, *arguments)
        assert after.state == target and after.claim_epoch == job.claim_epoch
        if method == "mark_validating":
            assert after.candidate_commit_oid == "b" * 40 and after.apex_bindings == []
        else:
            assert after.candidate_commit_oid == job.candidate_commit_oid
        if method == "request_validation_repair":
            assert after.generation_scene == "validation_repair"
        if method == "require_manual_review":
            assert after.manual_review_required and after.resolution == "review limit reached"
        if method == "rollback_activation":
            assert after.generation_scene == "activation_repair"
            assert after.review_instruction == "prepare rolled back"
            assert after.review_scene is None and after.review_rounds == 0
            assert after.activation_expected_current_package_id is None
            assert after.activation_expected_current_commit_oid is None
        db.rollback()
    with sessions() as db:
        assert AuthoringJobRepository(db).get_job(job.job_id) == job


def test_concurrent_reviews_cannot_both_change_the_candidate(sessions):
    job = _review_job(sessions)
    ready = Barrier(2)

    def review(instruction):
        ready.wait(timeout=5)
        with sessions() as db:
            try:
                AuthoringJobRepository(db).review(
                    job.job_id,
                    action="modify",
                    expected_commit_oid=job.candidate_commit_oid,
                    expected_review_epoch=job.claim_epoch,
                    instruction=instruction,
                )
                db.commit()
                return instruction
            except WorkflowConflict:
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(review, ["first change", "second change"]))
    winners = [value for value in results if value is not None]
    assert len(winners) == 1
    with sessions() as db:
        after = AuthoringJobRepository(db).get_job(job.job_id)
        assert after.state == "generating"
        assert after.review_instruction == winners[0]
        assert after.candidate_commit_oid == job.candidate_commit_oid


@pytest.mark.parametrize("frontend_name", ["console", None])
def test_activation_and_prepare_effects_share_the_callers_transaction(sessions, frontend_name):
    job = _review_job(sessions)
    with sessions() as db:
        store = AuthoringJobRepository(db)
        store.review(
            job.job_id,
            action="accept",
            expected_commit_oid=job.candidate_commit_oid,
            expected_review_epoch=job.claim_epoch,
        )
        token, _ = store.take_claim(job.job_id)
        db.execute(text("CREATE TABLE prepare_effects (value TEXT NOT NULL)"))
        db.get(SiteAiPackage, 1).frontend_registered_name = "previous-console"
        db.commit()

    def activate(db):
        AuthoringJobRepository(db).activate(
            job.job_id, token.epoch, package_id=1, commit_oid=job.candidate_commit_oid,
            frontend_name=frontend_name,
        )

    with sessions() as db:
        db.execute(text("INSERT INTO prepare_effects VALUES ('prepared')"))
        activate(db)
        db.rollback()
    with sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM prepare_effects")) == 0
        assert db.get(SiteAiPackage, 1).current_commit_oid == "1" * 40
        assert not (state(db.get(SiteAiPackage, 1)) == "ready")
        assert db.get(SiteAiPackage, 1).frontend_registered_name == "previous-console"
        assert db.get(AuthoringWorkflow, job.job_id).state == "publishing"
    with sessions() as db:
        db.execute(text("INSERT INTO prepare_effects VALUES ('prepared')"))
        activate(db)
        db.commit()
    with sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM prepare_effects")) == 1
        assert db.get(SiteAiPackage, 1).current_commit_oid == job.candidate_commit_oid
        assert (state(db.get(SiteAiPackage, 1)) == "ready")
        assert db.get(SiteAiPackage, 1).frontend_registered_name == frontend_name
        assert db.get(AuthoringWorkflow, job.job_id).state == "succeeded"


def test_delete_waits_for_a_disabled_plan_being_enabled(sessions):
    with sessions() as db:
        db.get(ApexDomain, 1).site_ai_package_id = 0
        plan = CrawlPlan(
            site_ai_package_id=1,
            task_name="refresh",
            enabled=False,
            interval_seconds=60,
            next_run_at=datetime.now(UTC),
        )
        db.add(plan)
        db.commit()
        plan_id = plan.id
    backend_ids = Queue()

    def delete():
        with sessions() as db:
            backend_ids.put(db.scalar(text("SELECT pg_backend_pid()")))
            delete_package_facts(db, 1)
            db.commit()

    with sessions() as updater:
        plan = updater.scalar(
            select(CrawlPlan).where(CrawlPlan.id == plan_id).with_for_update()
        )
        plan.enabled = True
        updater.flush()
        with ThreadPoolExecutor(max_workers=1) as pool:
            deleting = pool.submit(delete)
            try:
                _wait_until_lock_blocked(sessions, backend_ids.get(timeout=5))
            finally:
                updater.commit()
            with pytest.raises(WorkflowConflict, match="enabled plan"):
                deleting.result(timeout=5)
    with sessions() as db:
        assert db.get(SiteAiPackage, 1) is not None
        assert db.get(CrawlPlan, plan_id).enabled
