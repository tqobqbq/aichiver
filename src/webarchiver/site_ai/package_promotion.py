from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.site_ai.contracts import CrawlerArtifactManifest, SiteAiPackageManifest
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_io import (
    ensure_global_assets,
    path_is_under,
    read_json,
    remove_retired_shared_artifacts,
)
from webarchiver.site_ai.package_lineage import validate_package_manifest_identity
from webarchiver.site_ai.package_paths import site_package_dir, site_packages_root
from webarchiver.site_ai.path_safety import PathSafetyError, assert_no_symlinks, resolve_under


def promote_site_package_files(db: Session, *, package: Any) -> Path:
    """Promote one package atomically for callers with no later approval work."""
    with atomic_site_package_promotion(db, package=package) as target_dir:
        return target_dir


@contextmanager
def atomic_site_package_promotion(db: Session, *, package: Any) -> Iterator[Path]:
    """Keep a byte-for-byte rollback point until the surrounding approval succeeds."""
    source_dir = Path(package.package_path).expanduser().resolve(strict=False)
    if package.script_id is None:
        raise SitePackageError("site package has no target script_id")
    if package.apex_domain_id is None:
        raise SitePackageError("site package has no apex_domain_id")
    target_script_id = int(package.script_id)
    target_dir = site_package_dir(target_script_id).resolve(strict=False)
    if not source_dir.is_dir():
        raise SitePackageError(f"site package source does not exist: {source_dir}")
    try:
        assert_no_symlinks(source_dir, label="site package")
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    source_manifest = validate_package_manifest_identity(
        source_dir,
        expected_script_id=target_script_id,
        expected_apex_domain_id=int(package.apex_domain_id),
        target_dir=target_dir,
    )
    rollback = _PromotionRollback.capture(
        db,
        package=package,
        source_dir=source_dir,
        target_dir=target_dir,
    )
    publication_token: str | None = None
    finalization_deferred = False
    try:
        from webarchiver.application.plan_process import (
            begin_package_publication,
            register_package_publication_owner,
        )

        publication_token = begin_package_publication(target_dir, target_script_id)
        register_package_publication_owner(db, target_script_id, publication_token)
        if source_dir != target_dir:
            _apply_promotion(
                db,
                package=package,
                source_dir=source_dir,
                target_dir=target_dir,
                source_manifest=source_manifest,
            )
        yield target_dir
        _finalize_promotion_after_root_transaction(
            db,
            rollback=rollback,
            target_dir=target_dir,
            target_script_id=target_script_id,
            publication_token=publication_token,
        )
        finalization_deferred = True
    except BaseException:
        rollback.restore()
        if publication_token is not None:
            from webarchiver.application.plan_process import (
                clear_package_publication_owner,
                finish_package_publication,
            )

            finish_package_publication(target_dir, target_script_id, publication_token)
            clear_package_publication_owner(db, target_script_id, publication_token)
        rollback.cleanup()
        raise
    finally:
        # On success the backup and gate live through the root transaction.
        # The registered finalizer owns both; on failure the except block did.
        if not finalization_deferred and publication_token is None:
            rollback.cleanup()


def _finalize_promotion_after_root_transaction(
    db: object,
    *,
    rollback: "_PromotionRollback",
    target_dir: Path,
    target_script_id: int,
    publication_token: str,
) -> None:
    """Retain rollback bytes and the plan gate through the root DB outcome."""

    from webarchiver.application.plan_process import (
        clear_package_publication_owner,
        finish_package_publication,
    )

    if not isinstance(db, Session) or not db.in_transaction():
        rollback.cleanup()
        finish_package_publication(target_dir, target_script_id, publication_token)
        clear_package_publication_owner(db, target_script_id, publication_token)
        return

    outcome: str | None = None
    finalized = False

    def after_commit(session) -> None:
        nonlocal outcome
        if not session.in_nested_transaction():
            outcome = "committed"

    def after_rollback(session) -> None:
        nonlocal outcome
        if not session.in_nested_transaction():
            outcome = "rolled_back"

    def after_transaction_end(_session, transaction) -> None:
        nonlocal finalized
        if finalized or getattr(transaction, "parent", None) is not None:
            return
        finalized = True
        try:
            # A missing commit signal (session close, failed commit, unusual
            # driver path) is fail-safe rollback, never implicit publication.
            if outcome != "committed":
                rollback.restore()
        finally:
            rollback.cleanup()
            finish_package_publication(target_dir, target_script_id, publication_token)
            clear_package_publication_owner(db, target_script_id, publication_token)

    event.listen(db, "after_commit", after_commit)
    event.listen(db, "after_rollback", after_rollback)
    event.listen(db, "after_transaction_end", after_transaction_end)


def _apply_promotion(
    db: Session,
    *,
    package: Any,
    source_dir: Path,
    target_dir: Path,
    source_manifest: SiteAiPackageManifest,
) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    merged_manifest = _merged_manifest(source_manifest, target_dir)
    for src in sorted(p for p in source_dir.rglob("*") if p.is_file()):
        _promote_file(src, source_dir=source_dir, target_dir=target_dir, merged_manifest=merged_manifest)
    remove_retired_shared_artifacts(target_dir)
    _rewrite_script_paths_under(db, source_dir=source_dir, target_dir=target_dir)
    package.package_path = str(target_dir)
    ensure_global_assets(site_packages_root())


class _PromotionRollback:
    def __init__(
        self,
        *,
        package: Any,
        target_dir: Path,
        target_existed: bool,
        backup_root: Path,
        script_paths: list[tuple[Any, str]],
    ) -> None:
        self.package = package
        self.target_dir = target_dir
        self.target_existed = target_existed
        self.backup_root = backup_root
        self.script_paths = script_paths
        self.original_package_path = str(package.package_path)

    @classmethod
    def capture(
        cls,
        db: Session,
        *,
        package: Any,
        source_dir: Path,
        target_dir: Path,
    ) -> "_PromotionRollback":
        backup_root = Path(tempfile.mkdtemp(prefix="webarchiver-site-package-promotion-"))
        target_existed = target_dir.exists()
        try:
            if target_existed:
                if not target_dir.is_dir():
                    raise SitePackageError(f"site package target is not a directory: {target_dir}")
                shutil.copytree(target_dir, backup_root / "package", symlinks=True)
            source_prefix = str(source_dir).rstrip("/") + "/"
            rows = list(
                db.query(CrawlerScript)
                .filter(CrawlerScript.script_path.startswith(source_prefix))
                .all()
            )
            script_paths = [(row, str(row.script_path)) for row in rows]
            return cls(
                package=package,
                target_dir=target_dir,
                target_existed=target_existed,
                backup_root=backup_root,
                script_paths=script_paths,
            )
        except BaseException:
            shutil.rmtree(backup_root, ignore_errors=True)
            raise

    def restore(self) -> None:
        if self.target_dir.exists():
            if self.target_dir.is_dir() and not self.target_dir.is_symlink():
                shutil.rmtree(self.target_dir)
            else:
                self.target_dir.unlink()
        if self.target_existed:
            shutil.copytree(self.backup_root / "package", self.target_dir, symlinks=True)
        self.package.package_path = self.original_package_path
        for row, script_path in self.script_paths:
            row.script_path = script_path

    def cleanup(self) -> None:
        shutil.rmtree(self.backup_root, ignore_errors=True)


def discard_review_package_files(*, package: Any) -> bool:
    path = Path(package.package_path).expanduser().resolve(strict=False)
    production_root = site_packages_root().resolve(strict=False)
    if not path.exists() or path_is_under(path, production_root):
        return False
    shutil.rmtree(path)
    return True


def _promote_file(
    src: Path,
    *,
    source_dir: Path,
    target_dir: Path,
    merged_manifest: SiteAiPackageManifest | None,
) -> None:
    relative = src.relative_to(source_dir)
    try:
        dest = resolve_under(target_dir, str(relative), label="promoted package file")
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = src.read_bytes()
    if _is_numbered_crawler_artifact(relative) and dest.exists():
        if dest.read_bytes() != payload:
            raise SitePackageError(f"refusing to overwrite immutable crawler artifact: {relative}")
        return
    if relative == Path("manifest.json") and merged_manifest is not None:
        payload = json.dumps(
            merged_manifest.model_dump(mode="json", exclude_none=True),
            indent=2,
            sort_keys=True,
        ).encode("utf-8") + b"\n"
    fd, temporary = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.replace(temporary, dest)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _is_numbered_crawler_artifact(relative: Path) -> bool:
    name = relative.name
    if relative.suffix == ".py" and relative.stem.isdigit():
        return True
    if name.endswith(".codec.html") and name[:-len(".codec.html")].isdigit():
        return True
    return False


def _merged_manifest(source: SiteAiPackageManifest, target_dir: Path) -> SiteAiPackageManifest:
    target_path = target_dir / "manifest.json"
    if not target_path.is_file():
        return source
    target = SiteAiPackageManifest.model_validate(read_json(target_path))
    rows: dict[int, CrawlerArtifactManifest] = {}
    for row in target.crawlers:
        rows[row.script_id] = row.model_copy(update={"active": False})
    for row in source.crawlers:
        rows[row.script_id] = row.model_copy(update={"active": True})
    source.crawlers = sorted(rows.values(), key=lambda item: item.script_id)
    return source


def _rewrite_script_paths_under(db: Session, *, source_dir: Path, target_dir: Path) -> None:
    source_prefix = str(source_dir).rstrip("/") + "/"
    rows = (
        db.query(CrawlerScript)
        .filter(CrawlerScript.script_path.startswith(source_prefix))
        .all()
    )
    for row in rows:
        old_path = Path(row.script_path).expanduser().resolve(strict=False)
        if not path_is_under(old_path, source_dir):
            continue
        relative = old_path.relative_to(source_dir)
        row.script_path = str(target_dir / relative)


__all__ = [
    "atomic_site_package_promotion",
    "discard_review_package_files",
    "promote_site_package_files",
]
