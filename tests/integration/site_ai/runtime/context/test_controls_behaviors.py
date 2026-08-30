from __future__ import annotations

from uuid import UUID

import pytest

from sqlalchemy import select, text

from sqlalchemy.orm import Session, sessionmaker

from aichiver.db.models import ApexDomain, CrawlPlan, SiteAiPackage

from aichiver.site_ai.extensions.periodic import (
    PeriodicScheduleVersionOverflow,
    PeriodicSelection,
)

import aichiver.site_ai.runtime.context.controls as direct_controls

from aichiver.site_ai.runtime.context.controls import (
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
    monkeypatch.setattr(
        direct_controls,
        "_database_now",
        lambda _session: clock["now"],
    )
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


def _selection(
    *,
    schedule_version: int = 4,
    enabled: bool = True,
    interval_seconds: int = 60,
    next_run_at: int = 900,
) -> PeriodicSelection:
    return PeriodicSelection(
        plan_id=9,
        schedule_version=schedule_version,
        enabled=enabled,
        next_run_at=next_run_at,
        site_ai_package_id=7,
        task_name="refresh",
        interval_seconds=interval_seconds,
        apex_domain_id=None,
        last_settlement_token=None,
        consecutive_failures=0,
        settlement_token=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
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
    assert package_wide.next_run_at == 1_060
    assert apex_specific.apex_id == 11
    assert apex_specific.next_run_at == 1_030
    assert db.scalar(select(text("count(*)")).select_from(CrawlPlan)) == 2

    same = periodic.register("refresh", 60)
    assert same == package_wide

    changed = periodic.register("refresh", 120)
    assert changed.schedule_version == 1
    assert changed.interval_seconds == 120
    assert changed.next_run_at == 1_060

    disabled = periodic.disable("refresh")
    assert disabled.schedule_version == 2
    assert not disabled.enabled
    assert disabled.next_run_at == 1_060
    assert periodic.disable("refresh") == disabled

    _clock(db, 2_000)
    delayed = periodic.enable("refresh", run_now=False)
    assert delayed.schedule_version == 3
    assert delayed.enabled
    assert delayed.next_run_at == 2_120

    _clock(db, 3_000)
    immediate = periodic.enable("refresh")
    assert immediate.schedule_version == 4
    assert immediate.next_run_at == 3_000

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


def test_current_plan_mutations_fold_into_one_readable_final_overlay(
    direct_control_session: Session,
) -> None:
    db = direct_control_session
    periodic = DirectPeriodicControl(db, 7, periodic_selection=_selection())

    assert periodic.staged_mutations == ()
    assert periodic.register("refresh", 60).next_run_at == 900
    assert periodic.staged_mutations == ()

    first = periodic.disable("refresh")
    assert not first.enabled
    (mutation,) = periodic.staged_mutations
    assert mutation.plan_id == 9
    assert mutation.baseline is not None
    assert mutation.baseline.schedule_version == 4
    assert mutation.final is not None
    assert not mutation.final.enabled
    assert mutation.final.interval_seconds == 60
    assert mutation.final.next_run_at == 900

    periodic.register("refresh", 120)
    _clock(db, 2_000)
    periodic.enable("refresh", run_now=False)
    (mutation,) = periodic.staged_mutations
    assert mutation.final is not None
    assert mutation.final.enabled
    assert mutation.final.interval_seconds == 120
    assert mutation.final.next_run_at == 2_120

    periodic.unregister("refresh")
    (deleted,) = periodic.staged_mutations
    assert deleted.final is None

    _clock(db, 3_000)
    recreated = periodic.register("refresh", 30)
    assert recreated.enabled
    assert recreated.next_run_at == 3_030
    (recreated_mutation,) = periodic.staged_mutations
    assert recreated_mutation.final is not None
    assert recreated_mutation.final.next_run_at == 3_030
    assert db.scalar(select(text("count(*)")).select_from(CrawlPlan)) == 0


def test_current_delete_is_allowed_at_max_version_but_update_is_not(
    direct_control_session: Session,
) -> None:
    maximum = 2**31 - 1
    periodic = DirectPeriodicControl(
        direct_control_session,
        7,
        periodic_selection=_selection(schedule_version=maximum),
    )
    periodic.unregister("refresh")
    (deleted,) = periodic.staged_mutations
    assert deleted.final is None
    with pytest.raises(PeriodicScheduleVersionOverflow):
        periodic.register("refresh", 90)


def test_periodic_invocation_stages_every_plan_with_read_your_writes(
    direct_control_session: Session,
) -> None:
    db = direct_control_session
    immediate = DirectPeriodicControl(db, 7)
    existing = immediate.register("other", 90, apex_id=11)
    db.commit()

    periodic = DirectPeriodicControl(db, 7, periodic_selection=_selection())
    disabled = periodic.disable("other", apex_id=11)
    assert not disabled.enabled
    assert disabled.schedule_version == existing.schedule_version

    changed = periodic.register("other", 120, apex_id=11)
    assert not changed.enabled
    assert changed.interval_seconds == 120
    assert changed.schedule_version == existing.schedule_version

    created = periodic.register("new", 30)
    assert created.plan_id is None
    assert periodic.disable("new").enabled is False
    periodic.unregister("discarded")
    periodic.register("discarded", 15)
    periodic.unregister("discarded")

    db.expire_all()
    stored = _stored_plan(db, name="other", apex_id=11)
    assert stored is not None
    assert stored.enabled
    assert stored.interval_seconds == 90
    assert stored.schedule_version == existing.schedule_version
    assert _stored_plan(db, name="new", apex_id=None) is None
    assert _stored_plan(db, name="discarded", apex_id=None) is None

    mutations = periodic.staged_mutations
    assert len(mutations) == 2
    existing_mutation = next(item for item in mutations if item.plan_id is not None)
    new_mutation = next(item for item in mutations if item.plan_id is None)
    assert existing_mutation.baseline is not None
    assert existing_mutation.final is not None
    assert existing_mutation.final.interval_seconds == 120
    assert existing_mutation.final.enabled is False
    assert new_mutation.baseline is None
    assert new_mutation.final is not None
    assert new_mutation.final.name == "new"
    assert new_mutation.final.enabled is False

