"""Operator-facing crawl-plan queries and compare-and-swap updates."""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from aichiver.db.list_search import SearchMode, numeric_id
from aichiver.db.models import CrawlPlan
from aichiver.db.models.base import DATABASE_PROJECT_SECOND
from aichiver.time import unix_seconds


class CrawlPlanNotFound(LookupError):
    """The requested crawl plan does not exist."""


class CrawlPlanVersionChanged(RuntimeError):
    """The crawl plan changed after the caller observed it."""

    def __init__(self, current_schedule_version: int) -> None:
        super().__init__("crawl plan schedule version changed")
        self.current_schedule_version = current_schedule_version


def list_crawl_plans(
    db: Session,
    *,
    before_id: int | None,
    limit: int,
    offset: int = 0,
    q: str = "",
    match: SearchMode = "exact",
) -> dict[str, object]:
    query = db.query(CrawlPlan)
    if before_id is not None:
        query = query.filter(CrawlPlan.id < before_id)
    if q:
        identity = numeric_id(q)
        query = query.filter(CrawlPlan.task_name.icontains(q, autoescape=True) if match == "contains"
                             else CrawlPlan.id == identity if identity is not None else CrawlPlan.task_name == q)
    rows = query.order_by(CrawlPlan.id.desc()).offset(offset).limit(limit + 1).all()
    page = rows[:limit]
    return {
        "items": [_serialize(row) for row in page],
        "has_more": len(rows) > limit,
        "next_cursor": page[-1].id if len(rows) > limit and page else None,
    }


def update_crawl_plan(
    db: Session,
    plan_id: int,
    *,
    expected_schedule_version: int,
    enabled: bool | None,
    interval_seconds: int | None,
    run_now: bool,
) -> dict[str, object]:
    values: dict[str, object] = {
        "schedule_version": CrawlPlan.schedule_version + 1,
    }
    if enabled is not None:
        values["enabled"] = enabled
    if interval_seconds is not None:
        values["interval_seconds"] = interval_seconds
    if run_now:
        values["next_run_at"] = DATABASE_PROJECT_SECOND

    row = db.execute(
        update(CrawlPlan)
        .where(
            CrawlPlan.id == plan_id,
            CrawlPlan.schedule_version == expected_schedule_version,
        )
        .values(**values)
        .returning(CrawlPlan)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    if row is None:
        current = db.get(CrawlPlan, plan_id)
        if current is None:
            raise CrawlPlanNotFound(plan_id)
        raise CrawlPlanVersionChanged(int(current.schedule_version))
    db.commit()
    return _serialize(row)


def _serialize(row: CrawlPlan) -> dict[str, object]:
    return {
        "id": row.id,
        "site_ai_package_id": row.site_ai_package_id,
        "apex_domain_id": row.apex_domain_id,
        "task_name": row.task_name,
        "interval_seconds": row.interval_seconds,
        "enabled": row.enabled,
        "schedule_version": row.schedule_version,
        "next_run_at": unix_seconds(row.next_run_at),
        "last_run_at": unix_seconds(row.last_run_at),
        "consecutive_failures": row.consecutive_failures,
        "last_error": row.last_error,
    }


__all__ = [
    "CrawlPlanNotFound",
    "CrawlPlanVersionChanged",
    "list_crawl_plans",
    "update_crawl_plan",
]
