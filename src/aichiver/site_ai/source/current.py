"""DB-authoritative current package revision resolution."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.models import SiteAiPackage
from aichiver.site_ai.package.layout import PackageLayout, package_id
from aichiver.site_ai.source.contracts import (
    PackageReleaseError,
    RuntimeSnapshot,
    require_source_revision,
)
from aichiver.site_ai.source.exports import CommitExportStore


class CurrentReleaseReader:
    """Resolve Package 0 from deployment source and other packages from DB+Git."""

    def __init__(
        self,
        layout: PackageLayout,
        exports: CommitExportStore,
        session_factory: Callable[[], Session],
        *,
        application_deployment_revision: str,
    ) -> None:
        if exports.layout is not layout:
            raise ValueError("current reader and export store layouts differ")
        if not callable(session_factory):
            raise TypeError("session_factory must be callable")
        revision = require_source_revision(application_deployment_revision)
        self._layout = layout
        self._exports = exports
        self._session_factory = session_factory
        self._application_deployment_revision = revision

    def current(self, package_id_value: object) -> RuntimeSnapshot:
        package = package_id(package_id_value)
        if package == 0:
            return self.resolve(0, None)

        session = self._session_factory()
        try:
            row = session.execute(
                select(
                    SiteAiPackage.is_active,
                    SiteAiPackage.current_commit_oid,
                ).where(SiteAiPackage.id == package)
            ).one_or_none()
        finally:
            session.close()
        if row is None or row.is_active is not True or row.current_commit_oid is None:
            raise PackageReleaseError("package has no active current revision")
        return self.resolve(package, row.current_commit_oid)

    def resolve(
        self,
        package_id_value: object,
        current_commit_oid: object | None,
    ) -> RuntimeSnapshot:
        """Resolve an already-read DB revision without a second database query."""

        package = package_id(package_id_value)
        if package == 0:
            if current_commit_oid is not None:
                raise PackageReleaseError("Package 0 must not have a Git revision")
            source = self._layout.default_package_root
            if not source.is_dir() or source.is_symlink():
                raise PackageReleaseError("Package 0 deployment source is unavailable")
            return RuntimeSnapshot(
                package_id=0,
                source=source,
                revision=self._application_deployment_revision,
            )
        if current_commit_oid is None:
            raise PackageReleaseError("non-default package has no current revision")
        exported = self._exports.materialize(
            package_id=package,
            commit_oid=current_commit_oid,
        )
        return RuntimeSnapshot(
            package_id=package,
            source=exported.source,
            revision=exported.revision,
        )


__all__ = ["CurrentReleaseReader"]
