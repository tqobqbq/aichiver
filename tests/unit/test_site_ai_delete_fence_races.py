from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, local

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from webarchiver.db.models import ApexDomain, Base, LlmJob, SiteAiPackage
from webarchiver.site_ai.delete_workflow import PackageDeleteStore
from webarchiver.site_ai.workflow_state import (
    OP_DELETE,
    OP_REUSE,
    OP_SELECT,
    PACKAGE_ACTIVE,
    PACKAGE_UPDATING,
    STATE_ABORTING,
    STATE_ACTIVATION_FAILED,
    STATE_DRAINING,
    STATE_FENCING,
    STATE_GENERATING,
    WorkflowConflict,
)
from webarchiver.site_ai.workflow_store import WorkflowStore


NOW = datetime(2026, 8, 5, tzinfo=UTC)
PACKAGE_A = 1
PACKAGE_B = 2


class _Database:
    def __init__(self, sessions) -> None:
        self.sessions = sessions
        self._thread = local()

    @contextmanager
    def observe_write_attempt(self, attempted: Event):
        previous = getattr(self._thread, "write_attempt", None)
        self._thread.write_attempt = attempted
        try:
            yield
        finally:
            self._thread.write_attempt = previous

    def observe_statement(self, statement: str) -> None:
        attempted = getattr(self._thread, "write_attempt", None)
        if attempted is not None and statement.strip().upper() == "BEGIN IMMEDIATE":
            attempted.set()


@pytest.fixture
def database(tmp_path: Path):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'delete-fence-races.sqlite3'}",
        connect_args={"check_same_thread": False, "timeout": 5.0},
        poolclass=NullPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _configure_sqlite(connection, _record) -> None:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")

    Base.metadata.create_all(engine)
    sessions = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
        future=True,
    )
    database = _Database(sessions)

    @event.listens_for(engine, "before_cursor_execute")
    def _observe_write_attempt(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        database.observe_statement(statement)

    with sessions.begin() as db:
        db.add(SiteAiPackage(id=0, status=PACKAGE_ACTIVE))
    yield database
    engine.dispose()


def _seed(database: _Database, *, include_b: bool = False) -> int:
    with database.sessions.begin() as db:
        db.add(SiteAiPackage(id=PACKAGE_A, status=PACKAGE_ACTIVE))
        if include_b:
            db.add(SiteAiPackage(id=PACKAGE_B, status=PACKAGE_ACTIVE))
        db.flush()
        apex = ApexDomain(
            apex_hostname="race.example",
            site_ai_package_id=PACKAGE_A,
        )
        db.add(apex)
        db.flush()
        return int(apex.id)


def _coordination_state(db) -> tuple[tuple[tuple[object, ...], ...], ...]:
    packages = tuple(
        (int(row.id), row.status)
        for row in db.scalars(select(SiteAiPackage).order_by(SiteAiPackage.id))
    )
    apexes = tuple(
        (
            int(row.id),
            int(row.site_ai_package_id),
            row.pending_site_ai_package_id,
            bool(row.site_ai_package_waiting),
        )
        for row in db.scalars(select(ApexDomain).order_by(ApexDomain.id))
    )
    jobs = tuple(
        (
            int(row.id),
            row.apex_domain_id,
            row.target_package_id,
            row.operation,
            row.state,
            row.review_instruction,
            row.candidate_digest,
            row.claim_owner,
            int(row.claim_epoch),
            row.claim_expires_at,
        )
        for row in db.scalars(select(LlmJob).order_by(LlmJob.id))
    )
    return packages, apexes, jobs


def _committed_state(database: _Database):
    with database.sessions() as db:
        return _coordination_state(db)


def _claim(store: WorkflowStore, job_id: int, *, state: str = STATE_GENERATING):
    return store.take_claim(
        job_id,
        owner="worker",
        now=NOW,
        expires_at=NOW + timedelta(minutes=5),
        states=(state,),
    )


def test_committed_null_target_workflow_wins_race_with_delete_fence(database) -> None:
    apex_id = _seed(database)
    workflow_ready = Event()
    release_workflow = Event()
    fence_attempted = Event()

    def hold_workflow_transaction():
        with database.sessions.begin() as db:
            opened = WorkflowStore(db).begin_apex_workflow(apex_id)
            expected = _coordination_state(db)
            workflow_ready.set()
            assert release_workflow.wait(timeout=5)
            return opened, expected

    def fence_package():
        with database.observe_write_attempt(fence_attempted):
            with database.sessions.begin() as db:
                return PackageDeleteStore(db).fence(PACKAGE_A)

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(hold_workflow_transaction)
        try:
            assert workflow_ready.wait(timeout=5)
            contender = pool.submit(fence_package)
            assert fence_attempted.wait(timeout=5)
            assert not contender.done()
        finally:
            release_workflow.set()

        opened, expected = holder.result(timeout=5)
        with pytest.raises(WorkflowConflict):
            contender.result(timeout=5)

    assert opened.operation == OP_SELECT
    assert opened.target_package_id is None
    assert _committed_state(database) == expected
    with database.sessions() as db:
        assert db.get(SiteAiPackage, PACKAGE_A).status == PACKAGE_ACTIVE
        apex = db.get(ApexDomain, apex_id)
        assert apex.site_ai_package_id == PACKAGE_A
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is True
        assert db.query(LlmJob).filter(LlmJob.operation == OP_DELETE).count() == 0


def test_committed_delete_fence_wins_race_with_null_target_workflow(database) -> None:
    apex_id = _seed(database)
    fence_ready = Event()
    release_fence = Event()
    workflow_attempted = Event()

    def hold_fence_transaction():
        with database.sessions.begin() as db:
            fence = PackageDeleteStore(db).fence(PACKAGE_A)
            expected = _coordination_state(db)
            fence_ready.set()
            assert release_fence.wait(timeout=5)
            return fence, expected

    def begin_workflow():
        with database.observe_write_attempt(workflow_attempted):
            with database.sessions.begin() as db:
                return WorkflowStore(db).begin_apex_workflow(apex_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(hold_fence_transaction)
        try:
            assert fence_ready.wait(timeout=5)
            contender = pool.submit(begin_workflow)
            assert workflow_attempted.wait(timeout=5)
            assert not contender.done()
        finally:
            release_fence.set()

        fence, expected = holder.result(timeout=5)
        with pytest.raises(WorkflowConflict):
            contender.result(timeout=5)

    assert fence.job.operation == OP_DELETE
    assert fence.job.state == STATE_FENCING
    assert _committed_state(database) == expected
    with database.sessions() as db:
        assert db.get(SiteAiPackage, PACKAGE_A).status == PACKAGE_UPDATING
        apex = db.get(ApexDomain, apex_id)
        assert apex.site_ai_package_id == PACKAGE_A
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False
        assert db.query(LlmJob).count() == 1


def test_activation_failed_reuse_is_deleted_before_its_current_package(database) -> None:
    apex_id = _seed(database, include_b=True)
    with database.sessions.begin() as db:
        store = WorkflowStore(db)
        opened = store.begin_apex_workflow(apex_id)
        lease = _claim(store, opened.job_id)
        selected = store.select_existing_target(lease.token, PACKAGE_B)
        store.fence_runtime_change(lease.token)
        store.request_abort(lease.token)

    assert selected.operation == OP_REUSE
    with database.sessions.begin() as db:
        store = WorkflowStore(db)
        abort = _claim(store, opened.job_id, state=STATE_ABORTING)
        failed = store.settle_abort_after_accepted_advance(abort.token)
    assert failed.state == STATE_ACTIVATION_FAILED

    before_a_delete = _committed_state(database)
    with pytest.raises(WorkflowConflict):
        with database.sessions.begin() as db:
            PackageDeleteStore(db).fence(PACKAGE_A)
    assert _committed_state(database) == before_a_delete

    with database.sessions.begin() as db:
        b_fence = PackageDeleteStore(db).fence(PACKAGE_B)
    assert b_fence.took_over_writer is True
    assert b_fence.ticket.job_id == opened.job_id
    assert b_fence.job.operation == OP_DELETE
    assert b_fence.job.state == STATE_FENCING

    with database.sessions.begin() as db:
        b_plan = PackageDeleteStore(db).plan_replacements(b_fence.ticket)
    assert b_plan.replacements == ()
    with database.sessions() as db:
        apex = db.get(ApexDomain, apex_id)
        assert apex.site_ai_package_id == PACKAGE_A
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False
        assert db.get(LlmJob, opened.job_id).state == STATE_DRAINING

    with database.sessions.begin() as db:
        PackageDeleteStore(db).finalize(
            b_plan,
            verified_replacement_package_ids=(),
        )
    with database.sessions() as db:
        assert db.get(SiteAiPackage, PACKAGE_B) is None
        assert db.get(LlmJob, opened.job_id) is None

    with database.sessions.begin() as db:
        a_fence = PackageDeleteStore(db).fence(PACKAGE_A)
    with database.sessions.begin() as db:
        a_plan = PackageDeleteStore(db).plan_replacements(a_fence.ticket)
    assert a_plan.as_mapping() == {apex_id: 0}
    with database.sessions.begin() as db:
        PackageDeleteStore(db).finalize(
            a_plan,
            verified_replacement_package_ids=(0,),
        )

    with database.sessions() as db:
        apex = db.get(ApexDomain, apex_id)
        assert apex.site_ai_package_id == 0
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False
        assert db.get(SiteAiPackage, PACKAGE_A) is None
        assert db.query(LlmJob).count() == 0
