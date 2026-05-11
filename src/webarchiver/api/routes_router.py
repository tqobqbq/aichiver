from __future__ import annotations

from fastapi import APIRouter

from webarchiver.api.runtime import router_service

router = APIRouter(prefix="/api/router", tags=["router"])
service = router_service


@router.get("")
def show_router_map() -> dict[str, object]:
    return {"domain_script_map": service.get_router_map()}


@router.get("/preview/{apex_domain}")
def preview_router_mapping(apex_domain: str) -> dict[str, object]:
    return service.preview_router_mapping(apex_domain)
