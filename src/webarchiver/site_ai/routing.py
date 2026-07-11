from __future__ import annotations

from typing import Any


DEFAULT_ROUTE_SCRIPT_ID = 0


def normalize_route_script_id(value: object) -> int:
    """Normalize a route package script id.

    ``0`` is a real, executable default package script id, not a "no route" sentinel.
    Invalid or missing values fall back to the default route package.
    """
    if isinstance(value, bool):
        return DEFAULT_ROUTE_SCRIPT_ID
    try:
        route_script_id = int(value if value is not None else DEFAULT_ROUTE_SCRIPT_ID)
    except (TypeError, ValueError):
        return DEFAULT_ROUTE_SCRIPT_ID
    return route_script_id if route_script_id >= 0 else DEFAULT_ROUTE_SCRIPT_ID


def route_script_id_for_apex(apex_domain: Any) -> int:
    return normalize_route_script_id(getattr(apex_domain, "route_script_id", DEFAULT_ROUTE_SCRIPT_ID))


def route_script_id_segment(route_script_id: object) -> str:
    return str(normalize_route_script_id(route_script_id))


__all__ = [
    "DEFAULT_ROUTE_SCRIPT_ID",
    "normalize_route_script_id",
    "route_script_id_segment",
    "route_script_id_for_apex",
]
