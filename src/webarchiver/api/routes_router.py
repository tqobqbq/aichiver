from __future__ import annotations

from fastapi import APIRouter, HTTPException

from webarchiver.router_admin import RouterAdminError, get_router_map, register_domain_script

router = APIRouter(prefix="/api/router", tags=["router"])


@router.get("")
def show_router_map() -> dict[str, object]:
    return {"domain_script_map": get_router_map()}


@router.get("/preview/{apex_domain}")
def preview_router_mapping(apex_domain: str) -> dict[str, object]:
    mapping = get_router_map()
    normalized = apex_domain.strip().lower()
    return {"apex_domain": normalized, "script_path": mapping.get(normalized), "mapped": normalized in mapping}


@router.post("/register")
def add_router_mapping(payload: dict[str, str]) -> dict[str, object]:
    apex_domain = (payload.get("apex_domain") or "").strip().lower()
    script_path = (payload.get("script_path") or "").strip()
    if not apex_domain or not script_path:
        raise HTTPException(status_code=400, detail="apex_domain and script_path are required")
    try:
        register_domain_script(apex_domain, script_path)
    except RouterAdminError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"apex_domain": apex_domain, "script_path": script_path, "domain_script_map": get_router_map()}
