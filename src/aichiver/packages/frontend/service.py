"""Resolve current frontend releases and serve their materialized assets."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.models import SiteAiPackage
from aichiver.packages.routing import PACKAGE_STATE, package_state
from aichiver.packages.contract import read_frontend_registration
from aichiver.packages.frontend.models import (
    FrontendAsset,
    FrontendCurrentUnavailable,
    FrontendNotFound,
    FrontendRelease,
    FrontendReleaseGone,
    FrontendRevisionChanged,
)
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.source.contracts import RuntimeSnapshot

if TYPE_CHECKING:
    from aichiver.packages.runtime import PackageRuntime


class FrontendRuntime:
    """Currentness comes from the database; only the package Runtime loads source."""

    def __init__(
        self, *, package_runtime: PackageRuntime, package_zero: RuntimeSnapshot,
        storage: FrontendReleaseStorage,
    ) -> None:
        self.package_runtime = package_runtime
        self.storage = storage
        registration = read_frontend_registration(package_zero.source)
        self._deployment_name = None if registration is None else registration.name
        self._deployment = FrontendRelease(0, package_zero.revision)
        # Only the deployment fallback has a constant revision across restarts.
        storage.discard(0, package_zero.revision)
        if registration is not None:
            storage.materialize(
                package_id=0, source_root=package_zero.source,
                registration=registration, package_revision=package_zero.revision,
            )

    def resolve_current(self, session: Session, name: str) -> FrontendRelease:
        release, active = self._registered(session, name)
        if not active:
            raise FrontendCurrentUnavailable("frontend package is updating")
        return release

    def resolve_static(self, session: Session, name: str, revision: str) -> FrontendRelease:
        return self._at_revision(session, name, revision, FrontendReleaseGone)

    def resolve_action(self, session: Session, name: str, revision: str) -> FrontendRelease:
        return self._at_revision(session, name, revision, FrontendRevisionChanged)

    def resolve_asset(self, release: FrontendRelease, asset_path: str) -> FrontendAsset:
        return self.storage.resolve(release.package_id, release.revision, asset_path)

    def _at_revision(
        self, session: Session, name: str, revision: str, stale: type[Exception],
    ) -> FrontendRelease:
        try:
            release, active = self._registered(session, name)
        except FrontendNotFound as exc:
            raise stale("frontend revision is not current") from exc
        if release.revision != revision:
            raise stale("frontend revision is not current")
        if not active:
            raise FrontendCurrentUnavailable("frontend package is updating")
        return release

    def _registered(self, session: Session, name: str) -> tuple[FrontendRelease, bool]:
        row = session.execute(
            select(SiteAiPackage.id, PACKAGE_STATE.label("state"), SiteAiPackage.current_commit_oid)
            .where(SiteAiPackage.frontend_registered_name == name)
        ).one_or_none()
        if row is None and name == self._deployment_name:
            package = session.get(SiteAiPackage, 0)
            if package is not None and package.current_commit_oid is None:
                return self._deployment, package_state(session, 0) in {"ready", "waiting"}
        if row is None:
            raise FrontendNotFound("frontend registration does not exist")
        return FrontendRelease(row.id, row.current_commit_oid), row.state in {"ready", "waiting"}


__all__ = ["FrontendRuntime"]
