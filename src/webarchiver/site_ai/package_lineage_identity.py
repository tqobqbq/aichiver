from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage
from webarchiver.site_ai.contracts import (
    CrawlerArtifactManifest,
    SiteAiPackageManifest,
)
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_lineage import load_package_manifest
from webarchiver.site_ai.package_paths import (
    nonnegative_script_id,
    safe_apex_folder,
    site_package_dir,
)
from webarchiver.site_ai.path_safety import (
    PathSafetyError,
    assert_no_symlinks,
    resolve_under,
)


DEPLOYED_LINEAGE_STATUSES = frozenset({"approved", "finalized", "frozen"})


@dataclass(frozen=True, slots=True)
class DeployedPackageLineage:
    package: SiteAiPackage
    manifest: SiteAiPackageManifest
    active_crawlers: tuple[CrawlerArtifactManifest, ...]

    @property
    def active_script_ids(self) -> frozenset[int]:
        return frozenset(int(crawler.script_id) for crawler in self.active_crawlers)


def lock_deployed_predecessor(
    db: Session,
    *,
    apex_domain_id: int,
    apex_hostname: str,
    target_script_id: int,
    rewritten_by_package_id: int | None = None,
) -> DeployedPackageLineage | None:
    """Lock and prove the one package currently deployed at a route identity.

    During rewrite materialization the predecessor is still deployed or frozen.
    By candidate approval it has transitioned to ``refused``; that state is
    admissible only when its review note names the exact candidate successor.
    """

    target_id = nonnegative_script_id(target_script_id)
    hostname = safe_apex_folder(apex_hostname)
    apex = (
        db.query(ApexDomain)
        .filter(
            ApexDomain.id == int(apex_domain_id),
            ApexDomain.apex_hostname == hostname,
            ApexDomain.is_deleted.is_(False),
        )
        .populate_existing()
        .with_for_update()
        .one_or_none()
    )
    if apex is None:
        raise SitePackageError("site package apex identity is not current")

    expected_rewrite_note = (
        f"rewritten by site AI package {int(rewritten_by_package_id)}"
        if rewritten_by_package_id is not None
        else None
    )
    status_predicate = SiteAiPackage.status.in_(DEPLOYED_LINEAGE_STATUSES)
    if rewritten_by_package_id is not None:
        status_predicate = or_(
            status_predicate,
            and_(
                SiteAiPackage.status == "refused",
                SiteAiPackage.review_note == expected_rewrite_note,
            ),
        )
    candidates = (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == int(apex_domain_id),
            status_predicate,
        )
        .order_by(SiteAiPackage.id.desc())
        .populate_existing()
        .with_for_update()
        .all()
    )
    production_dir = site_package_dir(target_id).expanduser().resolve(strict=False)
    has_manifest = (production_dir / "manifest.json").is_file()
    if not candidates and not has_manifest:
        return None
    if int(apex.route_script_id) != target_id:
        raise SitePackageError("deployed package route identity is not current")

    proven: list[DeployedPackageLineage] = []
    for package in candidates:
        lineage = _prove_candidate(
            db,
            package=package,
            production_dir=production_dir,
            apex_domain_id=int(apex_domain_id),
            apex_hostname=hostname,
            target_script_id=target_id,
        )
        if lineage is not None:
            proven.append(lineage)
    if len(proven) != 1:
        raise SitePackageError(
            "deployed package lineage is missing, ambiguous, or inconsistent"
        )
    return proven[0]


def load_bound_package_manifest(package: SiteAiPackage) -> SiteAiPackageManifest:
    """Prove that a package row and its on-disk manifest declare one identity."""

    if not isinstance(package.manifest_json, dict):
        raise SitePackageError("site package has no valid database manifest")
    try:
        stored = SiteAiPackageManifest.model_validate(package.manifest_json)
        authored = load_package_manifest(Path(package.package_path))
        _assert_manifest_package_identity(stored, package)
        _assert_manifest_package_identity(authored, package)
        if stored != authored:
            raise SitePackageError("database and on-disk package manifests disagree")
    except SitePackageError:
        raise
    except Exception as exc:
        raise SitePackageError("site package manifest is invalid") from exc
    return authored


def _prove_candidate(
    db: Session,
    *,
    package: SiteAiPackage,
    production_dir: Path,
    apex_domain_id: int,
    apex_hostname: str,
    target_script_id: int,
) -> DeployedPackageLineage | None:
    package_path = Path(package.package_path).expanduser().resolve(strict=False)
    try:
        package_hostname = safe_apex_folder(package.apex_hostname)
    except ValueError:
        return None
    if (
        package_path != production_dir
        or package.apex_domain_id != apex_domain_id
        or package_hostname != apex_hostname
        or package.script_id != target_script_id
        or not isinstance(package.manifest_json, dict)
    ):
        return None
    try:
        assert_no_symlinks(production_dir, label="deployed site package")
        stored = SiteAiPackageManifest.model_validate(package.manifest_json)
        deployed = load_package_manifest(production_dir)
        _assert_manifest_identity(
            stored,
            apex_domain_id=apex_domain_id,
            apex_hostname=apex_hostname,
            target_script_id=target_script_id,
        )
        _assert_manifest_identity(
            deployed,
            apex_domain_id=apex_domain_id,
            apex_hostname=apex_hostname,
            target_script_id=target_script_id,
        )
    except (PathSafetyError, SitePackageError, ValueError):
        return None

    stored_active = tuple(crawler for crawler in stored.crawlers if crawler.active)
    deployed_active = tuple(crawler for crawler in deployed.crawlers if crawler.active)
    if (
        not deployed_active
        or _crawler_signatures(stored_active) != _crawler_signatures(deployed_active)
        or not _distinct_crawler_identities(deployed_active)
    ):
        return None

    script_ids = sorted(int(crawler.script_id) for crawler in deployed_active)
    rows = (
        db.query(CrawlerScript)
        .filter(CrawlerScript.id.in_(script_ids))
        .order_by(CrawlerScript.id.asc())
        .populate_existing()
        .with_for_update()
        .all()
    )
    rows_by_id = {int(row.id): row for row in rows}
    if set(rows_by_id) != set(script_ids):
        return None
    try:
        for crawler in deployed_active:
            if Path(crawler.script).is_absolute() or Path(crawler.codec).is_absolute():
                return None
            script_path = resolve_under(
                production_dir,
                crawler.script,
                label="deployed crawler",
            )
            codec_path = resolve_under(
                production_dir,
                crawler.codec,
                label="deployed codec",
            )
            row = rows_by_id[int(crawler.script_id)]
            if (
                not script_path.is_file()
                or not codec_path.is_file()
                or Path(row.script_path).expanduser().resolve(strict=False)
                != script_path
                or row.status != ScriptStatus.ACTIVE
                or row.is_active is not True
            ):
                return None
    except (OSError, PathSafetyError):
        return None
    return DeployedPackageLineage(
        package=package,
        manifest=deployed,
        active_crawlers=deployed_active,
    )


def _assert_manifest_package_identity(
    manifest: SiteAiPackageManifest,
    package: SiteAiPackage,
) -> None:
    if package.script_id is None:
        raise SitePackageError("site package has no route script identity")
    _assert_manifest_identity(
        manifest,
        apex_domain_id=int(package.apex_domain_id),
        apex_hostname=safe_apex_folder(package.apex_hostname),
        target_script_id=int(package.script_id),
    )


def _assert_manifest_identity(
    manifest: SiteAiPackageManifest,
    *,
    apex_domain_id: int,
    apex_hostname: str,
    target_script_id: int,
) -> None:
    if (
        manifest.apex_domain_id != apex_domain_id
        or safe_apex_folder(manifest.apex_hostname) != apex_hostname
        or manifest.script_id != target_script_id
    ):
        raise SitePackageError("site package manifest identity does not match its row")


def _crawler_signatures(
    crawlers: tuple[CrawlerArtifactManifest, ...] | list[CrawlerArtifactManifest],
) -> tuple[tuple[int, str, str, bool, int, bool], ...]:
    return tuple(
        sorted(
            (
                int(crawler.script_id),
                crawler.script,
                crawler.codec,
                crawler.supersedes is not None,
                int(crawler.supersedes or 0),
                bool(crawler.active),
            )
            for crawler in crawlers
        )
    )


def _distinct_crawler_identities(
    crawlers: tuple[CrawlerArtifactManifest, ...],
) -> bool:
    ids = [int(crawler.script_id) for crawler in crawlers]
    scripts = [crawler.script for crawler in crawlers]
    codecs = [crawler.codec for crawler in crawlers]
    return (
        len(ids) == len(set(ids))
        and len(scripts) == len(set(scripts))
        and len(codecs) == len(set(codecs))
    )


__all__ = [
    "DEPLOYED_LINEAGE_STATUSES",
    "DeployedPackageLineage",
    "load_bound_package_manifest",
    "lock_deployed_predecessor",
]
