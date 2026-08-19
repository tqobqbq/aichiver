from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.application.execution.periodic import plans
from aichiver.integer_limits import SIGNED_INT32_MAX


router = APIRouter(prefix="/api/crawl-plans", tags=["crawl-plans"])


@router.get("")
def list_crawl_plans(
    after_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return plans.list_crawl_plans(db, after_id=after_id, limit=limit)


@router.patch("/{plan_id}")
def update_crawl_plan(
    plan_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    allowed = {
        "expected_schedule_version",
        "enabled",
        "interval_seconds",
        "run_now",
    }
    if set(payload) - allowed:
        raise HTTPException(status_code=400, detail="crawl plan update has unknown fields")
    expected = payload.get("expected_schedule_version")
    if (
        isinstance(expected, bool)
        or not isinstance(expected, int)
        or not 0 <= expected <= SIGNED_INT32_MAX
    ):
        raise HTTPException(
            status_code=400,
            detail="expected_schedule_version must be a non-negative INTEGER",
        )
    enabled_value: bool | None = None
    if "enabled" in payload:
        enabled = payload["enabled"]
        if type(enabled) is not bool:
            raise HTTPException(status_code=400, detail="enabled must be boolean")
        enabled_value = enabled
    interval_value: int | None = None
    if "interval_seconds" in payload:
        interval = payload["interval_seconds"]
        if (
            isinstance(interval, bool)
            or not isinstance(interval, int)
            or not 1 <= interval <= SIGNED_INT32_MAX
        ):
            raise HTTPException(
                status_code=400,
                detail="interval_seconds must be a positive INTEGER",
            )
        interval_value = interval
    run_now_value = False
    if "run_now" in payload:
        run_now = payload["run_now"]
        if type(run_now) is not bool:
            raise HTTPException(status_code=400, detail="run_now must be boolean")
        run_now_value = run_now
    if set(payload) == {"expected_schedule_version"} or (
        set(payload) == {"expected_schedule_version", "run_now"}
        and payload.get("run_now") is False
    ):
        raise HTTPException(status_code=400, detail="crawl plan update is empty")
    try:
        return plans.update_crawl_plan(
            db,
            plan_id,
            expected_schedule_version=expected,
            enabled=enabled_value,
            interval_seconds=interval_value,
            run_now=run_now_value,
        )
    except plans.CrawlPlanNotFound as exc:
        raise HTTPException(status_code=404, detail="crawl plan not found") from exc
    except plans.CrawlPlanVersionChanged as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "reason": "crawl_plan_version_changed",
                "current_schedule_version": exc.current_schedule_version,
            },
        ) from exc
