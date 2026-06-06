"""Production target validator: the program's fail-closed folder-ownership check.

The supervisor calls this before granting a draft. A folder may be granted only
when it is a *new* folder, or an *existing* folder that is genuinely owned by the
current apex (its route script, or a site-ai package linked to it) and is not
locked by another run. Anything else raises :class:`TargetValidationError`, so an
agent that hallucinates or over-reaches a folder id is refused — it never gets
write access it shouldn't have.
"""

from __future__ import annotations

from pathlib import Path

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
) -> TargetValidator:
    root = Path(script_root)

    def validate(request: FolderRequest) -> ResolvedTarget:
        if request.choice == "new":
            if "new" in locked_folder_keys:
                raise TargetValidationError("a new-folder lease is already active for this run")
            return ResolvedTarget(folder_key="new", source_dir=None)

        folder_id = request.folder_id
        folder_key = f"existing-{folder_id}"
        if folder_key in locked_folder_keys:
            raise TargetValidationError(f"{folder_key} is locked by another run")
        script = db.query(CrawlerScript).filter(CrawlerScript.id == folder_id).one_or_none()
        if script is None:
            raise TargetValidationError(f"folder {folder_id} has no registered script")
        if not _folder_belongs_to_apex(db, apex_domain_id=apex_domain_id, folder_id=folder_id):
            raise TargetValidationError(f"folder {folder_id} is not owned by apex {apex_domain_id}")
        source = root / str(folder_id)
        return ResolvedTarget(folder_key=folder_key, source_dir=source if source.is_dir() else None)

    return validate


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
