from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.enums import RoutePackageBlockedUrlStatus, RoutePackageTrialStatus
from webarchiver.db.models import DomainRoutePackage, RoutePackageBlockedUrl, RoutePackageTrialRun
from webarchiver.route_packages.repository import RoutePackageRepository
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
from webarchiver.script_loader import SCRIPT_ROOT, load_script_module


class RoutePackageServiceError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class TrialExecutionClaim:
    allowed: bool
    trial_run: RoutePackageTrialRun | None
    blocked_url: RoutePackageBlockedUrl | None = None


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

    def start_trial_run(self, db: Session, package_id: int, *, max_trial_urls: int = 10) -> RoutePackageTrialRun:
        package = db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        trial_run = self._create_trial_run_without_commit(db, package=package, max_trial_urls=max_trial_urls)
        db.commit()
        db.refresh(trial_run)
        return trial_run

    def _create_trial_run_without_commit(
        self,
        db: Session,
        *,
        package: DomainRoutePackage,
        max_trial_urls: int,
    ) -> RoutePackageTrialRun:
        if package.status not in {"draft", "reviewed", "trial"}:
            raise RoutePackageServiceError(
                f"Package {package.id} has status '{package.status}', expected one of: draft, reviewed, trial"
            )

        trial_run = RoutePackageTrialRun(
            package_id=package.id,
            status=RoutePackageTrialStatus.RUNNING,
            schema_name="pending",
            artifact_namespace="pending",
            max_trial_urls=max_trial_urls,
            executed_url_count=0,
            promotion_policy="promote_all",
        )
        db.add(trial_run)
        db.flush()

        staging = RoutePackageTrialStaging()
        trial_run.schema_name = staging.schema_name(package.id, trial_run.id)
        trial_run.artifact_namespace = staging.artifact_namespace(package.id, trial_run.id)
        staging.create_trial_schema(db, schema_name=trial_run.schema_name)
        package.status = "trial"
        return trial_run

    def get_running_trial_run(self, db: Session, package_id: int) -> RoutePackageTrialRun | None:
        return (
            db.query(RoutePackageTrialRun)
            .filter(
                RoutePackageTrialRun.package_id == package_id,
                RoutePackageTrialRun.status == RoutePackageTrialStatus.RUNNING,
            )
            .order_by(RoutePackageTrialRun.id.desc())
            .first()
        )

    def claim_trial_execution(self, db: Session, *, package_id: int, url: str) -> TrialExecutionClaim:
        package = (
            db.query(DomainRoutePackage)
            .filter(DomainRoutePackage.id == package_id)
            .with_for_update()
            .one()
        )
        if package.status not in {"draft", "reviewed", "trial"}:
            raise RoutePackageServiceError(
                f"Package {package_id} has status '{package.status}', expected one of: draft, reviewed, trial"
            )

        trial_run = (
            db.query(RoutePackageTrialRun)
            .filter(
                RoutePackageTrialRun.package_id == package_id,
                RoutePackageTrialRun.status == RoutePackageTrialStatus.RUNNING,
            )
            .order_by(RoutePackageTrialRun.id.desc())
            .with_for_update()
            .first()
        )
        if trial_run is None:
            trial_run = self._create_trial_run_without_commit(db, package=package, max_trial_urls=10)

        if trial_run.executed_url_count >= trial_run.max_trial_urls:
            blocked_url = RoutePackageBlockedUrl(
                package_id=package_id,
                trial_run_id=trial_run.id,
                url=url,
                status=RoutePackageBlockedUrlStatus.BLOCKED_TRIAL_QUOTA,
                blocked_reason="trial_quota_exhausted",
            )
            db.add(blocked_url)
            db.commit()
            return TrialExecutionClaim(allowed=False, trial_run=trial_run, blocked_url=blocked_url)

        trial_run.executed_url_count += 1
        db.commit()
        db.refresh(trial_run)
        return TrialExecutionClaim(allowed=True, trial_run=trial_run)
