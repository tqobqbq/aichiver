"""HTTP API endpoints for domain route packages."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import route_package_service
from webarchiver.db.enums import RoutePackageBlockedUrlStatus
from webarchiver.db.models import DomainRoutePackage, RoutePackageBlockedUrl, RoutePackageTrialRun
from webarchiver.route_packages.registry import _get_registry
from webarchiver.route_packages.service import RoutePackageServiceError

router = APIRouter(prefix="/api/route-packages", tags=["route-packages"])
service = route_package_service


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class CreatePackageRequest(BaseModel):
    apex_domain_id: int
    folder_id: int


class ReviewRequest(BaseModel):
    review_note: str | None = None


class TrialRunRequest(BaseModel):
    max_trial_urls: int = Field(default=10, ge=1)


class TrialReviewRequest(BaseModel):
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


def _serialize_trial_run(run: RoutePackageTrialRun) -> dict:
    status = getattr(run.status, "value", run.status)
    return {
        "id": run.id,
        "package_id": run.package_id,
        "status": status,
        "schema_name": run.schema_name,
        "artifact_namespace": run.artifact_namespace,
        "max_trial_urls": run.max_trial_urls,
        "executed_url_count": run.executed_url_count,
        "successful_url_count": run.successful_url_count,
        "failed_url_count": run.failed_url_count,
        "acceptance_status": run.acceptance_status,
        "acceptance_reason": run.acceptance_reason,
        "promotion_policy": run.promotion_policy,
        "promoted_schema_name": run.promoted_schema_name,
        "review_note": run.review_note,
        "promoted_at": run.promoted_at.isoformat() if run.promoted_at is not None else None,
        "rejected_at": run.rejected_at.isoformat() if run.rejected_at is not None else None,
        "created_at": run.created_at.isoformat() if run.created_at is not None else None,
        "updated_at": run.updated_at.isoformat() if run.updated_at is not None else None,
    }


def _route_package_service_error(exc: RoutePackageServiceError) -> HTTPException:
    return HTTPException(
        status_code=400,
        detail={
            "error": "route_package_service_error",
            "message": str(exc),
        },
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("")
def list_packages(db: Session = Depends(db_session)) -> list[dict]:
    rows = db.query(DomainRoutePackage).order_by(DomainRoutePackage.id.asc()).all()
    return [_serialize_package(r) for r in rows]


@router.post("")
def create_package(body: CreatePackageRequest, db: Session = Depends(db_session)) -> dict:
    try:
        pkg = service.create_package(db, apex_domain_id=body.apex_domain_id, folder_id=body.folder_id)
    except RoutePackageServiceError as exc:
        raise _route_package_service_error(exc) from exc
    return _serialize_package(pkg)


@router.post("/{package_id}/review")
def review_package(package_id: int, body: ReviewRequest | None = None, db: Session = Depends(db_session)) -> dict:
    note = body.review_note if body else None
    try:
        pkg = service.review_package(db, package_id, review_note=note)
    except RoutePackageServiceError as exc:
        raise _route_package_service_error(exc) from exc
    return _serialize_package(pkg)


@router.post("/{package_id}/activate")
def activate_package(package_id: int, body: ReviewRequest | None = None, db: Session = Depends(db_session)) -> dict:
    note = body.review_note if body else None
    try:
        pkg = service.activate_package(db, package_id, review_note=note)
    except RoutePackageServiceError as exc:
        raise _route_package_service_error(exc) from exc
    _get_registry().reload(db)
    return _serialize_package(pkg)


@router.post("/{package_id}/rollback")
def rollback_package(package_id: int, db: Session = Depends(db_session)) -> dict:
    try:
        pkg = service.rollback(db, package_id)
    except RoutePackageServiceError as exc:
        raise _route_package_service_error(exc) from exc
    _get_registry().reload(db)
    return _serialize_package(pkg)


@router.post("/{package_id}/trial-runs")
def start_trial_run(package_id: int, body: TrialRunRequest | None = None, db: Session = Depends(db_session)) -> dict:
    max_trial_urls = body.max_trial_urls if body else 10
    try:
        run = service.start_trial_run(db, package_id, max_trial_urls=max_trial_urls)
    except RoutePackageServiceError as exc:
        raise _route_package_service_error(exc) from exc
    _get_registry().reload(db)
    return _serialize_trial_run(run)


@router.get("/{package_id}/trial-runs")
def list_trial_runs(
    package_id: int,
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(db_session),
) -> dict[str, list[dict]]:
    rows = (
        db.query(RoutePackageTrialRun)
        .filter(RoutePackageTrialRun.package_id == package_id)
        .order_by(RoutePackageTrialRun.id.desc())
        .limit(limit)
        .all()
    )
    return {"items": [_serialize_trial_run(row) for row in rows]}


@router.post("/{package_id}/trial-runs/{trial_run_id}/promote")
def promote_trial_run(
    package_id: int,
    trial_run_id: int,
    body: TrialReviewRequest | None = None,
    db: Session = Depends(db_session),
) -> dict:
    note = body.review_note if body else None
    try:
        run = service.promote_trial_run(db, package_id=package_id, trial_run_id=trial_run_id, review_note=note)
    except RoutePackageServiceError as exc:
        raise _route_package_service_error(exc) from exc
    _get_registry().reload(db)
    return _serialize_trial_run(run)


@router.post("/{package_id}/trial-runs/{trial_run_id}/reject")
def reject_trial_run(
    package_id: int,
    trial_run_id: int,
    body: TrialReviewRequest | None = None,
    db: Session = Depends(db_session),
) -> dict:
    note = body.review_note if body else None
    try:
        run = service.reject_trial_run(db, package_id=package_id, trial_run_id=trial_run_id, review_note=note)
    except RoutePackageServiceError as exc:
        raise _route_package_service_error(exc) from exc
    _get_registry().reload(db)
    return _serialize_trial_run(run)


@router.get("/{package_id}/blocked-urls")
def list_blocked_urls(package_id: int, db: Session = Depends(db_session)) -> dict:
    rows = (
        db.query(RoutePackageBlockedUrl)
        .filter(
            RoutePackageBlockedUrl.package_id == package_id,
            RoutePackageBlockedUrl.status == RoutePackageBlockedUrlStatus.BLOCKED_TRIAL_QUOTA,
        )
        .order_by(RoutePackageBlockedUrl.id.asc())
        .all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "package_id": row.package_id,
                "trial_run_id": row.trial_run_id,
                "url": row.url,
                "status": getattr(row.status, "value", row.status),
                "blocked_reason": row.blocked_reason,
                "created_at": row.created_at.isoformat() if row.created_at is not None else None,
            }
            for row in rows
        ]
    }


@router.post("/reload")
def reload_registry(db: Session = Depends(db_session)) -> dict:
    _get_registry().reload(db)
    return {"status": "ok"}
