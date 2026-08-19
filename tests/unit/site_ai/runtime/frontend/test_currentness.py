from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pathlib import Path

import pytest

from sqlalchemy import text

from sqlalchemy.orm import Session

from site_package_sdk import FrontendActionRequest

from aichiver.db.models import (
    FrontendRegistration,
    FrontendReleaseRetention,
    SiteAiPackage,
)

from aichiver.site_ai.extensions.frontend import (
    FrontendRegistrationIdentity,
    frontend_revision_token,
)

from aichiver.site_ai.source.contracts import RuntimeSnapshot

from aichiver.site_ai.runtime.frontend import (
    FrontendCurrentUnavailable,
    FrontendCurrentnessResolver,
    FrontendManifest,
    FrontendReleaseGone,
    FrontendReleaseRepository,
    FrontendRevisionChanged,
)

NOW = datetime(2026, 8, 17, 12, 0, tzinfo=UTC)


class _Releases:
    def __init__(self, *snapshots: RuntimeSnapshot) -> None:
        self.snapshots = snapshots
        self.calls = 0

    def current(self, package_id: object) -> RuntimeSnapshot:
        snapshot = self.snapshots[self.calls % len(self.snapshots)]
        self.calls += 1
        assert snapshot.package_id == package_id
        return snapshot


def _package(db: Session, package_id: int = 7, *, active: bool = True) -> None:
    db.add(
        SiteAiPackage(
            id=package_id,
            is_active=active,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    db.flush()


def _manifest(
    *,
    package_id: int = 7,
    source_digest: str = "a" * 64,
    materialized_digest: str = "b" * 64,
    name: str | None = "console",
) -> FrontendManifest:
    registration = (
        None if name is None else FrontendRegistrationIdentity(name, "frontend/dist")
    )
    revision = frontend_revision_token(
        package_id=package_id,
        source_commit_oid="c" * 40,
        source_digest=source_digest,
        registration=registration,
    )
    return FrontendManifest(
        package_id=package_id,
        package_revision=revision,
        source_commit_oid="c" * 40,
        source_digest=source_digest,
        registered_name=None if registration is None else registration.name,
        static_root=None if registration is None else registration.static_root,
        materialized_digest=None if registration is None else materialized_digest,
    )


def _registration(db: Session, manifest: FrontendManifest) -> None:
    db.add(
        FrontendRegistration(
            package_id=manifest.package_id,
            registered_name=manifest.registered_name,
            static_root=manifest.static_root,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    db.flush()


def _repository() -> FrontendReleaseRepository:
    return FrontendReleaseRepository(clock=lambda _session: NOW)


def _snapshot(tmp_path: Path, manifest: FrontendManifest) -> RuntimeSnapshot:
    source = tmp_path / manifest.source_digest[:8]
    source.mkdir(exist_ok=True)
    return RuntimeSnapshot(
        package_id=manifest.package_id,
        source=source,
        digest=manifest.source_digest,
        commit_oid=manifest.source_commit_oid,
        tree_oid="d" * 40,
    )


def test_combined_resolver_accepts_only_stable_active_identity(
    db: Session,
    tmp_path: Path,
) -> None:
    _package(db)
    repository = _repository()
    manifest = _manifest()
    _registration(db, manifest)
    repository.store_manifest(db, manifest)
    snapshot = _snapshot(tmp_path, manifest)
    releases = _Releases(snapshot)
    resolver = FrontendCurrentnessResolver(db, releases, repository)

    resolved = resolver.current("console")

    assert resolved.manifest == manifest
    assert resolved.source == snapshot
    assert releases.calls == 2

    db.execute(
        text("UPDATE site_ai_packages SET is_active = false WHERE id = :package_id"),
        {"package_id": manifest.package_id},
    )
    with pytest.raises(FrontendCurrentUnavailable, match="updating"):
        resolver.current("console")


def test_combined_resolver_rejects_a_pointer_that_never_stabilizes(
    db: Session,
    tmp_path: Path,
) -> None:
    _package(db)
    repository = _repository()
    first_manifest = _manifest(source_digest="3" * 64)
    second_manifest = _manifest(source_digest="4" * 64)
    _registration(db, first_manifest)
    repository.store_manifest(db, first_manifest)
    repository.store_manifest(db, second_manifest)
    resolver = FrontendCurrentnessResolver(
        db,
        _Releases(
            _snapshot(tmp_path, first_manifest),
            _snapshot(tmp_path, second_manifest),
        ),
        repository,
        attempts=2,
    )

    with pytest.raises(FrontendCurrentUnavailable, match="stabilize"):
        resolver.current("console")


def test_retained_static_is_readable_but_action_is_stale(
    db: Session,
    tmp_path: Path,
) -> None:
    _package(db)
    repository = _repository()
    manifest = _manifest()
    repository.store_manifest(db, manifest)
    db.add(
        FrontendReleaseRetention(
            package_revision=manifest.package_revision,
            superseded_until=NOW + timedelta(minutes=5),
        )
    )
    db.flush()
    resolver = FrontendCurrentnessResolver(
        db,
        _Releases(_snapshot(tmp_path, manifest)),
        repository,
    )

    assert resolver.static("console", manifest.package_revision) == manifest
    with pytest.raises(FrontendRevisionChanged):
        resolver.action("console", manifest.package_revision)

    retention = db.get(FrontendReleaseRetention, manifest.package_revision)
    assert retention is not None
    retention.superseded_until = NOW - timedelta(seconds=1)
    db.flush()
    with pytest.raises(FrontendReleaseGone):
        resolver.static("console", manifest.package_revision)


def test_frontend_action_resolver_pins_the_exact_manifest_source(
    db: Session,
    tmp_path: Path,
) -> None:
    _package(db)
    repository = _repository()
    manifest = _manifest()
    _registration(db, manifest)
    repository.store_manifest(db, manifest)
    resolver = FrontendCurrentnessResolver(
        db,
        _Releases(_snapshot(tmp_path, manifest)),
        repository,
    )

    operation = manifest.action_operation(
        FrontendActionRequest("refresh", {"limit": 3})
    )
    snapshot = resolver.frontend_action(operation)

    assert snapshot.kind == "frontend_action"
    assert snapshot.package_id == manifest.package_id
    assert snapshot.commit_oid == manifest.source_commit_oid
    assert snapshot.digest == manifest.source_digest
