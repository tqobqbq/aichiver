from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, SiteAiPackage, SiteAiTrialRun
from webarchiver.db.session import ensure_savepoint_parent_transaction
from webarchiver.route_packages.lifecycle import PRODUCTION_PACKAGE_STATUSES


class SiteAiGovernanceConflict(RuntimeError):
    """Concurrent governance changed the state this transaction validated."""


@dataclass(frozen=True, slots=True)
class PackageGovernanceIdentity:
    package_id: int
    apex_domain_id: int
    script_id: int | None
    staging_run_id: str

    @classmethod
    def capture(cls, package: SiteAiPackage) -> "PackageGovernanceIdentity":
        return cls(
            package_id=int(package.id),
            apex_domain_id=int(package.apex_domain_id),
            script_id=int(package.script_id) if package.script_id is not None else None,
            staging_run_id=str(package.staging_run_id or ""),
        )


@dataclass(frozen=True, slots=True)
class TrialGovernanceIdentity:
    package: PackageGovernanceIdentity
    trial_id: int
    apex_domain_id: int
    script_id: int | None
    staging_run_id: str

    @classmethod
    def capture(
        cls,
        package: SiteAiPackage,
        trial: SiteAiTrialRun,
    ) -> "TrialGovernanceIdentity":
        identity = cls(
            package=PackageGovernanceIdentity.capture(package),
            trial_id=int(trial.id),
            apex_domain_id=int(trial.apex_domain_id),
            script_id=int(trial.script_id) if trial.script_id is not None else None,
            staging_run_id=str(trial.staging_run_id),
        )
        if (
            int(trial.site_package_id) != identity.package.package_id
            or identity.apex_domain_id != identity.package.apex_domain_id
            or identity.script_id != identity.package.script_id
            or identity.staging_run_id != identity.package.staging_run_id
        ):
            raise SiteAiGovernanceConflict(
                "site AI package and trial identities disagree"
            )
        return identity


def lock_package_governance(
    db: Session,
    *,
    package_id: int,
) -> tuple[ApexDomain, SiteAiPackage]:
    """Lock the apex mutex, then refresh and lock one package."""

    ensure_savepoint_parent_transaction(db)
    identity = (
        db.query(SiteAiPackage.apex_domain_id)
        .filter(SiteAiPackage.id == package_id)
        .one_or_none()
    )
    if identity is None:
        raise LookupError("site AI package not found")
    apex_id = int(identity[0])
    apex = (
        db.query(ApexDomain)
        .populate_existing()
        .filter(ApexDomain.id == apex_id)
        .with_for_update()
        .one_or_none()
    )
    if apex is None:
        raise LookupError("site AI package apex domain not found")
    package = (
        db.query(SiteAiPackage)
        .populate_existing()
        .filter(SiteAiPackage.id == package_id)
        .with_for_update()
        .one_or_none()
    )
    if (
        package is None
        or int(package.apex_domain_id) != apex_id
        or str(package.apex_hostname) != str(apex.apex_hostname)
    ):
        raise SiteAiGovernanceConflict(
            "site AI package identity changed during governance"
        )
    return apex, package


def lock_trial_governance(
    db: Session,
    *,
    package_id: int,
    trial_id: int,
) -> tuple[ApexDomain, SiteAiPackage, SiteAiTrialRun]:
    """Lock apex → package → trial in one global governance order."""

    apex, package = lock_package_governance(db, package_id=package_id)
    trial = (
        db.query(SiteAiTrialRun)
        .populate_existing()
        .filter(SiteAiTrialRun.id == trial_id)
        .with_for_update()
        .one_or_none()
    )
    if (
        trial is None
        or int(trial.site_package_id) != int(package.id)
        or int(trial.apex_domain_id) != int(apex.id)
        or str(trial.staging_run_id) != str(package.staging_run_id or "")
        or trial.script_id != package.script_id
    ):
        raise SiteAiGovernanceConflict(
            "site AI trial identity changed during governance"
        )
    return apex, package, trial


def lock_current_package_trial_governance(
    db: Session,
    *,
    package_id: int,
) -> tuple[ApexDomain, SiteAiPackage, SiteAiTrialRun]:
    """Lock apex → package → its single current trial."""

    apex, package = lock_package_governance(db, package_id=package_id)
    trials = (
        db.query(SiteAiTrialRun)
        .populate_existing()
        .filter(
            SiteAiTrialRun.site_package_id == package.id,
            SiteAiTrialRun.apex_domain_id == package.apex_domain_id,
            SiteAiTrialRun.script_id == package.script_id,
            SiteAiTrialRun.staging_run_id == package.staging_run_id,
        )
        .order_by(SiteAiTrialRun.id.asc())
        .with_for_update()
        .limit(2)
        .all()
    )
    if len(trials) != 1:
        raise SiteAiGovernanceConflict(
            f"site AI package {package.id} has {len(trials)} current trial rows; expected 1"
        )
    return apex, package, trials[0]


def lock_production_package_governance(
    db: Session,
    *,
    package_id: int,
) -> tuple[ApexDomain, SiteAiPackage]:
    apex, package = lock_package_governance(db, package_id=package_id)
    if (
        package.status not in PRODUCTION_PACKAGE_STATUSES
        or package.script_id is None
        or int(apex.route_script_id) != int(package.script_id)
    ):
        raise SiteAiGovernanceConflict(
            f"site AI package {package.id} is no longer the active production route"
        )
    return apex, package


def lock_expected_production_package_governance(
    db: Session,
    *,
    identity: PackageGovernanceIdentity,
) -> tuple[ApexDomain, SiteAiPackage]:
    try:
        apex, package = lock_production_package_governance(
            db,
            package_id=identity.package_id,
        )
    except LookupError as exc:
        raise SiteAiGovernanceConflict(
            f"site AI production package {identity.package_id} disappeared during execution"
        ) from exc
    if PackageGovernanceIdentity.capture(package) != identity:
        raise SiteAiGovernanceConflict(
            f"site AI production package {package.id} identity changed during execution"
        )
    return apex, package


def lock_expected_running_trial_governance(
    db: Session,
    *,
    identity: TrialGovernanceIdentity,
) -> tuple[ApexDomain, SiteAiPackage, SiteAiTrialRun]:
    try:
        apex, package, trial = lock_trial_governance(
            db,
            package_id=identity.package.package_id,
            trial_id=identity.trial_id,
        )
    except LookupError as exc:
        raise SiteAiGovernanceConflict(
            f"site AI trial {identity.trial_id} disappeared during execution"
        ) from exc
    if (
        TrialGovernanceIdentity.capture(package, trial) != identity
        or package.status != "staging"
        or trial.status != "running"
    ):
        raise SiteAiGovernanceConflict(
            f"site AI trial {trial.id} changed state or identity before settlement"
        )
    return apex, package, trial


__all__ = [
    "SiteAiGovernanceConflict",
    "PackageGovernanceIdentity",
    "TrialGovernanceIdentity",
    "lock_expected_production_package_governance",
    "lock_expected_running_trial_governance",
    "lock_current_package_trial_governance",
    "lock_package_governance",
    "lock_production_package_governance",
    "lock_trial_governance",
]
