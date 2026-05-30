from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.enums import RoutePackageTrialStatus
from webarchiver.db.models import DomainRoutePackage, RoutePackageTrialRun
from webarchiver.route_packages.manifest import RoutePackageManifestError, ensure_default_manifest, load_manifest
from webarchiver.route_packages.repository import RoutePackageRepository
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
from webarchiver.script_runtime.loader import get_script_root, load_script_module
from webarchiver.settings import get_settings


class RoutePackageServiceError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class TrialExecutionClaim:
    allowed: bool
    trial_run: RoutePackageTrialRun | None
    blocked_url: str | None = None


class RoutePackageService:
    def __init__(self, *, runtime_trial_url_limit: int = 10) -> None:
        self.runtime_trial_url_limit = self._runtime_trial_url_limit(runtime_trial_url_limit)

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

    def start_trial_run(self, db: Session, package_id: int) -> RoutePackageTrialRun:
        package = (
            db.query(DomainRoutePackage)
            .filter(DomainRoutePackage.id == package_id)
            .with_for_update()
            .one()
        )
        existing_trial = self._get_current_running_trial_run(db, package_id=package_id)
        if existing_trial is not None:
            raise RoutePackageServiceError(f"Package {package_id} already has running trial run {existing_trial.id}")
        trial_run = self._create_trial_run_without_commit(db, package=package)
        db.commit()
        db.refresh(trial_run)
        return trial_run

    def _create_trial_run_without_commit(
        self,
        db: Session,
        *,
        package: DomainRoutePackage,
    ) -> RoutePackageTrialRun:
        if package.status not in {"draft", "validated", "trial"}:
            raise RoutePackageServiceError(
                f"Package {package.id} has status '{package.status}', expected one of: draft, validated, trial"
            )

        trial_run = RoutePackageTrialRun(
            package_id=package.id,
            status=RoutePackageTrialStatus.RUNNING,
            executed_url_count=0,
            successful_url_count=0,
            failed_url_count=0,
            acceptance_status="not_evaluated",
            acceptance_reason="no_trial_urls_executed",
        )
        db.add(trial_run)
        db.flush()

        staging = RoutePackageTrialStaging()
        trial_schema_name = self.trial_schema_name(trial_run)
        staging.create_trial_schema(db, schema_name=trial_schema_name)
        trial_role = get_settings().trial_db_role_name
        if trial_role:
            staging.grant_trial_schema_access(
                db,
                schema_name=trial_schema_name,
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
            trial_run = self._create_trial_run_without_commit(db, package=package)

        if trial_run.executed_url_count >= self.runtime_trial_url_limit:
            db.commit()
            return TrialExecutionClaim(allowed=False, trial_run=trial_run, blocked_url=url)

        trial_run.executed_url_count += 1
        db.commit()
        db.refresh(trial_run)
        return TrialExecutionClaim(allowed=True, trial_run=trial_run)

    def trial_schema_name(self, trial_run: RoutePackageTrialRun) -> str:
        return RoutePackageTrialStaging().schema_name(trial_run.package_id, trial_run.id)

    def trial_artifact_namespace(self, trial_run: RoutePackageTrialRun) -> str:
        return RoutePackageTrialStaging().artifact_namespace(trial_run.package_id, trial_run.id)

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
        staging.promote_schema(db, source_schema=self.trial_schema_name(trial_run), target_schema=target_schema)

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
        package.status = "active"
        package.reviewed_at = now
        package.review_note = review_note
        package.enabled_at = now
        package.disabled_at = None
        trial_run.status = RoutePackageTrialStatus.PROMOTED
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

        RoutePackageTrialStaging().drop_schema(db, schema_name=self.trial_schema_name(trial_run))
        now = datetime.now(UTC)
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

    def _runtime_trial_url_limit(self, value: int) -> int:
        if isinstance(value, bool) or value < 1:
            raise RoutePackageServiceError("runtime_trial_url_limit must be at least 1")
        return int(value)
