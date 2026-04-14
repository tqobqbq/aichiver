from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.models import ScriptRoute


def normalize_apex_domain(value: str) -> str:
    return value.strip().lower()


class ScriptRouteRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def list_active_routes(self) -> list[ScriptRoute]:
        return (
            self.db.query(ScriptRoute)
            .filter(ScriptRoute.status == "active")
            .order_by(
                ScriptRoute.apex_domain.asc(),
                ScriptRoute.priority.desc(),
                ScriptRoute.id.asc(),
            )
            .all()
        )

    def create_route(
        self,
        *,
        apex_domain: str,
        script_id: int,
        source: str,
    ) -> ScriptRoute:
        row = ScriptRoute(
            apex_domain=normalize_apex_domain(apex_domain),
            script_id=script_id,
            source=source,
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row

    def activate_route(self, route_id: int, *, review_note: str | None = None) -> ScriptRoute:
        route = self.db.query(ScriptRoute).filter(ScriptRoute.id == route_id).one()
        now = datetime.now(UTC)
        (
            self.db.query(ScriptRoute)
            .filter(
                ScriptRoute.apex_domain == route.apex_domain,
                ScriptRoute.status == "active",
                ScriptRoute.id != route.id,
            )
            .update({"status": "disabled", "disabled_at": now}, synchronize_session=False)
        )
        route.status = "active"
        route.reviewed_at = now
        route.review_note = review_note
        route.enabled_at = now
        route.disabled_at = None
        self.db.commit()
        self.db.refresh(route)
        return route
