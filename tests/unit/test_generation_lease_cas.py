from __future__ import annotations

from datetime import UTC, datetime
from typing import Callable

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.models import ApexDomain, SiteAiPackage
from webarchiver.db.session import Base
from webarchiver.site_ai.generation_lease import (
    GenerationLeaseConflict,
    current_generation_lease,
    generation_subject_version,
    reserve_generation_lease,
)
from webarchiver.site_ai.generation_workflow import (
    _lock_rewrite_subject,
    _reserve_rewrite_transaction,
)


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _change_status(apex: ApexDomain) -> None:
    apex.status = "active"


def _change_route(apex: ApexDomain) -> None:
    apex.route_script_id = 73


def _delete_apex(apex: ApexDomain) -> None:
    apex.is_deleted = True


@pytest.mark.parametrize("invalid", [True, 1.5, "2026-07-25T00:00:00+00:00"])
def test_generation_lease_requires_integer_unix_seconds(invalid: object) -> None:
    apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        status="active",
        route_script_id=0,
    )
    lease = reserve_generation_lease(
        apex,
        operation="generate",
        subject_version=generation_subject_version({"apex": 1}),
        now=datetime(2026, 7, 25, 1, 2, 3, 456789, tzinfo=UTC),
    )
    assert lease is not None
    raw = dict(apex.notes_json["site_ai_generation_lease"])
    assert isinstance(raw["started_at"], int)
    assert isinstance(raw["expires_at"], int)
    assert current_generation_lease(apex) == lease
    raw["started_at"] = invalid
    apex.notes_json = {"site_ai_generation_lease": raw}

    with pytest.raises(GenerationLeaseConflict, match="malformed"):
        current_generation_lease(apex)


@pytest.mark.parametrize(
    "mutate_apex",
    (_change_status, _change_route, _delete_apex),
    ids=("status", "route", "deleted"),
)
def test_rewrite_final_cas_rejects_apex_state_drift(
    db,
    mutate_apex: Callable[[ApexDomain], None],
) -> None:
    now = datetime(2026, 7, 25, tzinfo=UTC)
    apex = ApexDomain(
        apex_hostname="example.com",
        status="paused",
        route_script_id=0,
    )
    db.add(apex)
    db.flush()
    package = SiteAiPackage(
        apex_domain_id=apex.id,
        apex_hostname=apex.apex_hostname,
        package_path="/tmp/rewrite-cas-package",
        status="frozen",
        staging_run_id="rewrite-cas",
    )
    db.add(package)
    db.commit()

    reservation = _reserve_rewrite_transaction(
        db,
        package_id=int(package.id),
        instruction="repair selectors",
        now_fn=lambda: now,
    )
    assert not isinstance(reservation, dict)
    lease, _agent_apex, _context = reservation

    current_apex = db.get(ApexDomain, int(apex.id))
    assert current_apex is not None
    mutate_apex(current_apex)
    db.commit()

    with pytest.raises(GenerationLeaseConflict, match="replaced, expired, or changed"):
        _lock_rewrite_subject(
            db,
            lease=lease,
            instruction="repair selectors",
            now=now,
        )
