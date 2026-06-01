from __future__ import annotations

from typing import Any


DEFAULT_ROUTE_SCRIPT_ID = 0


def route_script_id_for_apex(apex_domain: Any) -> int:
    raw_value = getattr(apex_domain, "route_script_id", DEFAULT_ROUTE_SCRIPT_ID)
    if isinstance(raw_value, bool):
        return DEFAULT_ROUTE_SCRIPT_ID
    try:
        route_script_id = int(raw_value or DEFAULT_ROUTE_SCRIPT_ID)
    except (TypeError, ValueError):
        return DEFAULT_ROUTE_SCRIPT_ID
    return route_script_id if route_script_id > 0 else DEFAULT_ROUTE_SCRIPT_ID


def uses_default_route(apex_domain: Any) -> bool:
    return route_script_id_for_apex(apex_domain) == DEFAULT_ROUTE_SCRIPT_ID
