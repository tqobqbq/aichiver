from __future__ import annotations

from datetime import UTC, datetime, timedelta

from threading import Event, Thread

import pytest

from sqlalchemy.orm import Session

from aichiver.db.models import FrontendReleaseRetention, SiteAiPackage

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


def test_prune_rechecks_retention_after_concurrent_reactivation(
    postgres_session_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = _repository()
    manifest = _manifest()
    with postgres_session_factory.begin() as setup:
        _package(setup)
        repository.store_manifest(setup, manifest)
        setup.add(
            FrontendReleaseRetention(
                package_revision=manifest.package_revision,
                superseded_until=NOW - timedelta(seconds=1),
            )
        )

    pruning_session = postgres_session_factory()
    reached_package_lock = Event()
    allow_package_lock = Event()
    failures: list[BaseException] = []
    pruned: list[int] = []
    original_lock = FrontendReleaseRepository._lock_package

    def synchronized_lock(
        session: Session,
        package_id: int,
        *,
        required: bool = True,
    ) -> bool:
        if session is pruning_session:
            reached_package_lock.set()
            if not allow_package_lock.wait(timeout=5):
                raise TimeoutError("concurrent reactivation did not finish")
        return original_lock(session, package_id, required=required)

    monkeypatch.setattr(
        FrontendReleaseRepository,
        "_lock_package",
        staticmethod(synchronized_lock),
    )

    def prune() -> None:
        try:
            pruned.append(repository.prune_expired(pruning_session, now=NOW))
            pruning_session.commit()
        except BaseException as exc:
            failures.append(exc)
            pruning_session.rollback()
        finally:
            pruning_session.close()

    thread = Thread(target=prune)
    thread.start()
    assert reached_package_lock.wait(timeout=5)
    try:
        with postgres_session_factory.begin() as activation:
            repository.publish(
                activation,
                manifest,
                predecessor_revision=manifest.package_revision,
                superseded_until=NOW + timedelta(hours=1),
            )
    finally:
        allow_package_lock.set()
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert failures == []
    assert pruned == [0]
    with postgres_session_factory() as verify:
        located = repository.locate(verify, manifest.package_revision)
        assert located is not None
        assert located.retention is RetentionState.UNRETAINED


def test_frontend_repository_uses_real_postgres_constraints_and_cascade(
    postgres_session: Session,
) -> None:
    package_id = 701
    postgres_session.add(SiteAiPackage(id=package_id, is_active=True))
    postgres_session.flush()
    repository = FrontendReleaseRepository()
    predecessor = _manifest(package_id=package_id, source_digest="7" * 64)
    target = _manifest(package_id=package_id, source_digest="8" * 64)
    repository.store_manifest(postgres_session, predecessor)
    repository.publish(
        postgres_session,
        target,
        predecessor_revision=predecessor.package_revision,
        superseded_until=datetime.now(UTC) + timedelta(hours=1),
    )
    postgres_session.commit()

    previous = repository.locate(postgres_session, predecessor.package_revision)
    current = repository.locate(postgres_session, target.package_revision)
    assert previous is not None and previous.retention is RetentionState.RETAINED
    assert current is not None and current.retention is RetentionState.UNRETAINED

    owner = postgres_session.get(SiteAiPackage, package_id)
    assert owner is not None
    postgres_session.delete(owner)
    postgres_session.commit()
    assert repository.locate(postgres_session, predecessor.package_revision) is None
    assert repository.locate(postgres_session, target.package_revision) is None
