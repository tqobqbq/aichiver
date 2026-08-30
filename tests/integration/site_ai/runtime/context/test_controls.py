from __future__ import annotations

from sqlalchemy import text

from sqlalchemy.orm import Session

from aichiver.db.models.base import PROJECT_SECOND_NOW_SQL

from aichiver.db.models import CrawlPlan, SiteAiPackage

from aichiver.site_ai.runtime.context.controls import (
    DirectPeriodicControl,
)


def test_direct_controls_execute_against_postgresql(
    postgres_session: Session,
) -> None:
    db = postgres_session
    db.add(
        SiteAiPackage(id=7, is_active=True, current_commit_oid="package-7-commit")
    )
    db.flush()
    database_now = db.scalar(text(f"SELECT {PROJECT_SECOND_NOW_SQL}"))
    assert isinstance(database_now, int)

    periodic = DirectPeriodicControl(db, 7)
    registered = periodic.register("refresh", 60)
    assert registered.plan_id > 0
    assert registered.schedule_version == 0
    assert registered.next_run_at == database_now + 60
    assert periodic.disable("refresh").schedule_version == 1

    db.commit()

    stored_plan = db.get(CrawlPlan, registered.plan_id)
    assert stored_plan is not None
    assert not stored_plan.enabled
