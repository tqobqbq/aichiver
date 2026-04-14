from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/crawl-jobs", tags=["crawl-jobs"])


@router.get("")
def list_crawl_jobs() -> dict[str, list]:
    return {"items": []}
