from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.models import DomainRoutePackage
from webarchiver.route_packages.repository import RoutePackageRepository
from webarchiver.script_loader import SCRIPT_ROOT, load_script_module


class RoutePackageServiceError(RuntimeError):
    pass


class RoutePackageService:
    def review_package(self, db: Session, package_id: int, *, review_note: str | None) -> DomainRoutePackage:
        package = db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        if package.status != "draft":
            raise RoutePackageServiceError(f"Package {package_id} has status '{package.status}', expected 'draft'")

        folder_path = SCRIPT_ROOT / str(package.folder_id)
        if not folder_path.exists():
            raise RoutePackageServiceError(f"route package folder does not exist: scripts/{package.folder_id}")

        router_path = folder_path / "router.py"
        if not router_path.exists():
            raise RoutePackageServiceError(f"route package router does not exist: scripts/{package.folder_id}/router.py")

        try:
            router_module = load_script_module(str(router_path))
        except Exception as exc:
            raise RoutePackageServiceError(f"route package router failed to load: {exc}") from exc

        if not callable(getattr(router_module, "route_url", None)):
            raise RoutePackageServiceError("route package router is missing callable route_url")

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
