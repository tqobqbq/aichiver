"""DB-authoritative current package revision resolution."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aichiver.db.models import SiteAiPackage
from aichiver.packages.layout import PackageLayout
from aichiver.packages.source.contracts import PackageReleaseError, RuntimeSnapshot
from aichiver.packages.source.exports import CommitExportStore

# Package 0 starts from deployment source until its first validated publication.
PACKAGE_ZERO_REVISION = "deployment"


def current_revision(package_id: int, commit_oid: str | None) -> str | None:
    return commit_oid or (PACKAGE_ZERO_REVISION if package_id == 0 else None)


class CurrentReleaseReader:
    """Resolve published commits, with deployment source as package 0's initial release."""

    def __init__(
        self,
        layout: PackageLayout,
        exports: CommitExportStore,
        session_factory: Callable[[], Session],
    ) -> None:
        self._layout = layout
        self._exports = exports
        self._session_factory = session_factory

    def current(self, package_id: int) -> RuntimeSnapshot:
        revision = SiteAiPackage.current_commit_oid
        if package_id == 0:
            revision = func.coalesce(revision, PACKAGE_ZERO_REVISION)
        with self._session_factory() as session:
            commit = session.scalar(
                select(revision).where(
                    SiteAiPackage.id == package_id,
                )
            )
        if commit is None:
            raise PackageReleaseError("package has no published current revision")
        if package_id == 0 and commit == PACKAGE_ZERO_REVISION:
            return self.package_zero()
        return self._exports.materialize(package_id=package_id, commit_oid=commit)

    def package_zero(self) -> RuntimeSnapshot:
        return RuntimeSnapshot(0, self._layout.default_package_root, PACKAGE_ZERO_REVISION)


__all__ = ["CurrentReleaseReader", "PACKAGE_ZERO_REVISION", "current_revision"]
