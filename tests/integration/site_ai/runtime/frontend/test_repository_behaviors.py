from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from aichiver.db.models import FrontendReleaseManifest, SiteAiPackage

from aichiver.site_ai.extensions.frontend import (
    FrontendRegistrationIdentity,
    frontend_revision_token,
)

from aichiver.site_ai.runtime.frontend import (
    FrontendManifest,
    FrontendReleaseRepository,
    RetentionState,
)

NOW = datetime(2026, 8, 17, 12, 0, tzinfo=UTC)
pytestmark = pytest.mark.integration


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


def _repository() -> FrontendReleaseRepository:
    return FrontendReleaseRepository(clock=lambda _session: NOW)


def test_repository_idempotently_reads_back_immutable_manifest(db: Session) -> None:
    _package(db)
    repository = _repository()
    manifest = _manifest()

    assert repository.store_manifest(db, manifest) == manifest
    assert repository.store_manifest(db, manifest) == manifest


def test_repository_never_projects_package_zero_registration(db: Session) -> None:
    db.add(
        SiteAiPackage(
            id=0,
            is_active=True,
            current_commit_oid=None,
            frontend_registered_name="builtin",
            frontend_static_root="browser",
        )
    )
    db.flush()
    repository = _repository()

    assert repository.registration_by_name(db, "builtin") is None
    assert repository.registration_for_package(db, 0) is None


def test_publish_moves_retention_and_same_token_reactivation_clears_it(
    db: Session,
) -> None:
    _package(db)
    repository = _repository()
    predecessor = _manifest(source_revision="1" * 40)
    target = _manifest(source_revision="2" * 40)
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
    row = db.get(FrontendReleaseManifest, manifest.package_revision)
    assert row is not None
    row.superseded_until = NOW - timedelta(seconds=1)
    browser_tree = tmp_path / manifest.package_revision
    browser_tree.mkdir()
    (browser_tree / "index.html").write_text("still here", encoding="utf-8")

    assert repository.prune_expired(db, now=NOW) == 1
    db.flush()
    assert repository.locate(db, manifest.package_revision) is None
    assert (browser_tree / "index.html").read_text(encoding="utf-8") == "still here"


def test_cache_reachability_projects_only_surviving_manifests(db: Session) -> None:
    _package(db)
    repository = _repository()
    current = _manifest(source_revision="1" * 40)
    expired = _manifest(source_revision="2" * 40)
    repository.store_manifest(db, current)
    repository.store_manifest(db, expired)
    expired_row = db.get(FrontendReleaseManifest, expired.package_revision)
    assert expired_row is not None
    expired_row.superseded_until = NOW - timedelta(seconds=1)
    db.flush()

    assert repository.cache_reachability(db) == {
        current.package_id: frozenset(
            {current.package_revision, expired.package_revision}
        )
    }

    assert repository.prune_expired(db, now=NOW) == 1
    db.flush()
    assert repository.cache_reachability(db) == {
        current.package_id: frozenset({current.package_revision})
    }
