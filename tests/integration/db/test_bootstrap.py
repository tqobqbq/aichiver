
from tests.helpers.authoring import job_with_conversation
from tests.helpers.routing import route, state
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.artifact_identity import artifact_content_key
from aichiver.authoring.execution_policy import ExecutionPolicyRepository, default_execution_policy
from aichiver.authoring.policy import AuthoringPolicy, AuthoringPolicyRepository
from aichiver.config import Settings
from aichiver.db.bootstrap import bootstrap_complete, bootstrap_database
from aichiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    CrawlPlan,
    AuthoringWorkflow,
    LlmExecutionPolicy,
    SiteAiAuthoringPolicy,
    SiteAiPackage,
)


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
    assert (state(db.get(SiteAiPackage, 0)) == "ready") is True
    assert AuthoringPolicyRepository().read(db) == AuthoringPolicy(
        success_weight=5, failure_weight=1, thresholds=(50, 200, 500), global_notes_auto=True,
    )
    assert db.get(ArtifactFile, 0).written_bytes == 1
    assert db.get(Artifact, 0).content_key == artifact_content_key(b"")
    assert storage.path(0).read_bytes() == b"\0"
    assert [_count(db, model) for model in (SiteAiPackage, SiteAiAuthoringPolicy, ArtifactFile, Artifact)] == [1] * 4


@pytest.mark.parametrize("adapter,effort", [("codex", "max"), ("codex", "ultra"), ("claude", "ultra")])
def test_bootstrap_persists_a_validated_execution_policy(db, storage, monkeypatch, adapter, effort):
    settings = Settings(
        _env_file=None, site_ai_llm_adapter=adapter, site_ai_llm_model="configured-model", site_ai_llm_effort=effort,
    )
    monkeypatch.setattr("aichiver.config.get_settings", lambda: settings)
    bootstrap_database(db, storage=storage)
    db.expire_all()
    assert ExecutionPolicyRepository().read(db) == default_execution_policy(
        settings.site_ai_llm, settings.site_ai_turn_timeout_seconds,
    )


@pytest.mark.parametrize("adapter", ["codex", "claude"])
@pytest.mark.parametrize("model,effort", [(" ", "high"), ("model", "invalid")])
def test_invalid_bootstrap_policy_is_rejected_before_policy_insert(db, storage, monkeypatch, adapter, model, effort):
    settings = Settings(
        _env_file=None, site_ai_llm_adapter=adapter, site_ai_llm_model=model, site_ai_llm_effort=effort,
    )
    monkeypatch.setattr("aichiver.config.get_settings", lambda: settings)
    with pytest.raises(ValueError):
        bootstrap_database(db, storage=storage)
    assert db.get(LlmExecutionPolicy, 1) is None
    db.rollback()
    assert _count(db, LlmExecutionPolicy) == 0


def test_bootstrap_restores_missing_rows_without_replacing_existing_ones(
    db: Session, storage: LocalArtifactStorage,
) -> None:
    bootstrap_database(db, storage=storage)
    db.delete(db.get(SiteAiAuthoringPolicy, 1))
    db.get(SiteAiPackage, 0).runtime_paused = True
    db.commit()

    bootstrap_database(db, storage=storage)
    db.expire_all()

    assert AuthoringPolicyRepository().read(db).thresholds == (50, 200, 500)
    assert (state(db.get(SiteAiPackage, 0)) == "ready") is False
    customized = AuthoringPolicyRepository().update(
        db, success_weight=9, failure_weight=2, thresholds=(), global_notes_auto=False,
    )
    db.commit()
    bootstrap_database(db, storage=storage)
    assert AuthoringPolicyRepository().read(db) == customized


def test_cli_bootstrap_creates_the_schema_on_an_empty_database_and_is_repeatable(
    postgres_engine: Engine, storage: LocalArtifactStorage, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.orm import sessionmaker

    from aichiver.cli.offline_commands import _bootstrap

    monkeypatch.setattr("aichiver.db.session.SessionLocal", sessionmaker(postgres_engine))
    monkeypatch.setattr("aichiver.archive.artifacts.factory.build_artifact_storage", lambda: storage)
    with postgres_engine.connect() as connection:
        for _ in range(2):  # the second run finds the schema and only re-seeds
            assert _bootstrap(connection)["default_package_id"] == 0
    with Session(postgres_engine) as session:
        assert bootstrap_complete(session, storage=storage) is True
        assert _count(session, SiteAiPackage) == 1


def test_bootstrap_does_not_consume_or_rewind_generated_ids(db: Session, tmp_path) -> None:
    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1)
    bootstrap_database(db, storage=storage)
    bootstrap_database(db, storage=storage)

    for expected_id in (1, 2):
        package = SiteAiPackage()
        db.add(package)
        artifact = store_artifact(db, bytes([expected_id]), storage=storage)
        db.commit()

        assert package.id == expected_id
        assert artifact.file_id == expected_id
        assert storage.get_bytes(artifact.id, artifact.size_bytes) == bytes([expected_id])
        bootstrap_database(db, storage=storage)

    assert _count(db, SiteAiPackage) == 3
    assert _count(db, ArtifactFile) == 3


def test_bootstrap_can_retry_after_its_first_transaction_rolls_back(
    db: Session, storage: LocalArtifactStorage,
) -> None:
    with patch.object(db, "commit", side_effect=RuntimeError("interrupted bootstrap")):
        with pytest.raises(RuntimeError, match="interrupted bootstrap"):
            bootstrap_database(db, storage=storage)
    db.rollback()

    bootstrap_database(db, storage=storage)

    assert bootstrap_complete(db, storage=storage) is True
    assert db.get(SiteAiPackage, 0) is not None
    package = SiteAiPackage()
    file = ArtifactFile(written_bytes=0)
    db.add_all([package, file])
    db.flush()
    assert package.id == file.id == 1


@pytest.mark.parametrize("model", [ArtifactFile, SiteAiPackage])
def test_bootstrap_restores_row_zero_without_touching_generated_ids(
    db: Session, storage: LocalArtifactStorage, model: type,
) -> None:
    bootstrap_database(db, storage=storage)
    db.delete(db.get(model, 0))
    values = {"written_bytes": 0} if model is ArtifactFile else {}
    first = model(**values)
    db.add(first)
    db.commit()
    assert first.id == 1

    bootstrap_database(db, storage=storage)
    db.expire_all()
    assert db.get(model, 0) is not None

    second = model(**values)
    db.add(second)
    db.flush()
    assert second.id == 2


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


def test_deleted_package_ids_are_not_reused(db: Session, storage: LocalArtifactStorage) -> None:
    bootstrap_database(db, storage=storage)
    first = SiteAiPackage()
    db.add(first)
    db.commit()
    assert first.id == 1

    db.delete(first)
    db.commit()
    second = SiteAiPackage()
    db.add(second)
    db.commit()

    assert second.id == 2


def test_apex_defaults_to_package_zero(db: Session, storage: LocalArtifactStorage) -> None:
    bootstrap_database(db, storage=storage)
    apex = ApexDomain(apex_hostname="example.com")
    db.add(apex)
    db.commit()

    assert apex.id == 0
    assert apex.site_ai_package_id == 0
    assert route(apex).pending_package_id is None
    assert route(apex).binding_pending is False


def test_plan_and_job_defaults_are_database_backed(db: Session, storage: LocalArtifactStorage) -> None:
    bootstrap_database(db, storage=storage)
    owner = SiteAiPackage(current_commit_oid="a" * 40)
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
    job = job_with_conversation(db, apex_domain_id=apex.id, target_package_id=owner.id, operation="create", state="generating")
    db.add_all([plan, job])
    db.commit()
    db.expire_all()

    assert job.id == 0
    assert job.claim_epoch == 0
    assert plan.id == 0
    assert plan.enabled is True
    assert plan.schedule_version == 0
