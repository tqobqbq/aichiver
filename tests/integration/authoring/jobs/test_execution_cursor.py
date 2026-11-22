from concurrent.futures import ThreadPoolExecutor
from threading import Event

from sqlalchemy import select

from aichiver.authoring.execution_jobs import LlmJobRepository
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


def test_registration_cannot_commit_past_a_smaller_uncommitted_id(postgres_session_factory):
    sessions = postgres_session_factory
    first, second = workflows(sessions)
    entered, registered = Event(), Event()
    with sessions() as writer:
        store = LlmJobRepository(writer)
        assert store.create(writer.get(AuthoringWorkflow, first), LlmJobPhase.AUTHORING) == 0

        def register_later():
            with sessions() as db:
                entered.set()
                identity = LlmJobRepository(db).create(db.get(AuthoringWorkflow, second), LlmJobPhase.AUTHORING)
                db.commit()
                registered.set()
                return identity

        with ThreadPoolExecutor(max_workers=1) as pool:
            later = pool.submit(register_later)
            try:
                assert entered.wait(2)
                assert not registered.wait(0.05)
                with sessions() as reader:
                    assert LlmJobRepository(reader).watermarks() == (-1, -1)
                    assert LlmJobRepository(reader).page(-1, 1, 10) == ()
            finally:
                writer.rollback()
            assert later.result(timeout=3) == 0
    with sessions() as db:
        assert LlmJobRepository(db).watermarks() == (-1, 0)
        assert list(db.scalars(select(LlmJob.id))) == [0]


def test_concurrent_adjacent_completions_advance_the_entire_prefix(postgres_session_factory):
    sessions = postgres_session_factory
    first, second = workflows(sessions)
    with sessions() as db:
        for workflow_id in (first, second):
            LlmJobRepository(db).create(db.get(AuthoringWorkflow, workflow_id), LlmJobPhase.AUTHORING)
        db.commit()
    entered = Event()
    with sessions() as writer:
        LlmJobRepository(writer).finish(0, LlmJobState.SUCCEEDED)

        def finish_second():
            with sessions() as db:
                entered.set()
                LlmJobRepository(db).finish(1, LlmJobState.CANCELLED)
                db.commit()

        with ThreadPoolExecutor(max_workers=1) as pool:
            later = pool.submit(finish_second)
            try:
                assert entered.wait(2)
                with sessions() as reader:
                    assert LlmJobRepository(reader).watermarks() == (-1, 1)
            finally:
                writer.commit()
            later.result(timeout=3)
    with sessions() as db:
        assert LlmJobRepository(db).watermarks() == (1, 1)
