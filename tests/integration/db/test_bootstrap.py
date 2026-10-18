from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.artifact_identity import artifact_content_key
from aichiver.authoring.policy import AuthoringPolicy, AuthoringPolicyRepository
from aichiver.db.bootstrap import bootstrap_complete, bootstrap_database
from aichiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    CrawlPlan,
    LlmJob,
    SiteAiAuthoringPolicy,
    SiteAiPackage,
)
from aichiver.integer_limits import SIGNED_INT32_MIN


@pytest.fixture
def db(postgres_database_engine: Engine) -> Session:
    with Session(postgres_database_engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture
def storage(tmp_path) -> LocalArtifactStorage:
    return LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)


def _count(db: Session, model: type) -> int:
    return db.scalar(select(func.count()).select_from(model))


def test_bootstrap_seeds_required_rows_once(db: Session, storage: LocalArtifactStorage) -> None:
    assert bootstrap_complete(db, storage=storage) is False

    for _ in range(2):
        assert bootstrap_database(db, storage=storage) == {
            "default_package_id": 0,
            "empty_artifact_file_id": 0,
            "empty_artifact_id": 0,
        }

    assert bootstrap_complete(db, storage=storage) is True
    assert db.get(SiteAiPackage, 0).is_active is True
    assert AuthoringPolicyRepository().read(db) == AuthoringPolicy(
        success_weight=5, failure_weight=1, thresholds=(50, 200, 500), global_notes_auto=True,
    )
    assert db.get(ArtifactFile, 0).written_bytes == 1
    assert db.get(Artifact, 0).content_key == artifact_content_key(b"")
    assert storage.path(0).read_bytes() == b"\0"
    assert [_count(db, model) for model in (SiteAiPackage, SiteAiAuthoringPolicy, ArtifactFile, Artifact)] == [1] * 4


def test_bootstrap_restores_missing_rows_without_replacing_existing_ones(
    db: Session, storage: LocalArtifactStorage,
) -> None:
    bootstrap_database(db, storage=storage)
    db.delete(db.get(SiteAiAuthoringPolicy, 1))
    db.get(SiteAiPackage, 0).is_active = False
    db.commit()

    bootstrap_database(db, storage=storage)
    db.expire_all()

    assert AuthoringPolicyRepository().read(db).thresholds == (50, 200, 500)
    assert db.get(SiteAiPackage, 0).is_active is False
    customized = AuthoringPolicyRepository().update(
        db, success_weight=9, failure_weight=2, thresholds=(), global_notes_auto=False,
    )
    db.commit()
    bootstrap_database(db, storage=storage)
    assert AuthoringPolicyRepository().read(db) == customized


def test_bootstrap_keeps_payloads_appended_to_file_zero(db: Session, storage: LocalArtifactStorage) -> None:
    bootstrap_database(db, storage=storage)

    stored = store_artifact(db, b"payload", storage=storage)
    db.commit()
    bootstrap_database(db, storage=storage)

    assert stored.id == 1
    assert store_artifact(db, b"", storage=storage).id == 0
    assert db.get(ArtifactFile, 0).written_bytes == 8
    assert storage.path(0).read_bytes() == b"\0payload"


def test_bootstrap_is_incomplete_without_its_packfile(db: Session, storage: LocalArtifactStorage) -> None:
    bootstrap_database(db, storage=storage)
    storage.path(0).unlink()

    assert bootstrap_complete(db, storage=storage) is False


def test_deleted_package_ids_are_not_reused(db: Session) -> None:
    first = SiteAiPackage()
    db.add(first)
    db.commit()
    assert first.id == SIGNED_INT32_MIN

    db.delete(first)
    db.commit()
    second = SiteAiPackage()
    db.add(second)
    db.commit()

    assert second.id == SIGNED_INT32_MIN + 1


def test_apex_defaults_to_package_zero(db: Session, storage: LocalArtifactStorage) -> None:
    bootstrap_database(db, storage=storage)
    apex = ApexDomain(apex_hostname="example.com")
    db.add(apex)
    db.commit()

    assert apex.id == SIGNED_INT32_MIN
    assert apex.site_ai_package_id == 0
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is False


def test_plan_and_job_defaults_are_database_backed(db: Session, storage: LocalArtifactStorage) -> None:
    bootstrap_database(db, storage=storage)
    owner = SiteAiPackage(is_active=True, current_commit_oid="a" * 40)
    apex = ApexDomain(apex_hostname="example.com")
    db.add_all([owner, apex])
    db.flush()
    plan = CrawlPlan(
        site_ai_package_id=owner.id,
        apex_domain_id=None,
        task_name="package-wide",
        interval_seconds=300,
        next_run_at=datetime.now(UTC),
    )
    job = LlmJob(apex_domain_id=apex.id, operation="create", state="generating")
    db.add_all([plan, job])
    db.commit()
    db.expire_all()

    assert job.claim_epoch == 0
    assert plan.enabled is True
    assert plan.schedule_version == 0
