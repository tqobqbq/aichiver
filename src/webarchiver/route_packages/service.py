from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.models import DomainRoutePackage
from webarchiver.route_packages.repository import RoutePackageRepository


class RoutePackageServiceError(RuntimeError):
    pass


class RoutePackageService:
    def review_package(self, db: Session, package_id: int, *, review_note: str | None) -> DomainRoutePackage:
        package = db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        if package.status != "draft":
            raise RoutePackageServiceError(f"Package {package_id} has status '{package.status}', expected 'draft'")
        package.status = "reviewed"
        package.reviewed_at = datetime.now(UTC)
        package.review_note = review_note
        db.commit()
        db.refresh(package)
        return package

    def activate_package(self, db: Session, package_id: int, *, review_note: str | None) -> DomainRoutePackage:
        package = db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        if package.status != "reviewed":
            raise RoutePackageServiceError(f"Package {package_id} has status '{package.status}', expected 'reviewed'")
        repo = RoutePackageRepository(db)
        return repo.activate_package(package_id=package_id, review_note=review_note)

    def rollback(self, db: Session, package_id: int) -> DomainRoutePackage:
        db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        repo = RoutePackageRepository(db)
        return repo.activate_package(package_id=package_id, review_note="rollback")
