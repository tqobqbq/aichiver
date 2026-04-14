from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/plugin", tags=["plugin"])


@router.get("/status")
def plugin_status() -> dict[str, object]:
    return {"plugin": "ready", "offline_queue_supported": True}
