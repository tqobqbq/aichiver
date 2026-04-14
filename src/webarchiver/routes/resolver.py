from __future__ import annotations

from urllib.parse import urlparse

from sqlalchemy.orm import Session

from webarchiver.routes.cache import RouteCache
from webarchiver.routes.repository import ScriptRouteRepository


def extract_apex_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


class RouteResolver:
    def __init__(self, cache: RouteCache) -> None:
        self.cache = cache

    def reload(self, db: Session) -> dict[str, dict[str, object]]:
        rows = ScriptRouteRepository(db).list_active_routes()
        payload: dict[str, dict[str, object]] = {}
        for row in rows:
            if row.apex_domain not in payload:
                payload[row.apex_domain] = {
                    "script_id": row.script_id,
                    "route_id": row.id,
                    "priority": row.priority,
                }
        self.cache.replace(payload)
        return payload

    def resolve(self, *, db: Session, url: str) -> dict[str, object]:
        if self.cache.expired():
            self.reload(db)
        apex_domain = extract_apex_domain(url)
        route = self.cache.get(apex_domain)
        if route is None:
            raise LookupError(f"No active route for apex domain: {apex_domain}")
        return route
