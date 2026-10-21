"""Commit-addressed runtime exports: a rebuildable cache of published package source."""

from __future__ import annotations

from pathlib import Path
import shutil

from aichiver.infra.durable_fs import remove_tree
from aichiver.packages.layout import PackageLayout, package_lock
from aichiver.packages.source.contracts import RuntimeSnapshot
from aichiver.packages.source.repository import PackageRepository


class CommitExportStore:
    """Git and the database own revision truth; a published export is complete."""

    def __init__(self, layout: PackageLayout, repository: PackageRepository) -> None:
        self.layout = layout
        self.repository = repository

    def materialize(self, *, package_id: int, commit_oid: str) -> RuntimeSnapshot:
        final = self.layout.release(package_id, commit_oid)
        if not final.is_dir():
            with package_lock(package_id):
                if not final.is_dir():
                    self.repository.export_commit(commit_oid, final)
        return RuntimeSnapshot(package_id, final, commit_oid)

    def discard_package(self, package_id: int) -> bool:
        return self.discard_path(package_id, self.layout.package_releases(package_id))

    def entries(self) -> list[tuple[int, Path]]:
        """Every ``(package_id, export or interrupted staging)`` on disk."""
        return [
            (int(package.name), path)
            for package in self.layout.releases.iterdir()
            for path in package.iterdir()
        ]

    def discard_path(self, package_id: int, root: Path) -> bool:
        with package_lock(package_id):
            removed = remove_tree(root)
        # Imports rebuild the Cells' cached bytecode of a removed export.
        shutil.rmtree(self.layout.pycache / root.relative_to(root.anchor), ignore_errors=True)
        return removed


__all__ = ["CommitExportStore"]
