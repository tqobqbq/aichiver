from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/sites", tags=["sites"])


@router.get("")
def list_sites() -> dict[str, list]:
    return {"items": []}
