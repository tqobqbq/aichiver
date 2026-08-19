"""Revision-addressed immutable frontend browser storage."""

from __future__ import annotations

import mimetypes
import os
from pathlib import Path
import shutil
import stat
from uuid import uuid4

from aichiver.site_ai.extensions.frontend import (
    FrontendRegistrationIdentity,
    FrontendReleaseError,
    MaterializedFrontend,
    materialize_frontend,
    resolve_frontend_asset,
)
from aichiver.site_ai.package.durability import publish_directory_durably
from aichiver.site_ai.package.errors import SitePackageError
from aichiver.site_ai.package.tree import PackageTree, PackageTreeError
from aichiver.site_ai.runtime.frontend.models import (
    FrontendAsset,
    FrontendIntegrityError,
    FrontendReleaseGone,
    FrontendStorageError,
    FrontendManifest,
    frontend_revision,
)


class FrontendReleaseStorage:
    """Read immutable materialized browser trees addressed only by revision."""

    def __init__(
        self,
        root: str | Path,
        *,
        staging_root: str | Path | None = None,
        asset_max_bytes: int = 16 * 1024 * 1024,
    ) -> None:
        path = Path(root).expanduser()
        if not path.is_absolute():
            path = path.absolute()
        staging = (
            path.parent / "staging"
            if staging_root is None
            else Path(staging_root).expanduser()
        )
        if not staging.is_absolute():
            staging = staging.absolute()
        if path == staging or path in staging.parents or staging in path.parents:
            raise ValueError("frontend releases and staging must not overlap")
        if type(asset_max_bytes) is not int or asset_max_bytes <= 0:
            raise ValueError("asset_max_bytes must be positive")
        self.root = path
        self.staging_root = staging
        self.asset_max_bytes = asset_max_bytes

    def release_root(self, package_revision: str) -> Path:
        return self.root / frontend_revision(package_revision)

    def materialize(
        self,
        *,
        source_root: str | Path,
        registration: FrontendRegistrationIdentity,
        package_revision: str,
    ) -> MaterializedFrontend:
        revision = frontend_revision(package_revision)
        self._ensure_directories()
        staging = self.staging_root / f".{revision}.{uuid4().hex}.tmp"
        built: MaterializedFrontend | None = None
        try:
            built = materialize_frontend(
                source_root=source_root,
                registration=registration,
                package_revision=revision,
                destination=staging,
            )
            target = self.release_root(revision)
            if target.exists() or target.is_symlink():
                return self._reuse_existing(target, built)
            try:
                publish_directory_durably(staging, target)
            except SitePackageError as exc:
                if target.exists() and not target.is_symlink():
                    return self._reuse_existing(target, built)
                raise FrontendStorageError(
                    "frontend browser tree could not be published"
                ) from exc
            return MaterializedFrontend(
                package_revision=revision,
                root=target,
                materialized_digest=built.materialized_digest,
            )
        finally:
            if staging.exists() or staging.is_symlink():
                _remove_private_staging(staging, self.staging_root)

    def read(self, manifest: FrontendManifest, relative_path: str) -> FrontendAsset:
        if type(manifest) is not FrontendManifest or manifest.is_tombstone:
            raise FrontendReleaseGone("frontend release has no browser tree")
        root = self.release_root(manifest.package_revision)
        self._require_storage_root()
        try:
            tree = PackageTree.capture(root)
        except PackageTreeError as exc:
            raise FrontendStorageError("frontend browser tree is unavailable") from exc
        if tree.digest != manifest.materialized_digest:
            raise FrontendStorageError("frontend browser tree digest is inconsistent")
        try:
            asset = resolve_frontend_asset(root, relative_path, spa_fallback=True)
        except FileNotFoundError:
            raise
        except FrontendReleaseError as exc:
            raise FrontendStorageError("frontend asset path is invalid") from exc
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(asset, flags)
            try:
                metadata = os.fstat(descriptor)
                if not stat.S_ISREG(metadata.st_mode):
                    raise FrontendStorageError("frontend asset is not a plain file")
                if metadata.st_size > self.asset_max_bytes:
                    raise FrontendStorageError(
                        "frontend asset exceeds its response limit"
                    )
                with os.fdopen(descriptor, "rb", closefd=False) as stream:
                    content = stream.read(self.asset_max_bytes + 1)
                size = metadata.st_size
            finally:
                os.close(descriptor)
        except OSError as exc:
            raise FrontendStorageError("frontend asset is unavailable") from exc
        if len(content) != size or len(content) > self.asset_max_bytes:
            raise FrontendStorageError("frontend asset changed while being read")
        relative = asset.relative_to(root).as_posix()
        requested = relative_path.strip("/") or "index.html"
        fallback = relative == "index.html" and requested != "index.html"
        media_type = mimetypes.guess_type(relative)[0] or "application/octet-stream"
        return FrontendAsset(content, media_type, relative, fallback)

    def _ensure_directories(self) -> None:
        for directory in (self.root, self.staging_root):
            directory.mkdir(parents=True, exist_ok=True)
            _require_plain_canonical_directory(directory)

    def _require_storage_root(self) -> None:
        _require_plain_canonical_directory(self.root)

    def _reuse_existing(
        self,
        target: Path,
        built: MaterializedFrontend,
    ) -> MaterializedFrontend:
        try:
            digest = PackageTree.capture(target).digest
        except PackageTreeError as exc:
            raise FrontendStorageError(
                "existing frontend browser release is invalid"
            ) from exc
        if digest != built.materialized_digest:
            raise FrontendIntegrityError(
                "existing frontend revision has different browser bytes"
            )
        return MaterializedFrontend(
            package_revision=built.package_revision,
            root=target,
            materialized_digest=digest,
        )


def _require_plain_canonical_directory(path: Path) -> None:
    try:
        if path.is_symlink() or not path.is_dir() or path.resolve(strict=True) != path:
            raise FrontendStorageError(
                "frontend storage path is not a plain canonical directory"
            )
    except OSError as exc:
        raise FrontendStorageError("frontend storage path is unavailable") from exc


def _remove_private_staging(path: Path, staging_root: Path) -> None:
    if path.parent != staging_root or path.is_symlink() or not path.is_dir():
        raise FrontendStorageError("refusing to remove invalid frontend staging")
    try:
        shutil.rmtree(path)
    except OSError as exc:
        raise FrontendStorageError("frontend staging cleanup failed") from exc


__all__ = ["FrontendReleaseStorage"]
