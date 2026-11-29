from sqlalchemy import select, text

from aichiver.authoring.execution_jobs import LlmJobRepository
from aichiver.authoring.notifications import subscribe
from aichiver.db.enums import LlmJobPhase, LlmJobState, LlmOperation, LlmState
from aichiver.db.models import AuthoringWorkflow, LlmJob
from tests.helpers.authoring import job_with_conversation


def workflows(sessions):
    with sessions() as db:
        rows = [job_with_conversation(db, target_package_id=number, operation=LlmOperation.REPAIR,
                                      state=LlmState.GENERATING) for number in (1, 2)]
        db.add_all(rows)
        db.commit()
        return [row.id for row in rows]


def test_sweep_and_commit_notifications_find_late_lower_id(postgres_session_factory):
    sessions = postgres_session_factory
    first, second = workflows(sessions)
    notices = []
    unsubscribe = subscribe(sessions.kw["bind"], notices.append)
    try:
        with sessions() as pending, sessions() as later:
            later.execute(text("SET LOCAL lock_timeout = '3s'"))
            small = LlmJobRepository(pending).create(pending.get(AuthoringWorkflow, first), LlmJobPhase.AUTHORING)
            large = LlmJobRepository(later).create(later.get(AuthoringWorkflow, second), LlmJobPhase.AUTHORING)
            assert small < large
            later.commit()
            assert [notice.jobs for notice in notices] == [{large}]
            with sessions() as reader:
                store = LlmJobRepository(reader)
                tail = store.queued_tail()
                assert tail == large
                assert [item.job_id for item in store.page(-1, tail, 10)] == [large]
            pending.commit()
        assert [notice.jobs for notice in notices] == [{large}, {small}]
        with sessions() as reader:
            store = LlmJobRepository(reader)
            assert [item.job_id for item in store.queued(notices[-1].jobs)] == [small]
            assert [item.job_id for item in store.page(-1, store.queued_tail(), 10)] == [small, large]
    finally:
        unsubscribe()


def test_rolled_back_registration_leaves_sequence_gap_and_no_runnable_ticket(postgres_session_factory):
    sessions = postgres_session_factory
    first, second = workflows(sessions)
    with sessions() as db:
        store = LlmJobRepository(db)
        rolled_back = store.create(db.get(AuthoringWorkflow, first), LlmJobPhase.AUTHORING)
        db.rollback()
        committed = store.create(db.get(AuthoringWorkflow, second), LlmJobPhase.AUTHORING)
        db.commit()
        assert committed > rolled_back
        assert db.get(AuthoringWorkflow, first).llm_job_id is None
        assert [item.job_id for item in store.page(-1, store.queued_tail(), 10)] == [committed]


def test_finishing_other_tickets_does_not_wait_for_earlier_transaction(postgres_session_factory):
    sessions = postgres_session_factory
    first, second = workflows(sessions)
    with sessions() as db:
        store = LlmJobRepository(db)
        ids = [store.create(db.get(AuthoringWorkflow, wf), LlmJobPhase.AUTHORING) for wf in (first, second)]
        db.commit()
    with sessions() as earlier, sessions() as later:
        later.execute(text("SET LOCAL lock_timeout = '3s'"))
        LlmJobRepository(earlier).finish(ids[0], LlmJobState.SUCCEEDED)
        LlmJobRepository(later).finish(ids[1], LlmJobState.CANCELLED)
        later.commit()
        with sessions() as reader:
            assert LlmJobRepository(reader).queued_tail() == ids[0]
        earlier.commit()
    with sessions() as db:
        assert LlmJobRepository(db).queued_tail() is None
        assert list(db.scalars(select(LlmJob.state).order_by(LlmJob.id))) == [
            LlmJobState.SUCCEEDED, LlmJobState.CANCELLED,
        ]
