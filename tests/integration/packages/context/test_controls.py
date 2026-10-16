from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.models import CrawlPlan, SiteAiPackage
from aichiver.db.models.base import DATABASE_PROJECT_SECOND
from aichiver.integer_limits import SIGNED_INT32_MIN
from aichiver.packages.context.controls import DirectPeriodicControl
from aichiver.time import decode_project_second


def test_direct_controls_execute_against_postgresql(
    postgres_session: Session,
) -> None:
    db = postgres_session
    db.add(
        SiteAiPackage(id=7, is_active=True, current_commit_oid="package-7-commit")
    )
    db.flush()
    database_now = decode_project_second(db.scalar(select(DATABASE_PROJECT_SECOND)))

    periodic = DirectPeriodicControl(db, 7)
    registered = periodic.register("refresh", 60)
    assert registered.plan_id == SIGNED_INT32_MIN
    assert registered.schedule_version == 0
    assert timedelta(seconds=60) <= registered.next_run_at - database_now <= timedelta(seconds=61)
    assert periodic.disable("refresh").schedule_version == 1

    db.commit()

    stored_plan = db.get(CrawlPlan, registered.plan_id)
    assert stored_plan is not None
    assert not stored_plan.enabled
