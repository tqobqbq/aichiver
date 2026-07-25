from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from webarchiver.db.concurrency import add_or_get_on_conflict
from webarchiver.db.models import ApexDomain, Base
from webarchiver.db.session import (
    SavepointSettlementError,
    ensure_savepoint_parent_transaction,
    release_savepoint,
    rollback_only_savepoint,
)
from webarchiver.site_ai.execution import _public_persistence_savepoint


@pytest.fixture()
def db() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def test_conflict_savepoint_release_waits_for_sqlite_outer_commit(db: Session) -> None:
    def lookup() -> ApexDomain | None:
        return (
            db.query(ApexDomain)
            .filter(ApexDomain.apex_hostname == "conflict-savepoint.test")
            .one_or_none()
        )

    # This read starts SQLAlchemy's logical transaction but, in pysqlite's
    # legacy mode, deliberately does not start a driver transaction.
    assert lookup() is None
    row = add_or_get_on_conflict(
        db,
        ApexDomain(apex_hostname="conflict-savepoint.test"),
        lookup,
    )
    assert row.id is not None

    db.rollback()

    assert lookup() is None


def test_public_persistence_savepoint_waits_for_sqlite_outer_commit(db: Session) -> None:
    assert db.query(ApexDomain).count() == 0
    with _public_persistence_savepoint(db):
        db.add(ApexDomain(apex_hostname="public-promotion.test"))
        db.flush()

    db.rollback()

    assert db.query(ApexDomain).count() == 0


def test_savepoint_parent_helper_is_noop_for_postgresql() -> None:
    class PostgreSqlBind:
        class Dialect:
            name = "postgresql"

        dialect = Dialect()

    class SessionDouble:
        def get_bind(self):
            return PostgreSqlBind()

        def connection(self):
            raise AssertionError("PostgreSQL must not receive a synthetic BEGIN")

    ensure_savepoint_parent_transaction(SessionDouble())  # type: ignore[arg-type]


def test_nested_rollback_cannot_clear_an_uncertain_root_settlement(db: Session) -> None:
    real_savepoint = db.begin_nested()

    class ReleasedThenFailed:
        def commit(self) -> None:
            real_savepoint.commit()
            raise RuntimeError("lost RELEASE acknowledgement")

    with pytest.raises(SavepointSettlementError, match="release was uncertain"):
        release_savepoint(db, ReleasedThenFailed())

    later_savepoint = db.begin_nested()
    later_savepoint.rollback()
    db.add(ApexDomain(apex_hostname="must-remain-blocked.test"))
    with pytest.raises(SavepointSettlementError, match="root transaction was aborted"):
        db.commit()

    db.rollback()
    db.add(ApexDomain(apex_hostname="allowed-after-root-reset.test"))
    db.commit()
    assert (
        db.query(ApexDomain)
        .filter(ApexDomain.apex_hostname == "allowed-after-root-reset.test")
        .count()
        == 1
    )


def test_rollback_only_savepoint_aborts_root_when_rollback_is_uncertain(
    db: Session,
    monkeypatch,
) -> None:
    real_savepoint = db.begin_nested()

    class RolledBackThenFailed:
        def rollback(self) -> None:
            real_savepoint.rollback()
            raise RuntimeError("lost rollback acknowledgement")

    monkeypatch.setattr(db, "begin_nested", lambda: RolledBackThenFailed())

    with pytest.raises(SavepointSettlementError, match="rollback was uncertain"):
        with rollback_only_savepoint(db):
            db.add(ApexDomain(apex_hostname="must-roll-back-root.test"))
            db.flush()

    assert db.query(ApexDomain).count() == 0
    db.add(ApexDomain(apex_hostname="must-remain-blocked.test"))
    with pytest.raises(SavepointSettlementError, match="root transaction was aborted"):
        db.commit()

    db.rollback()
