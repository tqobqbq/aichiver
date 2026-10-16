"""DB-authoritative current package revision resolution."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.models import SiteAiPackage
from aichiver.packages.layout import PackageLayout
from aichiver.packages.source.contracts import PackageReleaseError, RuntimeSnapshot
from aichiver.packages.source.exports import CommitExportStore

# Package 0 ships with the deployment and changes only with it.
PACKAGE_ZERO_REVISION = "deployment"


class CurrentReleaseReader:
    """Resolve Package 0 from deployment source and other packages from DB+Git."""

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
        if package_id == 0:
            return self.package_zero()
        with self._session_factory() as session:
            commit = session.scalar(
                select(SiteAiPackage.current_commit_oid).where(
                    SiteAiPackage.id == package_id, SiteAiPackage.is_active.is_(True),
                )
            )
        if commit is None:
            raise PackageReleaseError("package has no active current revision")
        return self._exports.materialize(package_id=package_id, commit_oid=commit)

    def package_zero(self) -> RuntimeSnapshot:
        return RuntimeSnapshot(0, self._layout.default_package_root, PACKAGE_ZERO_REVISION)


__all__ = ["CurrentReleaseReader", "PACKAGE_ZERO_REVISION"]
