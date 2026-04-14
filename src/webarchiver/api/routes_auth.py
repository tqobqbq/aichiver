from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.get("/status")
def auth_status() -> dict[str, str]:
    return {"auth": "configured", "mode": "local-password"}
