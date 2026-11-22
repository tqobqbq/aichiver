"""Revision-addressed browser trees materialized for current frontend releases."""

from __future__ import annotations

import mimetypes
from pathlib import Path
from uuid import uuid4

from aichiver.infra.durable_fs import publish_directory, remove_tree
from aichiver.packages.frontend.materialize import (
    FrontendRegistrationIdentity,
    materialize_frontend,
    resolve_frontend_asset,
)
from aichiver.packages.frontend.models import FrontendAsset, FrontendCurrentUnavailable


class FrontendReleaseStorage:
    """``root/<package_id>/<revision>`` holds one complete, published browser tree."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def release_root(self, package_id: int, revision: str) -> Path:
        return self.root / str(package_id) / revision

    def materialize(
        self, *, package_id: int, source_root: Path,
        registration: FrontendRegistrationIdentity, package_revision: str, base_path: str | None = None,
    ) -> Path:
        target = self.release_root(package_id, package_revision)
        if not target.is_dir():
            staging = target.with_name(f".{target.name}.{uuid4().hex}")
            staging.mkdir(parents=True)
            materialize_frontend(
                source_root=source_root, registration=registration,
                package_revision=package_revision, destination=staging, base_path=base_path,
            )
            publish_directory(staging, target)
        return target

    def resolve(self, package_id: int, revision: str, relative_path: str) -> FrontendAsset:
        root = self.release_root(package_id, revision)
        if not root.is_dir():
            raise FrontendCurrentUnavailable("current frontend files are missing")
        path = resolve_frontend_asset(root, relative_path)
        relative = path.relative_to(root).as_posix()
        media_type = mimetypes.guess_type(relative)[0] or "application/octet-stream"
        return FrontendAsset(path, path.stat().st_size, media_type, relative)

    def revisions(self, package_id: int) -> list[str]:
        """Published revisions and interrupted (dot-prefixed) staging of one package."""
        root = self.root / str(package_id)
        return sorted(path.name for path in root.iterdir()) if root.is_dir() else []

    def package_ids(self) -> list[int]:
        return sorted(int(path.name) for path in self.root.iterdir()) if self.root.is_dir() else []

    def discard(self, package_id: int, revision: str) -> bool:
        return remove_tree(self.root / str(package_id) / revision)

    def discard_package(self, package_id: int) -> bool:
        return remove_tree(self.root / str(package_id))


__all__ = ["FrontendReleaseStorage"]
