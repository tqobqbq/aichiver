"""Commit-addressed runtime export cache for non-default packages."""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import shutil
import stat
import time
from uuid import uuid4

from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.durability import sync_directory_durably
from aichiver.site_ai.package.layout import PackageLayout, nondefault_package_id
from aichiver.site_ai.package.errors import SitePackageError
from aichiver.site_ai.source.contracts import PackageReleaseError
from aichiver.site_ai.source.repository import PackageRepository


_EXPORT_STAGING_RE = re.compile(
    r"\.(?:[0-9a-f]{40}|[0-9a-f]{64})\.[0-9a-f]{32}\.staging\Z"
)
_DISCARD_RE = re.compile(
    r"discard-(?:package-)?-?[1-9][0-9]*-"
    r"(?:(?:[0-9a-f]{40}|[0-9a-f]{64})-)?[0-9a-f]{32}\Z"
)


@dataclass(frozen=True, slots=True)
class PackageExport:
    package_id: int
    revision: str
    source: Path


class CommitExportStore:
    """Rebuildable cache; Git + DB, never this directory, owns revision truth."""

    def __init__(self, layout: PackageLayout, repository: PackageRepository) -> None:
        if repository.layout is not layout:
            raise ValueError("repository and export store layouts differ")
        self.layout = layout
        self.repository = repository

    def materialize(
        self,
        *,
        package_id: object,
        commit_oid: object,
    ) -> PackageExport:
        package = nondefault_package_id(package_id)
        commit = self.repository.require_commit(commit_oid)
        self.layout.ensure_directories()
        parent = self.layout.package_releases(package)
        final = self.layout.release(package, commit)
        with package_asset_lock(self.layout, package):
            _ensure_plain_directory(parent)
            if final.exists() or final.is_symlink():
                return self._existing(package, commit, final)
            exported = self.repository.export_commit(commit, final)
            return PackageExport(package, exported.commit_oid, exported.source)

    def locate(self, *, package_id: object, commit_oid: object) -> PackageExport:
        package = nondefault_package_id(package_id)
        commit = self.repository.object_id(commit_oid)
        return self._existing(package, commit, self.layout.release(package, commit))

    def discard(self, *, package_id: object, commit_oid: object) -> bool:
        package = nondefault_package_id(package_id)
        commit = self.repository.object_id(commit_oid)
        root = self.layout.release(package, commit)
        with package_asset_lock(self.layout, package):
            if not root.exists() and not root.is_symlink():
                return False
            _require_plain_directory(root)
            staged = self.layout.export_staging / (
                f"discard-{package}-{commit}-{uuid4().hex}"
            )
            _stage_discard(root, staged)
        _discard_staged(staged)
        return True

    def discard_package(self, package_id: object) -> bool:
        package = nondefault_package_id(package_id)
        root = self.layout.package_releases(package)
        with package_asset_lock(self.layout, package):
            if not root.exists() and not root.is_symlink():
                return False
            _require_plain_directory(root)
            staged = self.layout.export_staging / (
                f"discard-package-{package}-{uuid4().hex}"
            )
            _stage_discard(root, staged)
        _discard_staged(staged)
        return True

    def package_ids(self) -> tuple[int, ...]:
        self.layout.ensure_directories()
        result: list[int] = []
        for path in self.layout.releases.iterdir():
            _require_plain_directory(path)
            result.append(nondefault_package_id(path.name))
        return tuple(sorted(result))

    def revisions(self, package_id: object) -> tuple[str, ...]:
        package = nondefault_package_id(package_id)
        root = self.layout.package_releases(package)
        if not root.exists() and not root.is_symlink():
            return ()
        _require_plain_directory(root)
        revisions: list[str] = []
        for path in root.iterdir():
            if _EXPORT_STAGING_RE.fullmatch(path.name) is not None:
                continue
            _require_plain_directory(path)
            revisions.append(self.repository.object_id(path.name))
        return tuple(sorted(revisions))

    def cleanup_transients(
        self,
        *,
        minimum_age_seconds: float = 3600.0,
    ) -> tuple[Path, ...]:
        """Remove recognized crash garbage without interpreting it as a revision."""

        if (
            isinstance(minimum_age_seconds, bool)
            or not isinstance(minimum_age_seconds, (int, float))
            or not math.isfinite(float(minimum_age_seconds))
            or minimum_age_seconds < 0
        ):
            raise ValueError("minimum_age_seconds must be non-negative")
        self.layout.ensure_directories()
        cutoff = time.time() - float(minimum_age_seconds)
        removed: list[Path] = []

        for package_path in tuple(self.layout.releases.iterdir()):
            package = nondefault_package_id(package_path.name)
            with package_asset_lock(self.layout, package):
                if not package_path.exists() and not package_path.is_symlink():
                    continue
                _require_plain_directory(package_path)
                package_changed = False
                for path in tuple(package_path.iterdir()):
                    if (
                        _EXPORT_STAGING_RE.fullmatch(path.name) is None
                        or not _old_enough(path, cutoff)
                    ):
                        continue
                    _require_plain_directory(path)
                    _make_writable(path)
                    shutil.rmtree(path)
                    removed.append(path)
                    package_changed = True
                if package_changed:
                    _sync_directory(package_path)

        for path in tuple(self.layout.export_staging.iterdir()):
            if (
                _DISCARD_RE.fullmatch(path.name) is None
                or not _old_enough(path, cutoff)
            ):
                continue
            if path.is_symlink():
                raise PackageReleaseError(
                    f"commit export transient is a symlink: {path}"
                )
            if path.is_dir():
                _make_writable(path)
                shutil.rmtree(path)
            elif path.is_file():
                path.unlink()
            else:
                raise PackageReleaseError(
                    f"commit export transient is not plain: {path}"
                )
            removed.append(path)
        if removed:
            _sync_directory(self.layout.export_staging)
        return tuple(sorted(removed))

    @staticmethod
    def _existing(package: int, commit: str, root: Path) -> PackageExport:
        _require_plain_directory(root)
        return PackageExport(package, commit, root)


def _require_plain_directory(path: Path) -> None:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise PackageReleaseError(f"commit export is unavailable: {path}") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise PackageReleaseError(f"commit export is not a plain directory: {path}")


def _ensure_plain_directory(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PackageReleaseError(f"commit export parent is unavailable: {path}") from exc
    _require_plain_directory(path)


def _make_writable(root: Path) -> None:
    for directory, names, files in os.walk(root, topdown=False, followlinks=False):
        base = Path(directory)
        for name in files:
            path = base / name
            if not path.is_symlink():
                path.chmod(0o600)
        for name in names:
            path = base / name
            if not path.is_symlink():
                path.chmod(0o700)
        base.chmod(0o700)


def _stage_discard(root: Path, staged: Path) -> None:
    _ensure_plain_directory(staged.parent)
    if staged.exists() or staged.is_symlink():
        raise PackageReleaseError("commit export discard target already exists")
    try:
        os.rename(root, staged)
        _sync_directory(root.parent)
        if staged.parent != root.parent:
            _sync_directory(staged.parent)
    except (OSError, SitePackageError) as exc:
        raise PackageReleaseError("commit export could not be detached") from exc


def _discard_staged(path: Path) -> None:
    try:
        _make_writable(path)
        shutil.rmtree(path)
        _sync_directory(path.parent)
    except (OSError, PackageReleaseError, SitePackageError):
        # The revision name is already unreachable.  A recognized staging name
        # deliberately remains for age-gated maintenance.
        return


def _old_enough(path: Path, cutoff: float) -> bool:
    try:
        return path.lstat().st_mtime <= cutoff
    except OSError as exc:
        raise PackageReleaseError(
            f"commit export transient is unavailable: {path}"
        ) from exc


def _sync_directory(path: Path) -> None:
    try:
        sync_directory_durably(path)
    except SitePackageError as exc:
        raise PackageReleaseError(
            f"commit export directory could not be synchronized: {path}"
        ) from exc


__all__ = ["CommitExportStore", "PackageExport"]
