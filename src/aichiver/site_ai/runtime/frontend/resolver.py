"""Coherent current frontend and trusted action resolution."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.orm import Session

from aichiver.integer_limits import validate_signed_int32
from aichiver.site_ai.extensions.frontend import frontend_revision_token
from aichiver.site_ai.runtime.frontend.models import (
    CurrentSourceResolver,
    FrontendCurrentUnavailable,
    FrontendIntegrityError,
    FrontendManifest,
    FrontendNotFound,
    FrontendReleaseGone,
    FrontendRevisionChanged,
    LocatedFrontendManifest,
    PackageFrontendState,
    ResolvedFrontendRelease,
    RetentionState,
    frontend_name,
    frontend_revision,
)
from aichiver.site_ai.runtime.frontend.repository import FrontendReleaseRepository
from aichiver.site_ai.runtime.package_registry import PackageSnapshot
from aichiver.site_ai.runtime.protocol.operations import FrontendActionOperation
from aichiver.site_ai.source.contracts import RuntimeSnapshot


class FrontendCurrentnessResolver:
    """Resolve coherent DB registration + live source + immutable manifest."""

    def __init__(
        self,
        session: Session,
        releases: CurrentSourceResolver,
        repository: FrontendReleaseRepository | None = None,
        *,
        attempts: int = 3,
    ) -> None:
        if not isinstance(session, Session):
            raise TypeError("frontend repository requires a SQLAlchemy Session")
        if not callable(getattr(releases, "current", None)):
            raise TypeError("releases must define current(package_id)")
        if type(attempts) is not int or attempts <= 0:
            raise ValueError("attempts must be positive")
        self.session = session
        self.releases = releases
        self.repository = repository or FrontendReleaseRepository()
        self.attempts = attempts

    def current(self, name: str) -> ResolvedFrontendRelease:
        name = frontend_name(name)
        return self._resolve(
            lambda: self.repository.registration_by_name(self.session, name)
        )

    def current_for_package(self, package_id: int) -> ResolvedFrontendRelease:
        package = validate_signed_int32(package_id, label="package_id")
        return self._resolve(
            lambda: self.repository.registration_for_package(self.session, package)
        )

    def static(self, name: str, package_revision: str) -> FrontendManifest:
        name = frontend_name(name)
        revision = frontend_revision(package_revision)
        located = self._reachable_manifest(name, revision)
        if located.retention is RetentionState.RETAINED:
            return located.manifest
        try:
            current = self.current(name)
        except FrontendNotFound as exc:
            raise FrontendReleaseGone(
                "frontend release is no longer reachable"
            ) from exc
        if current.manifest.package_revision == revision:
            return located.manifest
        refreshed = self._reachable_manifest(name, revision)
        if refreshed.retention is RetentionState.RETAINED:
            return refreshed.manifest
        raise FrontendReleaseGone("frontend release is no longer reachable")

    def action(self, name: str, package_revision: str) -> FrontendManifest:
        return self._resolve_action(name, package_revision).manifest

    def _resolve_action(
        self,
        name: str,
        package_revision: str,
    ) -> ResolvedFrontendRelease:
        name = frontend_name(name)
        revision = frontend_revision(package_revision)
        located = self._reachable_manifest(name, revision)
        if located.retention is RetentionState.RETAINED:
            raise FrontendRevisionChanged("frontend revision has been superseded")
        try:
            resolved = self._resolve(
                lambda: self.repository.registration_for_package(
                    self.session,
                    located.manifest.package_id,
                )
            )
        except FrontendNotFound as exc:
            raise FrontendReleaseGone(
                "frontend action revision is no longer reachable"
            ) from exc
        if resolved.manifest.identity != located.manifest.identity:
            refreshed = self.repository.locate(self.session, revision)
            if refreshed is not None and refreshed.retention is RetentionState.RETAINED:
                raise FrontendRevisionChanged(
                    "frontend revision has been superseded"
                )
            raise FrontendReleaseGone("frontend action revision is not current")
        return resolved

    def frontend_action(self, operation: FrontendActionOperation) -> PackageSnapshot:
        if type(operation) is not FrontendActionOperation:
            raise TypeError("operation must be FrontendActionOperation")
        expected = FrontendManifest(
            package_id=operation.package_id,
            package_revision=operation.package_revision,
            source_commit_oid=operation.source_commit_oid,
            source_digest=operation.source_digest,
            registered_name=operation.registered_name,
            static_root=operation.static_root,
            materialized_digest=operation.materialized_digest,
        )
        resolved = self._resolve_action(
            operation.registered_name,
            operation.package_revision,
        )
        if resolved.manifest.identity != expected.identity:
            raise FrontendReleaseGone("frontend action manifest changed")
        return PackageSnapshot(
            package_id=operation.package_id,
            source=resolved.source.source,
            digest=operation.source_digest,
            kind="frontend_action",
            commit_oid=operation.source_commit_oid,
        )

    def _resolve(
        self,
        read_state: Callable[[], PackageFrontendState | None],
    ) -> ResolvedFrontendRelease:
        observed_failure: BaseException | None = None
        for _attempt in range(self.attempts):
            first = read_state()
            if first is None or first.registration is None:
                raise FrontendNotFound("frontend registration does not exist")
            if first.is_active is not True:
                raise FrontendCurrentUnavailable("frontend package is updating")
            try:
                source_first = self.releases.current(first.package_id)
                _source_snapshot(source_first, first.package_id)
                revision = frontend_revision_token(
                    package_id=first.package_id,
                    source_commit_oid=source_first.commit_oid,
                    source_digest=source_first.digest,
                    registration=first.registration,
                )
            except Exception as exc:
                observed_failure = exc
                continue
            manifest_first = self.repository.locate(self.session, revision)
            if manifest_first is None:
                observed_failure = FrontendIntegrityError(
                    "current frontend has no immutable release manifest"
                )
                continue
            second = read_state()
            manifest_second = self.repository.locate(self.session, revision)
            if first != second or manifest_first != manifest_second:
                continue
            if manifest_second.retention is not RetentionState.UNRETAINED:
                observed_failure = FrontendIntegrityError(
                    "current frontend unexpectedly has retention state"
                )
                continue
            try:
                source_second = self.releases.current(first.package_id)
                _source_snapshot(source_second, first.package_id)
            except Exception as exc:
                observed_failure = exc
                continue
            if _source_identity(source_first) != _source_identity(source_second):
                continue
            expected = FrontendManifest(
                package_id=first.package_id,
                package_revision=revision,
                source_commit_oid=source_second.commit_oid,
                source_digest=source_second.digest,
                registered_name=first.registered_name,
                static_root=first.static_root,
                materialized_digest=manifest_second.manifest.materialized_digest,
            )
            if expected.identity != manifest_second.manifest.identity:
                observed_failure = FrontendIntegrityError(
                    "current frontend manifest identity is inconsistent"
                )
                continue
            return ResolvedFrontendRelease(manifest_second.manifest, source_second)
        raise FrontendCurrentUnavailable(
            "frontend current identity did not stabilize"
        ) from observed_failure

    def _reachable_manifest(
        self,
        name: str,
        revision: str,
    ) -> LocatedFrontendManifest:
        located = self.repository.locate(self.session, revision)
        if (
            located is None
            or located.manifest.is_tombstone
            or located.manifest.registered_name != name
            or located.retention is RetentionState.EXPIRED
        ):
            raise FrontendReleaseGone("frontend release is no longer reachable")
        return located


def _source_snapshot(value: object, package_id: int) -> RuntimeSnapshot:
    if type(value) is not RuntimeSnapshot or value.package_id != package_id:
        raise FrontendIntegrityError("live source resolver returned the wrong snapshot")
    return value


def _source_identity(value: RuntimeSnapshot) -> tuple[object, ...]:
    return (value.package_id, value.commit_oid, value.digest, value.source)


__all__ = ["FrontendCurrentnessResolver"]
