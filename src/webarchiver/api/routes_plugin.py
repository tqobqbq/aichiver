from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/plugin", tags=["plugin"])


@router.get("/status")
def plugin_status() -> dict[str, object]:
    return {
        "plugin": "ready",
        "stable_capabilities": ["human_handoff"],
        "experimental_capabilities": [],
        "offline_queue_supported": False,
        "browser_ingest_supported": False,
    }
