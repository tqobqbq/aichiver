"""Persistence of frontend registration, immutable manifests, and retention."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aichiver.db.models import (
    FrontendReleaseManifest as FrontendReleaseManifestRow,
    SiteAiPackage,
)
from aichiver.integer_limits import validate_signed_int32
from aichiver.site_ai.runtime.frontend.models import (
    FrontendIntegrityError,
    FrontendManifest,
    LocatedFrontendManifest,
    PackageFrontendState,
    RetentionState,
    frontend_name,
    frontend_revision,
)

DatabaseClock = Callable[[Session], datetime]


class FrontendReleaseRepository:
    """Frontend control facts; callers own the surrounding transaction."""

    def __init__(self, *, clock: DatabaseClock | None = None) -> None:
        self._clock = clock or _database_clock

    def registration_by_name(
        self,
        session: Session,
        name: str,
    ) -> PackageFrontendState | None:
        _session(session)
        normalized = frontend_name(name)
        row = session.execute(
            select(
                SiteAiPackage.id,
                SiteAiPackage.is_active,
                SiteAiPackage.current_commit_oid,
                SiteAiPackage.frontend_registered_name,
                SiteAiPackage.frontend_static_root,
            ).where(
                SiteAiPackage.id != 0,
                SiteAiPackage.frontend_registered_name == normalized,
            )
        ).one_or_none()
        return None if row is None else _package_state(row)

    def registration_for_package(
        self,
        session: Session,
        package_id: int,
    ) -> PackageFrontendState | None:
        _session(session)
        package = validate_signed_int32(package_id, label="package_id")
        if package == 0:
            return None
        row = session.execute(
            select(
                SiteAiPackage.id,
                SiteAiPackage.is_active,
                SiteAiPackage.current_commit_oid,
                SiteAiPackage.frontend_registered_name,
                SiteAiPackage.frontend_static_root,
            ).where(SiteAiPackage.id == package)
        ).one_or_none()
        return None if row is None else _package_state(row)

    def locate(
        self,
        session: Session,
        package_revision: str,
    ) -> LocatedFrontendManifest | None:
        _session(session)
        revision = frontend_revision(package_revision)
        row = session.execute(
            select(
                FrontendReleaseManifestRow.package_id,
                FrontendReleaseManifestRow.package_revision,
                FrontendReleaseManifestRow.source_revision,
                FrontendReleaseManifestRow.registered_name,
                FrontendReleaseManifestRow.static_root,
                FrontendReleaseManifestRow.superseded_until,
            ).where(FrontendReleaseManifestRow.package_revision == revision)
        ).one_or_none()
        if row is None:
            return None
        manifest = _manifest(row[:5])
        deadline = row[5]
        if deadline is None:
            return LocatedFrontendManifest(manifest, RetentionState.UNRETAINED, None)
        deadline = _aware_utc(deadline)
        state = (
            RetentionState.RETAINED
            if deadline > _aware_utc(self._clock(session))
            else RetentionState.EXPIRED
        )
        return LocatedFrontendManifest(manifest, state, deadline)

    def store_manifest(
        self,
        session: Session,
        manifest: FrontendManifest,
    ) -> FrontendManifest:
        _session(session)
        if type(manifest) is not FrontendManifest:
            raise TypeError("manifest must be FrontendManifest")
        existing = self.locate(session, manifest.package_revision)
        if existing is None:
            row = FrontendReleaseManifestRow(
                package_id=manifest.package_id,
                package_revision=manifest.package_revision,
                source_revision=manifest.source_revision,
                registered_name=manifest.registered_name,
                static_root=manifest.static_root,
                superseded_until=None,
            )
            try:
                with session.begin_nested():
                    session.add(row)
                    session.flush((row,))
            except IntegrityError:
                existing = self.locate(session, manifest.package_revision)
                if existing is None:
                    raise FrontendIntegrityError(
                        "frontend manifest insert conflicted without an exact row"
                    ) from None
            else:
                return manifest
        if existing.manifest.identity != manifest.identity:
            raise FrontendIntegrityError(
                "frontend revision collision has a different immutable identity"
            )
        return existing.manifest

    def publish(
        self,
        session: Session,
        manifest: FrontendManifest,
        *,
        predecessor_revision: str | None,
        superseded_until: datetime,
    ) -> FrontendManifest:
        """Stage immutable identity and predecessor retention without committing."""

        self._lock_package(session, manifest.package_id)
        stored = self.store_manifest(session, manifest)
        current = session.get(FrontendReleaseManifestRow, stored.package_revision)
        if current is None:
            raise FrontendIntegrityError("stored frontend manifest disappeared")
        current.superseded_until = None
        if predecessor_revision is None:
            return stored
        predecessor = frontend_revision(predecessor_revision)
        if predecessor == stored.package_revision:
            return stored
        previous = session.get(FrontendReleaseManifestRow, predecessor)
        if previous is None or int(previous.package_id) != stored.package_id:
            raise FrontendIntegrityError(
                "frontend predecessor does not belong to the target package"
            )
        previous.superseded_until = _aware_utc(superseded_until)
        return stored

    def prune_expired(
        self,
        session: Session,
        *,
        now: datetime | None = None,
    ) -> int:
        """Revoke expired DB reachability; browser bytes remain for offline GC."""

        _session(session)
        cutoff = _aware_utc(now if now is not None else self._clock(session))
        candidates = tuple(
            session.execute(
                select(
                    FrontendReleaseManifestRow.package_id,
                    FrontendReleaseManifestRow.package_revision,
                )
                .where(FrontendReleaseManifestRow.superseded_until <= cutoff)
                .order_by(
                    FrontendReleaseManifestRow.package_id.asc(),
                    FrontendReleaseManifestRow.package_revision.asc(),
                )
            ).all()
        )
        if not candidates:
            return 0
        package_ids = tuple(sorted({int(row.package_id) for row in candidates}))
        for package_id in package_ids:
            self._lock_package(session, package_id, required=False)
        revisions = tuple(
            session.scalars(
                select(FrontendReleaseManifestRow.package_revision)
                .where(
                    FrontendReleaseManifestRow.package_revision.in_(
                        tuple(str(row.package_revision) for row in candidates)
                    ),
                    FrontendReleaseManifestRow.superseded_until <= cutoff,
                    FrontendReleaseManifestRow.package_id.in_(package_ids),
                )
                .order_by(FrontendReleaseManifestRow.package_revision.asc())
            )
        )
        if not revisions:
            return 0
        session.execute(
            delete(FrontendReleaseManifestRow).where(
                FrontendReleaseManifestRow.package_revision.in_(revisions)
            )
        )
        return len(revisions)

    def cache_reachability(self, session: Session) -> dict[int, frozenset[str]]:
        """Project every DB-reachable nonzero-package browser revision."""

        _session(session)
        rows = session.execute(
            select(
                FrontendReleaseManifestRow.package_id,
                FrontendReleaseManifestRow.package_revision,
            ).order_by(
                FrontendReleaseManifestRow.package_id.asc(),
                FrontendReleaseManifestRow.package_revision.asc(),
            )
        ).all()
        reachable: dict[int, set[str]] = {}
        for raw_package_id, raw_revision in rows:
            package_id = validate_signed_int32(
                raw_package_id,
                label="frontend manifest package_id",
            )
            reachable.setdefault(package_id, set()).add(frontend_revision(raw_revision))
        return {
            package_id: frozenset(revisions)
            for package_id, revisions in reachable.items()
        }

    @staticmethod
    def _lock_package(
        session: Session,
        package_id: int,
        *,
        required: bool = True,
    ) -> bool:
        locked = session.scalar(
            select(SiteAiPackage.id)
            .where(SiteAiPackage.id == package_id)
            .with_for_update()
        )
        if locked is None:
            if required:
                raise FrontendIntegrityError(
                    "frontend package disappeared while publishing"
                )
            return False
        return True


def _package_state(row: object) -> PackageFrontendState:
    values = tuple(row)  # type: ignore[arg-type]
    return PackageFrontendState(
        package_id=int(values[0]),
        is_active=values[1],
        current_commit_oid=values[2],
        registered_name=values[3],
        static_root=values[4],
    )


def _manifest(values: object) -> FrontendManifest:
    row = tuple(values)  # type: ignore[arg-type]
    return FrontendManifest(
        package_id=int(row[0]),
        package_revision=row[1],
        source_revision=row[2],
        registered_name=row[3],
        static_root=row[4],
    )


def _database_clock(session: Session) -> datetime:
    value = session.scalar(select(func.current_timestamp()))
    if not isinstance(value, datetime):
        raise FrontendIntegrityError("database clock returned an invalid value")
    return _aware_utc(value)


def _aware_utc(value: object) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("frontend retention deadline must be a datetime")
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _session(value: object) -> Session:
    if not isinstance(value, Session):
        raise TypeError("frontend repository requires a SQLAlchemy Session")
    return value


__all__ = ["FrontendReleaseRepository"]
