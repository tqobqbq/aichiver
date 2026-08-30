"""Revision-addressed immutable frontend browser storage."""

from __future__ import annotations

import mimetypes
import os
from pathlib import Path
import re
import shutil
import stat
from uuid import uuid4

from aichiver.integer_limits import validate_signed_int32
from aichiver.site_ai.extensions.frontend import (
    FRONTEND_RELEASE_READY_MARKER,
    FrontendRegistrationIdentity,
    FrontendReleaseError,
    MaterializedFrontend,
    materialize_frontend,
    resolve_frontend_asset,
)
from aichiver.site_ai.package.durability import (
    publish_directory_durably,
    sync_directory_durably,
    sync_directory_tree_durably,
)
from aichiver.site_ai.package.errors import SitePackageError
from aichiver.site_ai.runtime.frontend.models import (
    FrontendAsset,
    FrontendReleaseGone,
    FrontendStorageError,
    FrontendManifest,
    frontend_revision,
)


class FrontendReleaseStorage:
    """Read immutable browser trees addressed by package and revision."""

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

    def package_root(self, package_id: object) -> Path:
        return self.root / str(_package_id(package_id))

    def release_root(
        self,
        package_id: object,
        package_revision: str,
    ) -> Path:
        return self.package_root(package_id) / frontend_revision(package_revision)

    def materialize(
        self,
        *,
        package_id: object,
        source_root: str | Path,
        registration: FrontendRegistrationIdentity,
        package_revision: str,
    ) -> MaterializedFrontend:
        package = _package_id(package_id)
        revision = frontend_revision(package_revision)
        self._ensure_directories()
        self._ensure_package_root(package)
        target = self.release_root(package, revision)
        if target.exists() or target.is_symlink():
            return self.locate(package, revision)
        staging = self.staging_root / (
            f".{package}.{revision}.{uuid4().hex}.tmp"
        )
        try:
            try:
                materialize_frontend(
                    source_root=source_root,
                    registration=registration,
                    package_revision=revision,
                    destination=staging,
                )
            except FrontendReleaseError as exc:
                raise FrontendStorageError(
                    "frontend browser tree is invalid"
                ) from exc
            _write_ready_marker(staging, revision)
            if target.exists() or target.is_symlink():
                return self.locate(package, revision)
            return self._publish_staging(
                staging,
                target,
                package,
                revision,
            )
        finally:
            if staging.exists() or staging.is_symlink():
                _remove_private_staging(staging, self.staging_root)

    def locate(
        self,
        package_id: object,
        package_revision: str,
    ) -> MaterializedFrontend:
        """Require one completely published immutable browser release."""

        package = _package_id(package_id)
        revision = frontend_revision(package_revision)
        self._require_storage_root()
        target = self.release_root(package, revision)
        try:
            _require_ready_release(target, revision)
            return MaterializedFrontend(package_revision=revision, root=target)
        except FrontendStorageError:
            raise
        except (FrontendReleaseError, OSError) as exc:
            raise FrontendStorageError(
                "frontend release changed while being located"
            ) from exc

    def read(self, manifest: FrontendManifest, relative_path: str) -> FrontendAsset:
        if type(manifest) is not FrontendManifest or manifest.is_tombstone:
            raise FrontendReleaseGone("frontend release has no browser tree")
        root = self.locate(
            manifest.package_id,
            manifest.package_revision,
        ).root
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

    def discard_package(self, package_id: object) -> bool:
        """Idempotently detach and remove one package's rebuildable cache."""

        package = _package_id(package_id)
        self._ensure_directories()
        root = self.package_root(package)
        try:
            sync_directory_durably(self.root)
        except SitePackageError as exc:
            raise FrontendStorageError(
                "frontend package cache state was not durable"
            ) from exc
        detached = False
        if root.exists() or root.is_symlink():
            _require_plain_canonical_directory(root)
            staging = self.staging_root / (
                f".discard-package-{package}-{uuid4().hex}.tmp"
            )
            try:
                os.rename(root, staging)
                sync_directory_durably(self.root)
                sync_directory_durably(self.staging_root)
            except (OSError, SitePackageError) as exc:
                raise FrontendStorageError(
                    "frontend package cache could not be detached"
                ) from exc
            detached = True

        leftovers = self._discarded_package_staging(package)
        return detached or leftovers

    def _ensure_directories(self) -> None:
        for directory in (self.root, self.staging_root):
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise FrontendStorageError(
                    "frontend storage directory is unavailable"
                ) from exc
            _require_plain_canonical_directory(directory)

    def _ensure_package_root(self, package_id: int) -> Path:
        root = self.package_root(package_id)
        try:
            root.mkdir(exist_ok=True)
            _require_plain_canonical_directory(root)
            sync_directory_durably(root)
            sync_directory_durably(self.root)
        except (OSError, SitePackageError) as exc:
            raise FrontendStorageError(
                "frontend package storage is unavailable"
            ) from exc
        return root

    def _discarded_package_staging(self, package_id: int) -> bool:
        pattern = re.compile(
            rf"\.discard-package-{re.escape(str(package_id))}-[0-9a-f]{{32}}\.tmp\Z"
        )
        removed = False
        for path in tuple(self.staging_root.iterdir()):
            if pattern.fullmatch(path.name) is None:
                continue
            _remove_private_staging(path, self.staging_root)
            removed = True
        try:
            # Repeat the barrier even after an earlier unlink whose fsync ACK
            # was lost; an empty retry must still prove durable absence.
            sync_directory_durably(self.staging_root)
        except SitePackageError as exc:
            raise FrontendStorageError(
                "frontend package cache cleanup was not durable"
            ) from exc
        return removed

    def _require_storage_root(self) -> None:
        _require_plain_canonical_directory(self.root)

    def _publish_staging(
        self,
        staging: Path,
        target: Path,
        package_id: int,
        revision: str,
    ) -> MaterializedFrontend:
        descriptor = _open_release_directory(staging)
        try:
            staged_identity = _descriptor_identity(descriptor)
            try:
                publish_directory_durably(staging, target)
            except SitePackageError as exc:
                staging_moved = not staging.exists() and not staging.is_symlink()
                if (
                    staging_moved
                    and _plain_directory_identity(target) == staged_identity
                    and _descriptor_identity(descriptor) == staged_identity
                ):
                    try:
                        sync_directory_tree_durably(target)
                        sync_directory_durably(target.parent)
                    except SitePackageError as recovery_error:
                        raise FrontendStorageError(
                            "frontend publication outcome is unknown"
                        ) from recovery_error
                    if (
                        _plain_directory_identity(target) != staged_identity
                        or _descriptor_identity(descriptor) != staged_identity
                    ):
                        raise FrontendStorageError(
                            "frontend publication outcome is unknown"
                        )
                elif staging_moved:
                    raise FrontendStorageError(
                        "frontend publication outcome is unknown"
                    ) from exc
                elif target.exists() or target.is_symlink():
                    return self.locate(package_id, revision)
                else:
                    raise FrontendStorageError(
                        "frontend browser tree could not be published"
                    ) from exc
        finally:
            os.close(descriptor)
        return self.locate(package_id, revision)


def _package_id(value: object) -> int:
    try:
        return validate_signed_int32(value, label="frontend package_id")
    except ValueError as exc:
        raise FrontendStorageError(str(exc)) from exc


def _require_plain_canonical_directory(path: Path) -> None:
    try:
        if path.is_symlink() or not path.is_dir() or path.resolve(strict=True) != path:
            raise FrontendStorageError(
                "frontend storage path is not a plain canonical directory"
            )
    except OSError as exc:
        raise FrontendStorageError("frontend storage path is unavailable") from exc


def _write_ready_marker(root: Path, revision: str) -> None:
    marker = root / FRONTEND_RELEASE_READY_MARKER
    try:
        with marker.open("xb") as stream:
            stream.write(revision.encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
    except (OSError, UnicodeEncodeError) as exc:
        raise FrontendStorageError(
            "frontend release readiness marker could not be written"
        ) from exc


def _require_ready_release(root: Path, revision: str) -> None:
    _require_plain_canonical_directory(root)
    marker = root / FRONTEND_RELEASE_READY_MARKER
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(marker, flags)
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise FrontendStorageError(
                    "frontend release readiness marker is not a private file"
                )
            expected = revision.encode("ascii")
            content = os.read(descriptor, len(expected) + 1)
            after = os.fstat(descriptor)
        finally:
            os.close(descriptor)
    except FrontendStorageError:
        raise
    except (OSError, UnicodeEncodeError) as exc:
        raise FrontendStorageError(
            "frontend release readiness marker is unavailable"
        ) from exc
    if content != expected or _stat_identity(before) != _stat_identity(after):
        raise FrontendStorageError("frontend release readiness marker is invalid")


def _open_release_directory(path: Path) -> int:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_DIRECTORY", 0)
    )
    try:
        return os.open(path, flags)
    except OSError as exc:
        raise FrontendStorageError(
            "frontend release staging cannot be opened"
        ) from exc


def _descriptor_identity(descriptor: int) -> tuple[int, int]:
    try:
        metadata = os.fstat(descriptor)
    except OSError as exc:
        raise FrontendStorageError(
            "frontend release staging cannot be verified"
        ) from exc
    if not stat.S_ISDIR(metadata.st_mode):
        raise FrontendStorageError("frontend release staging is not a directory")
    return metadata.st_dev, metadata.st_ino


def _plain_directory_identity(path: Path) -> tuple[int, int] | None:
    try:
        metadata = path.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        return None
    return metadata.st_dev, metadata.st_ino


def _stat_identity(value: os.stat_result) -> tuple[int, ...]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_mode,
        value.st_nlink,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


def _remove_private_staging(path: Path, staging_root: Path) -> None:
    if path.parent != staging_root or path.is_symlink() or not path.is_dir():
        raise FrontendStorageError("refusing to remove invalid frontend staging")
    try:
        shutil.rmtree(path)
    except OSError as exc:
        raise FrontendStorageError("frontend staging cleanup failed") from exc


__all__ = ["FrontendReleaseStorage"]
