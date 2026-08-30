from __future__ import annotations

from threading import Barrier, Thread

from uuid import UUID

import pytest

import sqlalchemy as sa

from sqlalchemy.orm import Session, sessionmaker

from aichiver.db.models import CrawlPlan, SiteAiPackage

from aichiver.site_ai.extensions.periodic import (
    PeriodicSelection,
    build_success_periodic_settlement,
)

from aichiver.site_ai.runtime.context.controls import (
    PeriodicMutationOverlay,
    PeriodicPlanMutation,
    PeriodicPlanView,
)

from aichiver.site_ai.runtime.settlement.errors import OperationSelectionConflict

from aichiver.site_ai.runtime.settlement.periodic import (
    apply_periodic_mutation_overlay,
    apply_periodic_settlement,
)

from aichiver.time import decode_project_second


def _periodic_selection(
    *,
    plan_id: int = 5,
    schedule_version: int = 3,
    task_name: str = "current",
    interval_seconds: int = 60,
    next_run_at: int = 100,
    package_id: int = 7,
    token: str = "abcdefab-cdef-4abc-9234-abcdefabcdef",
) -> PeriodicSelection:
    return PeriodicSelection(
        plan_id=plan_id,
        schedule_version=schedule_version,
        enabled=True,
        next_run_at=next_run_at,
        site_ai_package_id=package_id,
        task_name=task_name,
        interval_seconds=interval_seconds,
        apex_domain_id=None,
        last_settlement_token=None,
        consecutive_failures=0,
        settlement_token=UUID(token),
    )


def _plan_view(
    plan_id: int | None,
    *,
    package_id: int = 7,
    apex_id: int | None = None,
    name: str,
    interval_seconds: int = 60,
    enabled: bool = True,
    schedule_version: int = 0,
    next_run_at: int = 100,
) -> PeriodicPlanView:
    return PeriodicPlanView(
        plan_id=plan_id,
        package_id=package_id,
        apex_id=apex_id,
        name=name,
        interval_seconds=interval_seconds,
        enabled=enabled,
        schedule_version=schedule_version,
        next_run_at=next_run_at,
    )


def test_periodic_cas_executes_against_postgres(postgres_session: Session) -> None:
    postgres_session.add(
        SiteAiPackage(id=9, is_active=True, current_commit_oid="package-9-commit")
    )
    postgres_session.flush()
    postgres_session.add(
        CrawlPlan(
            id=5,
            site_ai_package_id=9,
            apex_domain_id=None,
            task_name="refresh",
            interval_seconds=60,
            enabled=True,
            next_run_at=decode_project_second(100),
            schedule_version=3,
            last_settlement_token=None,
            consecutive_failures=2,
            last_error="old",
        )
    )
    postgres_session.commit()
    selection = PeriodicSelection(
        plan_id=5,
        schedule_version=3,
        enabled=True,
        next_run_at=100,
        site_ai_package_id=9,
        task_name="refresh",
        interval_seconds=60,
        apex_domain_id=None,
        last_settlement_token=None,
        consecutive_failures=2,
        settlement_token=UUID("abcdefab-cdef-4abc-9234-abcdefabcdef"),
    )
    apply_periodic_settlement(
        postgres_session,
        build_success_periodic_settlement(selection, finished_at=110),
    )
    postgres_session.commit()
    row = (
        postgres_session.execute(
            sa.text(
                "SELECT schedule_version, last_run_at, next_run_at, "
                "consecutive_failures, last_error, last_settlement_token "
                "FROM crawl_plans WHERE id = 5"
            )
        )
        .mappings()
        .one()
    )
    assert row.schedule_version == 4
    assert row.last_run_at == 110
    assert row.next_run_at == 170
    assert row.consecutive_failures == 0
    assert row.last_error is None
    assert row.last_settlement_token == selection.settlement_token


def test_periodic_overlay_conflict_rolls_back_earlier_cas(
    postgres_session: Session,
) -> None:
    postgres_session.add(
        SiteAiPackage(id=17, is_active=True, current_commit_oid="package-17-commit")
    )
    postgres_session.flush()
    postgres_session.add_all(
        (
            CrawlPlan(
                id=5,
                site_ai_package_id=17,
                apex_domain_id=None,
                task_name="current",
                interval_seconds=60,
                enabled=True,
                next_run_at=decode_project_second(100),
                schedule_version=3,
                last_settlement_token=None,
                consecutive_failures=0,
            ),
            CrawlPlan(
                id=9,
                site_ai_package_id=17,
                apex_domain_id=None,
                task_name="other",
                interval_seconds=90,
                enabled=True,
                next_run_at=decode_project_second(100),
                schedule_version=1,
                last_settlement_token=None,
                consecutive_failures=0,
            ),
        )
    )
    postgres_session.commit()
    postgres_session.execute(
        sa.text("UPDATE crawl_plans SET schedule_version = 2 WHERE id = 9")
    )
    postgres_session.commit()

    selection = _periodic_selection(
        package_id=17,
        task_name="current",
    )
    stale = _plan_view(
        9,
        package_id=17,
        name="other",
        interval_seconds=90,
        schedule_version=1,
    )
    overlay = PeriodicMutationOverlay(
        selection,
        (
            PeriodicPlanMutation(
                stale,
                _plan_view(
                    9,
                    package_id=17,
                    name="other",
                    interval_seconds=90,
                    enabled=False,
                    schedule_version=1,
                ),
            ),
        ),
    )
    settlement = build_success_periodic_settlement(selection, finished_at=110)

    with pytest.raises(OperationSelectionConflict):
        apply_periodic_mutation_overlay(
            postgres_session,
            settlement,
            overlay,
            finished_at=110,
        )
    postgres_session.rollback()

    rows = postgres_session.execute(
        sa.text(
            "SELECT id, schedule_version, last_run_at FROM crawl_plans "
            "WHERE id IN (5, 9) ORDER BY id"
        )
    ).all()
    assert rows == [(5, 3, None), (9, 2, None)]


def test_cross_mutating_periodic_transactions_do_not_deadlock(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    with postgres_session_factory() as setup:
        setup.add(
            SiteAiPackage(
                id=77,
                is_active=True,
                current_commit_oid="package-77-commit",
            )
        )
        setup.flush()
        setup.add_all(
            (
                CrawlPlan(
                    id=71,
                    site_ai_package_id=77,
                    apex_domain_id=None,
                    task_name="alpha",
                    interval_seconds=60,
                    enabled=True,
                    next_run_at=decode_project_second(100),
                    schedule_version=0,
                    last_settlement_token=None,
                    consecutive_failures=0,
                ),
                CrawlPlan(
                    id=72,
                    site_ai_package_id=77,
                    apex_domain_id=None,
                    task_name="beta",
                    interval_seconds=60,
                    enabled=True,
                    next_run_at=decode_project_second(100),
                    schedule_version=0,
                    last_settlement_token=None,
                    consecutive_failures=0,
                ),
            )
        )
        setup.commit()

    alpha = _periodic_selection(
        plan_id=71,
        schedule_version=0,
        task_name="alpha",
        package_id=77,
        token="11111111-1111-4111-8111-111111111111",
    )
    beta = _periodic_selection(
        plan_id=72,
        schedule_version=0,
        task_name="beta",
        package_id=77,
        token="22222222-2222-4222-8222-222222222222",
    )
    alpha_view = _plan_view(71, package_id=77, name="alpha")
    beta_view = _plan_view(72, package_id=77, name="beta")
    cases = (
        (
            alpha,
            PeriodicMutationOverlay(
                alpha,
                (
                    PeriodicPlanMutation(
                        beta_view,
                        _plan_view(72, package_id=77, name="beta", enabled=False),
                    ),
                ),
            ),
        ),
        (
            beta,
            PeriodicMutationOverlay(
                beta,
                (
                    PeriodicPlanMutation(
                        alpha_view,
                        _plan_view(71, package_id=77, name="alpha", enabled=False),
                    ),
                ),
            ),
        ),
    )
    barrier = Barrier(2)
    outcomes: list[str] = []

    def settle(
        selection: PeriodicSelection,
        overlay: PeriodicMutationOverlay,
    ) -> None:
        with postgres_session_factory() as session:
            try:
                barrier.wait(timeout=5)
                apply_periodic_mutation_overlay(
                    session,
                    build_success_periodic_settlement(selection, finished_at=110),
                    overlay,
                    finished_at=110,
                )
                session.commit()
            except OperationSelectionConflict:
                session.rollback()
                outcomes.append("conflict")
            except BaseException as exc:  # pragma: no cover - diagnostic branch
                session.rollback()
                outcomes.append(f"{type(exc).__name__}: {exc}")
            else:
                outcomes.append("committed")

    threads = [Thread(target=settle, args=case, daemon=True) for case in cases]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert not any(thread.is_alive() for thread in threads)
    assert sorted(outcomes) == ["committed", "conflict"]
