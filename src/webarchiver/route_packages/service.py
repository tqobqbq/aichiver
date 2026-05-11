from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from webarchiver.db.enums import RoutePackageBlockedUrlStatus, RoutePackageTrialStatus
from webarchiver.db.models import DomainRoutePackage, RoutePackageBlockedUrl, RoutePackageTrialRun, Url
from webarchiver.route_packages.manifest import RoutePackageManifestError, ensure_default_manifest, load_manifest
from webarchiver.route_packages.repository import RoutePackageRepository
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
from webarchiver.scheduler.path_heuristics import trial_quota_blocked_error_kind
from webarchiver.script_loader import get_script_root, load_script_module
from webarchiver.settings import get_settings


class RoutePackageServiceError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class TrialExecutionClaim:
    allowed: bool
    trial_run: RoutePackageTrialRun | None
    blocked_url: RoutePackageBlockedUrl | None = None


class RoutePackageService:
    def create_package(self, db: Session, *, apex_domain_id: int, folder_id: int) -> DomainRoutePackage:
        folder_path = get_script_root() / str(folder_id)
        ensure_default_manifest(folder_path, apex_domain_id=apex_domain_id, folder_id=folder_id)
        package = DomainRoutePackage(apex_domain_id=apex_domain_id, folder_id=folder_id)
        db.add(package)
        db.commit()
        db.refresh(package)
        return package

    def review_package(self, db: Session, package_id: int, *, review_note: str | None) -> DomainRoutePackage:
        package = db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        if package.status != "draft":
            raise RoutePackageServiceError(f"Package {package_id} has status '{package.status}', expected 'draft'")

        folder_path = get_script_root() / str(package.folder_id)
        if not folder_path.exists():
            raise RoutePackageServiceError(f"route package folder does not exist: scripts/{package.folder_id}")

        try:
            load_manifest(folder_path, expected_folder_id=package.folder_id)
        except RoutePackageManifestError as exc:
            raise RoutePackageServiceError(str(exc)) from exc

        router_path = folder_path / "router.py"
        if not router_path.exists():
            raise RoutePackageServiceError(f"route package router does not exist: scripts/{package.folder_id}/router.py")

        try:
            router_module = load_script_module(str(router_path))
        except Exception as exc:
            raise RoutePackageServiceError(f"route package router failed to load: {exc}") from exc

        if not callable(getattr(router_module, "route_url", None)):
            raise RoutePackageServiceError("route package router is missing callable route_url")

        package.status = "validated"
        package.reviewed_at = datetime.now(UTC)
        package.review_note = review_note
        db.commit()
        db.refresh(package)
        return package

    def activate_package(self, db: Session, package_id: int, *, review_note: str | None) -> DomainRoutePackage:
        package = db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        if package.status != "validated":
            raise RoutePackageServiceError(f"Package {package_id} has status '{package.status}', expected 'validated'")
        repo = RoutePackageRepository(db)
        return repo.activate_package(package_id=package_id, review_note=review_note)

    def rollback(self, db: Session, package_id: int) -> DomainRoutePackage:
        db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        repo = RoutePackageRepository(db)
        return repo.rollback_to_package(package_id=package_id)

    def start_trial_run(self, db: Session, package_id: int, *, max_trial_urls: int = 10) -> RoutePackageTrialRun:
        self._validate_max_trial_urls(max_trial_urls)
        package = (
            db.query(DomainRoutePackage)
            .filter(DomainRoutePackage.id == package_id)
            .with_for_update()
            .one()
        )
        existing_trial = self._get_current_running_trial_run(db, package_id=package_id)
        if existing_trial is not None:
            raise RoutePackageServiceError(f"Package {package_id} already has running trial run {existing_trial.id}")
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
        self._validate_max_trial_urls(max_trial_urls)
        if package.status not in {"draft", "validated", "trial"}:
            raise RoutePackageServiceError(
                f"Package {package.id} has status '{package.status}', expected one of: draft, validated, trial"
            )

        trial_run = RoutePackageTrialRun(
            package_id=package.id,
            status=RoutePackageTrialStatus.RUNNING,
            schema_name="pending",
            artifact_namespace="pending",
            max_trial_urls=max_trial_urls,
            executed_url_count=0,
            successful_url_count=0,
            failed_url_count=0,
            acceptance_status="not_evaluated",
            acceptance_reason="no_trial_urls_executed",
            promotion_policy="promote_all",
        )
        db.add(trial_run)
        db.flush()

        staging = RoutePackageTrialStaging()
        trial_run.schema_name = staging.schema_name(package.id, trial_run.id)
        trial_run.artifact_namespace = staging.artifact_namespace(package.id, trial_run.id)
        staging.create_trial_schema(db, schema_name=trial_run.schema_name)
        trial_role = get_settings().trial_db_role_name
        if trial_role:
            staging.grant_trial_schema_access(
                db,
                schema_name=trial_run.schema_name,
                role_name=trial_role,
            )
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

    def claim_trial_execution(
        self,
        db: Session,
        *,
        package_id: int,
        url: str,
        url_id: int | None = None,
    ) -> TrialExecutionClaim:
        package = (
            db.query(DomainRoutePackage)
            .filter(DomainRoutePackage.id == package_id)
            .with_for_update()
            .one()
        )
        if package.status not in {"draft", "validated", "trial"}:
            raise RoutePackageServiceError(
                f"Package {package_id} has status '{package.status}', expected one of: draft, validated, trial"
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
            db.flush()
            if url_id is not None:
                url_row = db.get(Url, url_id)
                if url_row is not None:
                    url_row.last_error_kind = trial_quota_blocked_error_kind(blocked_url.id)
            db.commit()
            return TrialExecutionClaim(allowed=False, trial_run=trial_run, blocked_url=blocked_url)

        trial_run.executed_url_count += 1
        db.commit()
        db.refresh(trial_run)
        return TrialExecutionClaim(allowed=True, trial_run=trial_run)

    def record_trial_execution_result(
        self,
        db: Session,
        *,
        package_id: int,
        trial_run_id: int,
        success: bool,
        error_kind: str | None = None,
    ) -> RoutePackageTrialRun:
        trial_run = (
            db.query(RoutePackageTrialRun)
            .filter(
                RoutePackageTrialRun.id == trial_run_id,
                RoutePackageTrialRun.package_id == package_id,
            )
            .with_for_update()
            .one()
        )
        if success:
            trial_run.successful_url_count += 1
        else:
            trial_run.failed_url_count += 1
        self._update_trial_acceptance(trial_run, error_kind=error_kind)
        db.commit()
        db.refresh(trial_run)
        return trial_run

    def promote_trial_run(
        self,
        db: Session,
        *,
        package_id: int,
        trial_run_id: int,
        review_note: str | None,
    ) -> RoutePackageTrialRun:
        package, trial_run = self._get_locked_current_trial_run(db, package_id=package_id, trial_run_id=trial_run_id)
        self._ensure_trial_package(package, package_id=package_id)
        self._ensure_running_trial_run(trial_run, trial_run_id=trial_run_id)
        self._ensure_accepted_trial_run(trial_run, trial_run_id=trial_run_id)

        staging = RoutePackageTrialStaging()
        target_schema = staging.promoted_schema_name(package_id=package.id, version=package.version)
        staging.promote_schema(db, source_schema=trial_run.schema_name, target_schema=target_schema)

        now = datetime.now(UTC)
        (
            db.query(DomainRoutePackage)
            .filter(
                DomainRoutePackage.apex_domain_id == package.apex_domain_id,
                DomainRoutePackage.status == "active",
                DomainRoutePackage.id != package.id,
            )
            .update({"status": "disabled", "disabled_at": now}, synchronize_session=False)
        )
        self._release_blocked_urls_for_trial_run(
            db,
            package_id=package_id,
            trial_run_id=trial_run_id,
            status=RoutePackageBlockedUrlStatus.RELEASED,
            released_at=now,
        )

        package.status = "active"
        package.reviewed_at = now
        package.review_note = review_note
        package.enabled_at = now
        package.disabled_at = None
        trial_run.status = RoutePackageTrialStatus.PROMOTED
        trial_run.promoted_schema_name = target_schema
        trial_run.review_note = review_note
        trial_run.promoted_at = now
        db.commit()
        db.refresh(trial_run)
        return trial_run

    def reject_trial_run(
        self,
        db: Session,
        *,
        package_id: int,
        trial_run_id: int,
        review_note: str | None,
    ) -> RoutePackageTrialRun:
        package, trial_run = self._get_locked_current_trial_run(db, package_id=package_id, trial_run_id=trial_run_id)
        self._ensure_trial_package(package, package_id=package_id)
        self._ensure_running_trial_run(trial_run, trial_run_id=trial_run_id)

        RoutePackageTrialStaging().drop_schema(db, schema_name=trial_run.schema_name)
        now = datetime.now(UTC)
        self._release_blocked_urls_for_trial_run(
            db,
            package_id=package_id,
            trial_run_id=trial_run_id,
            status=RoutePackageBlockedUrlStatus.FALLBACK,
            released_at=now,
        )
        package.status = "rejected"
        trial_run.status = RoutePackageTrialStatus.REJECTED
        trial_run.review_note = review_note
        trial_run.rejected_at = now
        db.commit()
        db.refresh(trial_run)
        return trial_run

    def _get_locked_current_trial_run(
        self,
        db: Session,
        *,
        package_id: int,
        trial_run_id: int,
    ) -> tuple[DomainRoutePackage, RoutePackageTrialRun]:
        package = (
            db.query(DomainRoutePackage)
            .filter(DomainRoutePackage.id == package_id)
            .with_for_update()
            .one()
        )
        trial_run = (
            db.query(RoutePackageTrialRun)
            .filter(
                RoutePackageTrialRun.id == trial_run_id,
                RoutePackageTrialRun.package_id == package_id,
            )
            .with_for_update()
            .one()
        )
        current_trial_run = (
            self._get_current_running_trial_run(db, package_id=package_id)
        )
        if current_trial_run is None or current_trial_run.id != trial_run_id:
            current_id = getattr(current_trial_run, "id", None)
            raise RoutePackageServiceError(
                f"Trial run {trial_run_id} is not the current running trial run for package {package_id}; current is {current_id}"
            )
        return package, trial_run

    def _release_blocked_urls_for_trial_run(
        self,
        db: Session,
        *,
        package_id: int,
        trial_run_id: int,
        status: RoutePackageBlockedUrlStatus,
        released_at: datetime,
    ) -> None:
        blocked_urls = (
            db.query(RoutePackageBlockedUrl)
            .filter(
                RoutePackageBlockedUrl.package_id == package_id,
                RoutePackageBlockedUrl.trial_run_id == trial_run_id,
                RoutePackageBlockedUrl.status == RoutePackageBlockedUrlStatus.BLOCKED_TRIAL_QUOTA,
            )
            .all()
        )
        blocked_markers = [trial_quota_blocked_error_kind(row.id) for row in blocked_urls if row.id is not None]
        legacy_blocked_urls = [row.url for row in blocked_urls]
        if blocked_markers or legacy_blocked_urls:
            (
                db.query(Url)
                .filter(
                    or_(
                        Url.last_error_kind.in_(blocked_markers),
                        and_(
                            Url.original_url.in_(legacy_blocked_urls),
                            Url.last_error_kind == "blocked_trial_quota",
                        ),
                    ),
                )
                .update({"last_error_kind": None}, synchronize_session=False)
            )
        (
            db.query(RoutePackageBlockedUrl)
            .filter(
                RoutePackageBlockedUrl.package_id == package_id,
                RoutePackageBlockedUrl.trial_run_id == trial_run_id,
                RoutePackageBlockedUrl.status == RoutePackageBlockedUrlStatus.BLOCKED_TRIAL_QUOTA,
            )
            .update(
                {
                    "status": status,
                    "released_at": released_at,
                },
                synchronize_session=False,
            )
        )

    def _get_current_running_trial_run(self, db: Session, *, package_id: int) -> RoutePackageTrialRun | None:
        return (
            db.query(RoutePackageTrialRun)
            .filter(
                RoutePackageTrialRun.package_id == package_id,
                RoutePackageTrialRun.status == RoutePackageTrialStatus.RUNNING,
            )
            .order_by(RoutePackageTrialRun.id.desc())
            .with_for_update()
            .first()
        )

    def _ensure_trial_package(self, package: DomainRoutePackage, *, package_id: int) -> None:
        if package.status != "trial":
            raise RoutePackageServiceError(f"Package {package_id} has status '{package.status}', expected 'trial'")

    def _ensure_running_trial_run(self, trial_run: RoutePackageTrialRun, *, trial_run_id: int) -> None:
        status = getattr(trial_run.status, "value", trial_run.status)
        if status != RoutePackageTrialStatus.RUNNING.value:
            raise RoutePackageServiceError(f"Trial run {trial_run_id} has status '{status}', expected running")

    def _ensure_accepted_trial_run(self, trial_run: RoutePackageTrialRun, *, trial_run_id: int) -> None:
        if trial_run.acceptance_status != "accepted":
            raise RoutePackageServiceError(
                f"Trial run {trial_run_id} has acceptance_status '{trial_run.acceptance_status}', expected 'accepted'"
            )

    def _update_trial_acceptance(self, trial_run: RoutePackageTrialRun, *, error_kind: str | None = None) -> None:
        if trial_run.failed_url_count > 0:
            trial_run.acceptance_status = "needs_review"
            trial_run.acceptance_reason = "trial_execution_failures"
        elif trial_run.successful_url_count > 0:
            trial_run.acceptance_status = "accepted"
            trial_run.acceptance_reason = "all_trial_urls_succeeded"
        else:
            trial_run.acceptance_status = "not_evaluated"
            trial_run.acceptance_reason = "no_trial_urls_executed"

    def _validate_max_trial_urls(self, max_trial_urls: int) -> None:
        if max_trial_urls < 1:
            raise RoutePackageServiceError("max_trial_urls must be at least 1")
