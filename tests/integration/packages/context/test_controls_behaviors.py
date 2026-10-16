from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

import aichiver.packages.context.controls as direct_controls
from aichiver.db.models import ApexDomain, CrawlPlan, SiteAiPackage
from aichiver.time import PROJECT_EPOCH_UTC
from aichiver.packages.context.controls import (
    DirectPeriodicControl,
    PeriodicPlanConflict,
    PeriodicPlanNotFound,
    PeriodicPlanView,
)

pytestmark = pytest.mark.integration


@pytest.fixture()
def direct_control_session(
    postgres_database_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> Session:
    clock = {"now": 1_000}
    monkeypatch.setattr(direct_controls, "_now", lambda _session: _at(clock["now"]))
    sessions = sessionmaker(
        bind=postgres_database_engine,
        autoflush=False,
        expire_on_commit=False,
        future=True,
    )
    with sessions() as session:
        session.add(
            SiteAiPackage(
                id=7,
                is_active=True,
                current_commit_oid="c" * 40,
            )
        )
        session.flush()
        session.add(
            ApexDomain(
                id=11,
                apex_hostname="example.com",
                site_ai_package_id=7,
            )
        )
        session.commit()
        session.info["test_clock"] = clock
        yield session


def _at(second: int):
    return PROJECT_EPOCH_UTC + timedelta(seconds=second)


def _clock(session: Session, value: int) -> None:
    session.info["test_clock"]["now"] = value


def _stored_plan(
    session: Session,
    *,
    name: str,
    apex_id: int | None,
) -> CrawlPlan | None:
    apex_predicate = (
        CrawlPlan.apex_domain_id.is_(None)
        if apex_id is None
        else CrawlPlan.apex_domain_id == apex_id
    )
    return session.scalar(
        select(CrawlPlan).where(
            CrawlPlan.task_name == name,
            apex_predicate,
        )
    )


def test_periodic_registration_uses_explicit_scope_clock_and_versioned_changes(
    direct_control_session: Session,
) -> None:
    db = direct_control_session
    periodic = DirectPeriodicControl(db, 7)

    package_wide = periodic.register("refresh", 60)
    apex_specific = periodic.register("refresh", 30, apex_id=11)

    assert package_wide.apex_id is None
    assert package_wide.enabled
    assert package_wide.schedule_version == 0
    assert package_wide.next_run_at == _at(1_060)
    assert apex_specific.apex_id == 11
    assert apex_specific.next_run_at == _at(1_030)
    assert db.scalar(select(text("count(*)")).select_from(CrawlPlan)) == 2

    same = periodic.register("refresh", 60)
    assert same == package_wide

    changed = periodic.register("refresh", 120)
    assert changed.schedule_version == 1
    assert changed.interval_seconds == 120
    assert changed.next_run_at == _at(1_060)

    disabled = periodic.disable("refresh")
    assert disabled.schedule_version == 2
    assert not disabled.enabled
    assert disabled.next_run_at == _at(1_060)
    assert periodic.disable("refresh") == disabled

    _clock(db, 2_000)
    delayed = periodic.enable("refresh", run_now=False)
    assert delayed.schedule_version == 3
    assert delayed.enabled
    assert delayed.next_run_at == _at(2_120)

    _clock(db, 3_000)
    immediate = periodic.enable("refresh")
    assert immediate.schedule_version == 4
    assert immediate.next_run_at == _at(3_000)

    periodic.unregister("refresh", apex_id=11)
    assert _stored_plan(db, name="refresh", apex_id=11) is None
    assert _stored_plan(db, name="refresh", apex_id=None) is not None
    periodic.unregister("refresh", apex_id=11)


def test_periodic_missing_plan_and_stale_version_fail_explicitly(
    direct_control_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = direct_control_session
    periodic = DirectPeriodicControl(db, 7)
    with pytest.raises(PeriodicPlanNotFound):
        periodic.enable("missing")

    stored = periodic.register("refresh", 60)
    db.execute(
        text("UPDATE crawl_plans SET schedule_version = 2 " "WHERE id = :plan_id"),
        {"plan_id": stored.plan_id},
    )
    stale = PeriodicPlanView(
        plan_id=stored.plan_id,
        package_id=stored.package_id,
        apex_id=stored.apex_id,
        name=stored.name,
        interval_seconds=stored.interval_seconds,
        enabled=stored.enabled,
        schedule_version=1,
        next_run_at=stored.next_run_at,
    )
    monkeypatch.setattr(periodic, "_read", lambda _name, _apex: stale)
    with pytest.raises(PeriodicPlanConflict):
        periodic.disable("refresh")


def test_periodic_plans_commit_and_roll_back_with_the_root_transaction(
    direct_control_session: Session,
) -> None:
    db = direct_control_session

    DirectPeriodicControl(db, 7).register("refresh", 60)
    db.rollback()
    assert _stored_plan(db, name="refresh", apex_id=None) is None

    periodic = DirectPeriodicControl(db, 7)
    registered = periodic.register("refresh", 60)
    disabled = periodic.disable("refresh")
    db.commit()

    db.expire_all()
    stored = _stored_plan(db, name="refresh", apex_id=None)
    assert stored is not None
    assert stored.id == registered.plan_id
    assert not stored.enabled
    assert stored.schedule_version == disabled.schedule_version == 1
