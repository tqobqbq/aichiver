from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/extractors", tags=["extractors"])


@router.get("")
def list_extractors() -> dict[str, list]:
    return {"items": []}
