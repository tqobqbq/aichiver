"""Persistence of immutable frontend manifests and retention state."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aichiver.db.models import (
    FrontendRegistration,
    FrontendReleaseManifest as FrontendReleaseManifestRow,
    FrontendReleaseRetention,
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
        frontend_name(name)
        row = session.execute(
            select(
                SiteAiPackage.id,
                SiteAiPackage.is_active,
                FrontendRegistration.registered_name,
                FrontendRegistration.static_root,
            )
            .join(
                FrontendRegistration,
                FrontendRegistration.package_id == SiteAiPackage.id,
            )
            .where(FrontendRegistration.registered_name == name)
        ).one_or_none()
        return None if row is None else _package_state(row)

    def registration_for_package(
        self,
        session: Session,
        package_id: int,
    ) -> PackageFrontendState | None:
        _session(session)
        package = validate_signed_int32(package_id, label="package_id")
        row = session.execute(
            select(
                SiteAiPackage.id,
                SiteAiPackage.is_active,
                FrontendRegistration.registered_name,
                FrontendRegistration.static_root,
            )
            .outerjoin(
                FrontendRegistration,
                FrontendRegistration.package_id == SiteAiPackage.id,
            )
            .where(SiteAiPackage.id == package)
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
                FrontendReleaseManifestRow.source_commit_oid,
                FrontendReleaseManifestRow.source_digest,
                FrontendReleaseManifestRow.registered_name,
                FrontendReleaseManifestRow.static_root,
                FrontendReleaseManifestRow.materialized_digest,
                FrontendReleaseRetention.superseded_until,
            )
            .outerjoin(
                FrontendReleaseRetention,
                FrontendReleaseRetention.package_revision
                == FrontendReleaseManifestRow.package_revision,
            )
            .where(FrontendReleaseManifestRow.package_revision == revision)
        ).one_or_none()
        if row is None:
            return None
        manifest = _manifest(row[:7])
        deadline = row[7]
        if deadline is None:
            state = RetentionState.UNRETAINED
        else:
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
                source_commit_oid=manifest.source_commit_oid,
                source_digest=manifest.source_digest,
                registered_name=manifest.registered_name,
                static_root=manifest.static_root,
                materialized_digest=manifest.materialized_digest,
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
        """Stage immutable identity and mutable retention without committing."""

        self._lock_package(session, manifest.package_id)
        stored = self.store_manifest(session, manifest)
        session.execute(
            delete(FrontendReleaseRetention).where(
                FrontendReleaseRetention.package_revision
                == stored.package_revision
            )
        )
        if predecessor_revision is None:
            return stored
        predecessor = frontend_revision(predecessor_revision)
        if predecessor == stored.package_revision:
            return stored
        previous = self.locate(session, predecessor)
        if previous is None or previous.manifest.package_id != stored.package_id:
            raise FrontendIntegrityError(
                "frontend predecessor does not belong to the target package"
            )
        deadline = _aware_utc(superseded_until)
        retention = session.get(FrontendReleaseRetention, predecessor)
        if retention is None:
            session.add(
                FrontendReleaseRetention(
                    package_revision=predecessor,
                    superseded_until=deadline,
                )
            )
        else:
            retention.superseded_until = deadline
        return stored

    def prune_expired(
        self,
        session: Session,
        *,
        now: datetime | None = None,
    ) -> int:
        """Revoke DB reachability only; browser bytes remain for offline GC."""

        _session(session)
        cutoff = _aware_utc(now if now is not None else self._clock(session))
        candidates = tuple(
            session.execute(
                select(
                    FrontendReleaseManifestRow.package_id,
                    FrontendReleaseRetention.package_revision,
                )
                .join(
                    FrontendReleaseManifestRow,
                    FrontendReleaseManifestRow.package_revision
                    == FrontendReleaseRetention.package_revision,
                )
                .where(FrontendReleaseRetention.superseded_until <= cutoff)
                .order_by(
                    FrontendReleaseManifestRow.package_id.asc(),
                    FrontendReleaseRetention.package_revision.asc(),
                )
            ).all()
        )
        if not candidates:
            return 0
        package_ids = tuple(sorted({int(row.package_id) for row in candidates}))
        for package_id in package_ids:
            self._lock_package(session, package_id, required=False)

        candidate_revisions = tuple(
            str(row.package_revision) for row in candidates
        )
        revisions = tuple(
            session.scalars(
                select(FrontendReleaseRetention.package_revision)
                .join(
                    FrontendReleaseManifestRow,
                    FrontendReleaseManifestRow.package_revision
                    == FrontendReleaseRetention.package_revision,
                )
                .where(
                    FrontendReleaseRetention.package_revision.in_(
                        candidate_revisions
                    ),
                    FrontendReleaseRetention.superseded_until <= cutoff,
                    FrontendReleaseManifestRow.package_id.in_(package_ids),
                )
                .order_by(
                    FrontendReleaseRetention.package_revision.asc()
                )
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
        registered_name=values[2],
        static_root=values[3],
    )


def _manifest(values: object) -> FrontendManifest:
    row = tuple(values)  # type: ignore[arg-type]
    return FrontendManifest(
        package_id=int(row[0]),
        package_revision=row[1],
        source_commit_oid=row[2],
        source_digest=row[3],
        registered_name=row[4],
        static_root=row[5],
        materialized_digest=row[6],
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
