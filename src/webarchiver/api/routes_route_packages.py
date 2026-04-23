"""HTTP API endpoints for domain route packages."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.db.models import DomainRoutePackage
from webarchiver.route_packages.registry import _get_registry
from webarchiver.route_packages.service import RoutePackageService

router = APIRouter(prefix="/api/route-packages", tags=["route-packages"])
_service = RoutePackageService()


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class CreatePackageRequest(BaseModel):
    apex_domain_id: int
    folder_id: int


class ReviewRequest(BaseModel):
    review_note: str | None = None


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------

def _serialize_package(pkg: DomainRoutePackage) -> dict:
    return {
        "id": pkg.id,
        "apex_domain_id": pkg.apex_domain_id,
        "folder_id": pkg.folder_id,
        "status": pkg.status,
        "version": pkg.version,
        "reviewed_at": pkg.reviewed_at.isoformat() if pkg.reviewed_at is not None else None,
        "review_note": pkg.review_note,
        "enabled_at": pkg.enabled_at.isoformat() if pkg.enabled_at is not None else None,
        "disabled_at": pkg.disabled_at.isoformat() if pkg.disabled_at is not None else None,
        "created_at": pkg.created_at.isoformat() if pkg.created_at is not None else None,
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("")
def list_packages(db: Session = Depends(db_session)) -> list[dict]:
    rows = db.query(DomainRoutePackage).order_by(DomainRoutePackage.id.asc()).all()
    return [_serialize_package(r) for r in rows]


@router.post("")
def create_package(body: CreatePackageRequest, db: Session = Depends(db_session)) -> dict:
    pkg = DomainRoutePackage(
        apex_domain_id=body.apex_domain_id,
        folder_id=body.folder_id,
    )
    db.add(pkg)
    db.commit()
    db.refresh(pkg)
    return _serialize_package(pkg)


@router.post("/{package_id}/review")
def review_package(package_id: int, body: ReviewRequest | None = None, db: Session = Depends(db_session)) -> dict:
    note = body.review_note if body else None
    pkg = _service.review_package(db, package_id, review_note=note)
    return _serialize_package(pkg)


@router.post("/{package_id}/activate")
def activate_package(package_id: int, body: ReviewRequest | None = None, db: Session = Depends(db_session)) -> dict:
    note = body.review_note if body else None
    pkg = _service.activate_package(db, package_id, review_note=note)
    _get_registry().reload(db)
    return _serialize_package(pkg)


@router.post("/{package_id}/rollback")
def rollback_package(package_id: int, db: Session = Depends(db_session)) -> dict:
    pkg = _service.rollback(db, package_id)
    _get_registry().reload(db)
    return _serialize_package(pkg)


@router.post("/reload")
def reload_registry(db: Session = Depends(db_session)) -> dict:
    _get_registry().reload(db)
    return {"status": "ok"}
