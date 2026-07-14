"""Production target validator: fail-closed package ownership and script identity checks."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage
from webarchiver.paths import site_package_dir_in
from webarchiver.site_ai.agent_lease import FolderRequest
from webarchiver.site_ai.agent_supervisor import ResolvedTarget, TargetValidationError, TargetValidator
from webarchiver.site_ai.package_paths import nonnegative_script_id
from webarchiver.site_ai.routing import route_script_id_for_apex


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
        return locked_keys_provider() if locked_keys_provider is not None else locked_folder_keys

    def validate(request: FolderRequest) -> ResolvedTarget:
        locked = _locked()
        if quota is not None and len(locked) >= quota:
            raise TargetValidationError(f"site-ai draft quota exhausted ({len(locked)}/{quota} active)")
        if request.choice == "new":
            if "new" in locked:
                raise TargetValidationError("a new-package lease is already active for this run")
            return ResolvedTarget(folder_key="new", source_dir=None, target_script_id=None)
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

        script_id = nonnegative_script_id(request.script_id)
        folder_key = script_folder_key(script_id)
        if folder_key in locked:
            raise TargetValidationError(f"{folder_key} is locked by another run")
        script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
        if script is None:
            raise TargetValidationError(f"package script {script_id} has no registered script")
        if not _script_belongs_to_apex(db, apex_domain_id=apex_domain_id, script_id=script_id):
            raise TargetValidationError(f"package script {script_id} is not owned by apex {apex_domain_id}")
        source = site_package_dir_in(root, script_id)
        return ResolvedTarget(
            folder_key=folder_key,
            source_dir=source if source.is_dir() else None,
            target_script_id=script_id,
        )

    return validate


def _package_target(
    db: Session,
    *,
    apex_domain_id: int,
    package_id: int,
    locked: frozenset[str],
) -> ResolvedTarget:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise TargetValidationError(f"package {package_id} does not exist")
    if int(package.apex_domain_id) != int(apex_domain_id):
        raise TargetValidationError(f"package {package_id} is not owned by apex {apex_domain_id}")
    try:
        target_script_id = nonnegative_script_id(package.script_id)
    except (TypeError, ValueError) as exc:
        raise TargetValidationError(f"package {package_id} has no script_id") from exc
    folder_key = script_folder_key(target_script_id)
    if folder_key in locked:
        raise TargetValidationError(f"{folder_key} is locked by another run")
    source = Path(str(package.package_path)) if getattr(package, "package_path", None) else None
    return ResolvedTarget(
        folder_key=folder_key,
        source_dir=source if source is not None and source.is_dir() else None,
        target_script_id=target_script_id,
    )


def _apex_target(
    db: Session,
    *,
    apex_domain_id: int,
    requested_apex_id: int,
    script_root: Path,
    locked: frozenset[str],
) -> ResolvedTarget:
    if int(requested_apex_id) != int(apex_domain_id):
        raise TargetValidationError(f"apex target {requested_apex_id} does not match current apex {apex_domain_id}")
    apex = db.query(ApexDomain).filter(ApexDomain.id == apex_domain_id).one_or_none()
    if apex is None:
        raise TargetValidationError(f"apex {apex_domain_id} does not exist")
    target_script_id = route_script_id_for_apex(apex)
    folder_key = script_folder_key(target_script_id)
    if folder_key in locked:
        raise TargetValidationError(f"{folder_key} is locked by another run")
    source = site_package_dir_in(script_root, target_script_id)
    return ResolvedTarget(
        folder_key=folder_key,
        source_dir=source if source.is_dir() else None,
        target_script_id=target_script_id,
    )


def script_folder_key(script_id: int) -> str:
    """Canonical cross-run lock key for every alias of one stable package script."""
    return f"script-{nonnegative_script_id(script_id)}"


def _script_belongs_to_apex(db: Session, *, apex_domain_id: int, script_id: int) -> bool:
    apex = db.query(ApexDomain).filter(ApexDomain.id == apex_domain_id).one_or_none()
    if apex is not None and route_script_id_for_apex(apex) == script_id:
        return True
    linked = (
        db.query(SiteAiPackage)
        .filter(SiteAiPackage.apex_domain_id == apex_domain_id, SiteAiPackage.script_id == script_id)
        .first()
    )
    return linked is not None
