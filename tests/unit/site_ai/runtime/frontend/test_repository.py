from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pathlib import Path

import pytest

from sqlalchemy.orm import Session

from aichiver.db.models import FrontendReleaseRetention, SiteAiPackage

from aichiver.site_ai.extensions.frontend import (
    FrontendRegistrationIdentity,
    frontend_revision_token,
)

from aichiver.site_ai.runtime.frontend import (
    FrontendIntegrityError,
    FrontendManifest,
    FrontendReleaseRepository,
    RetentionState,
)

NOW = datetime(2026, 8, 17, 12, 0, tzinfo=UTC)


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


def _repository() -> FrontendReleaseRepository:
    return FrontendReleaseRepository(clock=lambda _session: NOW)


def test_repository_accepts_only_exact_immutable_manifest_readback(db: Session) -> None:
    _package(db)
    repository = _repository()
    manifest = _manifest()

    assert repository.store_manifest(db, manifest) == manifest
    assert repository.store_manifest(db, manifest) == manifest

    collision = _manifest(materialized_digest="e" * 64)
    assert collision.package_revision == manifest.package_revision
    with pytest.raises(FrontendIntegrityError, match="collision"):
        repository.store_manifest(db, collision)


def test_publish_moves_retention_and_same_token_reactivation_clears_it(
    db: Session,
) -> None:
    _package(db)
    repository = _repository()
    predecessor = _manifest(source_digest="1" * 64)
    target = _manifest(source_digest="2" * 64)
    repository.store_manifest(db, predecessor)

    repository.publish(
        db,
        target,
        predecessor_revision=predecessor.package_revision,
        superseded_until=NOW + timedelta(hours=1),
    )
    db.flush()

    previous = repository.locate(db, predecessor.package_revision)
    current = repository.locate(db, target.package_revision)
    assert previous is not None and previous.retention is RetentionState.RETAINED
    assert current is not None and current.retention is RetentionState.UNRETAINED

    repository.publish(
        db,
        predecessor,
        predecessor_revision=predecessor.package_revision,
        superseded_until=NOW + timedelta(hours=2),
    )
    db.flush()
    reactivated = repository.locate(db, predecessor.package_revision)
    assert reactivated is not None
    assert reactivated.retention is RetentionState.UNRETAINED


def test_expiry_prunes_database_reachability_without_touching_bytes(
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
            superseded_until=NOW - timedelta(seconds=1),
        )
    )
    browser_tree = tmp_path / manifest.package_revision
    browser_tree.mkdir()
    (browser_tree / "index.html").write_text("still here", encoding="utf-8")

    assert repository.prune_expired(db, now=NOW) == 1
    db.flush()
    assert repository.locate(db, manifest.package_revision) is None
    assert (browser_tree / "index.html").read_text(encoding="utf-8") == "still here"
