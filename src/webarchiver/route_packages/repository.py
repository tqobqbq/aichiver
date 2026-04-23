from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.models import DomainRoutePackage


class RoutePackageRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def load_active_map(self) -> dict[int, int]:
        rows = (
            self.db.query(DomainRoutePackage)
            .filter(DomainRoutePackage.status == "active")
            .order_by(
                DomainRoutePackage.version.desc(),
                DomainRoutePackage.id.asc(),
            )
            .all()
        )
        return {row.apex_domain_id: row.folder_id for row in rows}

    def activate_package(self, *, package_id: int, review_note: str | None = None) -> DomainRoutePackage:
        package = self.db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        now = datetime.now(UTC)
        (
            self.db.query(DomainRoutePackage)
            .filter(
                DomainRoutePackage.apex_domain_id == package.apex_domain_id,
                DomainRoutePackage.status == "active",
                DomainRoutePackage.id != package.id,
            )
            .update({"status": "disabled", "disabled_at": now}, synchronize_session=False)
        )
        package.status = "active"
        package.reviewed_at = now
        package.review_note = review_note
        package.enabled_at = now
        package.disabled_at = None
        self.db.commit()
        self.db.refresh(package)
        return package
