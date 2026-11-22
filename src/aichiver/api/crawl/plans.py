from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.crawl.periodic import plans
from aichiver.db.list_search import SearchMode
from aichiver.integer_limits import SIGNED_INT32_MAX

router = APIRouter(prefix="/api/crawl-plans", tags=["crawl-plans"])


class CrawlPlanUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_schedule_version: int = Field(ge=0, le=SIGNED_INT32_MAX)
    enabled: bool | None = None
    interval_seconds: int | None = Field(default=None, ge=1, le=SIGNED_INT32_MAX)
    run_now: bool = False

    @field_validator("enabled", "interval_seconds", mode="before")
    @classmethod
    def reject_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("crawl plan values must not be null")
        return value

    @model_validator(mode="after")
    def require_update(self) -> CrawlPlanUpdate:
        if self.enabled is None and self.interval_seconds is None and not self.run_now:
            raise ValueError("crawl plan update is empty")
        return self


@router.get("")
def list_crawl_plans(
    before_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=2147483647),
    q: str = Query(default="", max_length=200),
    match: SearchMode = "exact",
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return plans.list_crawl_plans(db, before_id=before_id, limit=limit, offset=offset, q=q.strip(), match=match)


@router.patch("/{plan_id}")
def update_crawl_plan(
    plan_id: int,
    payload: CrawlPlanUpdate,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return plans.update_crawl_plan(
            db,
            plan_id,
            expected_schedule_version=payload.expected_schedule_version,
            enabled=payload.enabled,
            interval_seconds=payload.interval_seconds,
            run_now=payload.run_now,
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
