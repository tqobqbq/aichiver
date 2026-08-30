from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pathlib import Path

import pytest

from sqlalchemy import text

from sqlalchemy.orm import Session

from site_package_sdk import FrontendActionRequest

from aichiver.db.models import FrontendReleaseManifest, SiteAiPackage

from aichiver.site_ai.extensions.frontend import (
    FrontendRegistrationIdentity,
    frontend_revision_token,
)

from aichiver.site_ai.source.contracts import RuntimeSnapshot

from aichiver.site_ai.runtime.frontend import (
    FrontendCurrentUnavailable,
    FrontendCurrentnessResolver,
    FrontendIntegrityError,
    FrontendManifest,
    FrontendReleaseGone,
    FrontendReleaseRepository,
    FrontendRevisionChanged,
    ResolvedFrontendRelease,
    resolve_deployment_frontend,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 8, 17, 12, 0, tzinfo=UTC)


class _Releases:
    def __init__(self, *snapshots: RuntimeSnapshot) -> None:
        self.snapshots = snapshots
        self.calls = 0

    def resolve(
        self,
        package_id: object,
        current_commit_oid: object | None,
    ) -> RuntimeSnapshot:
        snapshot = self.snapshots[self.calls % len(self.snapshots)]
        self.calls += 1
        assert snapshot.package_id == package_id
        del current_commit_oid
        return snapshot


def _package(db: Session, package_id: int = 7, *, active: bool = True) -> None:
    db.add(
        SiteAiPackage(
            id=package_id,
            is_active=active,
            current_commit_oid="c" * 40 if active else None,
        )
    )
    db.flush()


def _manifest(
    *,
    package_id: int = 7,
    source_revision: str = "c" * 40,
    name: str | None = "console",
) -> FrontendManifest:
    registration = (
        None if name is None else FrontendRegistrationIdentity(name, "frontend/dist")
    )
    revision = frontend_revision_token(
        package_id=package_id,
        source_revision=source_revision,
        registration=registration,
    )
    return FrontendManifest(
        package_id=package_id,
        package_revision=revision,
        source_revision=source_revision,
        registered_name=None if registration is None else registration.name,
        static_root=None if registration is None else registration.static_root,
    )


def _registration(db: Session, manifest: FrontendManifest) -> None:
    package = db.get(SiteAiPackage, manifest.package_id)
    assert package is not None
    package.frontend_registered_name = manifest.registered_name
    package.frontend_static_root = manifest.static_root
    db.flush()


def _repository() -> FrontendReleaseRepository:
    return FrontendReleaseRepository(clock=lambda _session: NOW)


def _snapshot(tmp_path: Path, manifest: FrontendManifest) -> RuntimeSnapshot:
    source = tmp_path / manifest.source_revision[:8]
    source.mkdir(exist_ok=True)
    return RuntimeSnapshot(
        package_id=manifest.package_id,
        source=source,
        revision=manifest.source_revision,
    )


def _deployment(
    tmp_path: Path,
    *,
    revision: str,
    name: str = "console",
) -> tuple[_Releases, ResolvedFrontendRelease]:
    source = tmp_path / f"deployment-{revision}"
    browser = source / "browser"
    browser.mkdir(parents=True)
    (source / "router.py").write_text(
        "def route(ctx, url):\n    return None\n",
        encoding="utf-8",
    )
    (source / "lifecycle.py").write_text(
        "def prepare(ctx):\n    pass\n\ndef trial(ctx):\n    pass\n",
        encoding="utf-8",
    )
    (source / "frontend.json").write_text(
        f'{{"name":"{name}","static_root":"browser"}}\n',
        encoding="utf-8",
    )
    (browser / "index.html").write_text("ready\n", encoding="utf-8")
    releases = _Releases(RuntimeSnapshot(0, source, revision))
    deployment = resolve_deployment_frontend(releases)
    assert deployment is not None
    return releases, deployment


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
    resolver = FrontendCurrentnessResolver(
        db,
        releases,
        repository,
        deployment_frontend=None,
    )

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
    first_manifest = _manifest(source_revision="3" * 40)
    second_manifest = _manifest(source_revision="4" * 40)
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
        deployment_frontend=None,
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
    retention = db.get(FrontendReleaseManifest, manifest.package_revision)
    assert retention is not None
    retention.superseded_until = NOW + timedelta(minutes=5)
    db.flush()
    resolver = FrontendCurrentnessResolver(
        db,
        _Releases(_snapshot(tmp_path, manifest)),
        repository,
        deployment_frontend=None,
    )

    assert resolver.static("console", manifest.package_revision) == manifest
    with pytest.raises(FrontendRevisionChanged):
        resolver.action("console", manifest.package_revision)

    retention = db.get(FrontendReleaseManifest, manifest.package_revision)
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
        deployment_frontend=None,
    )

    operation = manifest.action_operation(
        FrontendActionRequest("refresh", {"limit": 3})
    )
    snapshot = resolver.frontend_action(operation)

    assert snapshot.kind == "frontend_action"
    assert snapshot.package_id == manifest.package_id
    assert snapshot.revision == manifest.source_revision


def test_package_zero_frontend_uses_only_the_deployment_source(
    db: Session,
    tmp_path: Path,
) -> None:
    releases, deployment = _deployment(tmp_path, revision="deployment-one")
    resolver = FrontendCurrentnessResolver(
        db,
        releases,
        _repository(),
        deployment_frontend=deployment,
    )

    resolved = resolver.current("console")

    assert resolved == deployment
    assert resolver.current_for_package(0) == deployment
    assert (
        resolver.static("console", resolved.manifest.package_revision)
        == resolved.manifest
    )
    assert (
        resolver.action("console", resolved.manifest.package_revision)
        == resolved.manifest
    )
    assert (
        db.scalar(text("SELECT count(*) FROM site_ai_frontend_release_manifests"))
        == 0
    )


def test_package_zero_name_collision_with_a_database_registration_fails_closed(
    db: Session,
    tmp_path: Path,
) -> None:
    _package(db)
    database_manifest = _manifest()
    _registration(db, database_manifest)
    releases, deployment = _deployment(tmp_path, revision="deployment-collision")
    resolver = FrontendCurrentnessResolver(
        db,
        releases,
        _repository(),
        deployment_frontend=deployment,
    )

    with pytest.raises(FrontendIntegrityError, match="collides"):
        resolver.current("console")
    with pytest.raises(FrontendIntegrityError, match="collides"):
        resolver.current_for_package(database_manifest.package_id)


def test_package_zero_old_deployment_revision_is_immediately_gone(
    db: Session,
    tmp_path: Path,
) -> None:
    old_releases, old_deployment = _deployment(
        tmp_path,
        revision="deployment-old",
    )
    old_resolver = FrontendCurrentnessResolver(
        db,
        old_releases,
        _repository(),
        deployment_frontend=old_deployment,
    )
    old_revision = old_resolver.current("console").manifest.package_revision
    new_releases, new_deployment = _deployment(
        tmp_path,
        revision="deployment-new",
    )
    new_resolver = FrontendCurrentnessResolver(
        db,
        new_releases,
        _repository(),
        deployment_frontend=new_deployment,
    )

    assert new_resolver.current("console").manifest.package_revision != old_revision
    with pytest.raises(FrontendReleaseGone):
        new_resolver.static("console", old_revision)
