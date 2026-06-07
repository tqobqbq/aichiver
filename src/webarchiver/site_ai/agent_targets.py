"""Production target validator: the program's fail-closed folder-ownership check."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage
from webarchiver.site_ai.agent_lease import FolderRequest
from webarchiver.site_ai.agent_supervisor import ResolvedTarget, TargetValidationError, TargetValidator


def build_db_target_validator(
    db: Session,
    *,
    apex_domain_id: int,
    script_root: str | Path,
    locked_folder_keys: frozenset[str] = frozenset(),
    locked_keys_provider: Callable[[], frozenset[str]] | None = None,
    quota: int | None = None,
) -> TargetValidator:
    root = Path(script_root)

    def _locked() -> frozenset[str]:
        # Read locks LIVE per validation (closes the snapshot TOCTOU on the quota +
        # cross-run lock checks); fall back to the static set when no provider is given.
        return locked_keys_provider() if locked_keys_provider is not None else locked_folder_keys

    def validate(request: FolderRequest) -> ResolvedTarget:
        locked = _locked()
        if quota is not None and len(locked) >= quota:
            raise TargetValidationError(f"site-ai draft quota exhausted ({len(locked)}/{quota} active)")
        if request.choice == "new":
            if "new" in locked:
                raise TargetValidationError("a new-folder lease is already active for this run")
            return ResolvedTarget(folder_key="new", source_dir=None)
        if request.choice == "package":
            return _package_target(
                db,
                apex_domain_id=apex_domain_id,
                package_id=int(request.package_id or 0),
                locked=locked,
            )
        if request.choice == "apex":
            return _apex_target(
                db,
                apex_domain_id=apex_domain_id,
                requested_apex_id=int(request.apex_domain_id or 0),
                script_root=root,
                locked=locked,
            )

        folder_id = request.folder_id
        folder_key = f"existing-{folder_id}"
        if folder_key in locked:
            raise TargetValidationError(f"{folder_key} is locked by another run")
        script = db.query(CrawlerScript).filter(CrawlerScript.id == folder_id).one_or_none()
        if script is None:
            raise TargetValidationError(f"folder {folder_id} has no registered script")
        if not _folder_belongs_to_apex(db, apex_domain_id=apex_domain_id, folder_id=folder_id):
            raise TargetValidationError(f"folder {folder_id} is not owned by apex {apex_domain_id}")
        source = root / str(folder_id)
        return ResolvedTarget(folder_key=folder_key, source_dir=source if source.is_dir() else None)

    return validate


def _package_target(
    db: Session,
    *,
    apex_domain_id: int,
    package_id: int,
    locked: frozenset[str],
) -> ResolvedTarget:
    folder_key = f"package-{package_id}"
    if folder_key in locked:
        raise TargetValidationError(f"{folder_key} is locked by another run")
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise TargetValidationError(f"package {package_id} does not exist")
    if int(package.apex_domain_id) != int(apex_domain_id):
        raise TargetValidationError(f"package {package_id} is not owned by apex {apex_domain_id}")
    source = Path(str(package.package_path)) if getattr(package, "package_path", None) else None
    return ResolvedTarget(folder_key=folder_key, source_dir=source if source is not None and source.is_dir() else None)


def _apex_target(
    db: Session,
    *,
    apex_domain_id: int,
    requested_apex_id: int,
    script_root: Path,
    locked: frozenset[str],
) -> ResolvedTarget:
    folder_key = f"apex-{requested_apex_id}"
    if folder_key in locked:
        raise TargetValidationError(f"{folder_key} is locked by another run")
    if int(requested_apex_id) != int(apex_domain_id):
        raise TargetValidationError(f"apex target {requested_apex_id} does not match current apex {apex_domain_id}")
    apex = db.query(ApexDomain).filter(ApexDomain.id == apex_domain_id).one_or_none()
    if apex is None:
        raise TargetValidationError(f"apex {apex_domain_id} does not exist")
    source = script_root / "site_packages" / str(apex_domain_id)
    return ResolvedTarget(folder_key=folder_key, source_dir=source if source.is_dir() else None)


def _folder_belongs_to_apex(db: Session, *, apex_domain_id: int, folder_id: int) -> bool:
    apex = db.query(ApexDomain).filter(ApexDomain.id == apex_domain_id).one_or_none()
    if apex is not None and apex.route_script_id == folder_id:
        return True
    linked = (
        db.query(SiteAiPackage)
        .filter(SiteAiPackage.apex_domain_id == apex_domain_id, SiteAiPackage.script_id == folder_id)
        .first()
    )
    return linked is not None
