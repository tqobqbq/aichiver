from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from webarchiver.db.bootstrap import (
    bootstrap_database,
    ensure_default_site_ai_package,
)
from webarchiver.db.models import (
    ApexDomain,
    Base,
    CrawlPlan,
    LlmJob,
    SchemeCode,
    SiteAiPackage,
)


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record) -> None:
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def test_default_package_seed_is_idempotent(db: Session) -> None:
    first = ensure_default_site_ai_package(db)
    second = ensure_default_site_ai_package(db)
    db.commit()

    assert first is second
    assert (first.id, first.status) == (0, "active")
    assert db.scalars(select(SiteAiPackage)).all() == [first]


def test_default_package_seed_fails_closed_on_corrupt_zero_row(db: Session) -> None:
    db.add(SiteAiPackage(id=0, status="updating"))
    db.commit()

    with pytest.raises(RuntimeError, match="package 0"):
        ensure_default_site_ai_package(db)

    assert db.get(SiteAiPackage, 0).status == "updating"


def test_bootstrap_seeds_required_rows_in_a_fresh_schema() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        result = bootstrap_database(db)

        assert result == {"default_package_id": 0}
        assert db.get(SiteAiPackage, 0).status == "active"
        assert set(db.scalars(select(SchemeCode.name))) == {"http", "https"}
    engine.dispose()


def test_deleted_package_ids_are_not_reused(db: Session) -> None:
    ensure_default_site_ai_package(db)
    first = SiteAiPackage()
    db.add(first)
    db.commit()
    assert first.id == 1

    db.delete(first)
    db.commit()
    second = SiteAiPackage()
    db.add(second)
    db.commit()

    assert second.id == 2


def test_apex_defaults_to_zero_and_restricts_deleting_its_package(db: Session) -> None:
    default_package = ensure_default_site_ai_package(db)
    apex = ApexDomain(apex_hostname="example.com")
    db.add(apex)
    db.commit()

    assert apex.site_ai_package_id == 0
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is False

    db.delete(default_package)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    assert db.get(SiteAiPackage, 0) is not None


def test_plan_identity_and_job_claim_epoch_are_database_backed(db: Session) -> None:
    ensure_default_site_ai_package(db)
    first_apex = ApexDomain(apex_hostname="example.com")
    second_apex = ApexDomain(apex_hostname="example.net")
    db.add_all([first_apex, second_apex])
    db.flush()
    now = datetime.now(UTC)
    db.add_all(
        [
            CrawlPlan(
                apex_domain_id=first_apex.id,
                entrypoint="incremental",
                next_run_at=now,
            ),
            CrawlPlan(
                apex_domain_id=second_apex.id,
                entrypoint="incremental",
                next_run_at=now,
            ),
        ]
    )
    job = LlmJob(
        apex_domain_id=first_apex.id,
        operation="create",
        state="generating",
    )
    db.add(job)
    db.commit()

    assert job.claim_epoch == 0

    db.add(
        CrawlPlan(
            apex_domain_id=first_apex.id,
            entrypoint="incremental",
            next_run_at=now,
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
