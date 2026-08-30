from __future__ import annotations

from datetime import UTC, datetime, timedelta

from aichiver.db.enums import ApexDomainStatus

from aichiver.db.models import ApexDomain, CrawlPlan, SiteAiPackage

from aichiver.application.execution.periodic.scheduler import PeriodicScheduler

from aichiver.time import encode_project_second

_NOW = datetime(2026, 8, 17, 12, tzinfo=UTC)

_NOW_SECOND = encode_project_second(_NOW)


def test_paused_lower_id_plan_does_not_starve_active_apex_plan(
    postgres_session_factory,
) -> None:
    with postgres_session_factory.begin() as setup:
        setup.add(
            SiteAiPackage(
                id=7,
                is_active=True,
                current_commit_oid="package-7-commit",
            )
        )
        setup.flush()
        setup.add_all(
            (
                ApexDomain(
                    id=11,
                    apex_hostname="paused.example",
                    site_ai_package_id=7,
                    status=ApexDomainStatus.PAUSED,
                ),
                ApexDomain(
                    id=12,
                    apex_hostname="active.example",
                    site_ai_package_id=7,
                    status=ApexDomainStatus.ACTIVE,
                ),
            )
        )
        setup.flush()
        setup.add_all(
            (
                CrawlPlan(
                    id=1,
                    site_ai_package_id=7,
                    apex_domain_id=11,
                    task_name="paused",
                    interval_seconds=60,
                    next_run_at=_NOW - timedelta(seconds=1),
                ),
                CrawlPlan(
                    id=2,
                    site_ai_package_id=7,
                    apex_domain_id=12,
                    task_name="active",
                    interval_seconds=60,
                    next_run_at=_NOW - timedelta(seconds=1),
                ),
            )
        )

    with postgres_session_factory() as db:
        selected = PeriodicScheduler().reserve_next(
            db,
            database_now=_NOW_SECOND,
        )

    assert selected is not None
    assert selected.plan_id == 2
    assert selected.task_name == "active"
