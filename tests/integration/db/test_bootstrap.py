from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event
from time import monotonic, sleep

import pytest
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aichiver.artifact_identity import artifact_content_key
from aichiver.db.bootstrap import (
    bootstrap_database,
    ensure_default_site_ai_package,
    require_empty_artifact,
)
from aichiver.db.models import (
    Artifact,
    ArtifactFile,
    ApexDomain,
    CrawlPlan,
    FrontendRegistration,
    FrontendReleaseManifest,
    FrontendReleaseRetention,
    LlmJob,
    SiteAiPackage,
    UrlBlacklistRule,
)
from aichiver.storage.local_backend import LocalArtifactStorage
from aichiver.storage.shared import store_artifact
from aichiver.site_ai.workflow.state import OP_CREATE, STATE_PUBLISHING
from aichiver.time import PROJECT_EPOCH_UTC


@pytest.fixture
def db(postgres_database_engine: Engine) -> Session:
    with Session(postgres_database_engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture
def artifact_storage(tmp_path) -> LocalArtifactStorage:
    return LocalArtifactStorage(str(tmp_path / "artifacts"))


def test_default_package_seed_is_idempotent(db: Session) -> None:
    first = ensure_default_site_ai_package(db)
    second = ensure_default_site_ai_package(db)
    db.commit()

    assert first is second
    assert (first.id, first.is_active) == (0, True)
    assert db.scalars(select(SiteAiPackage)).all() == [first]


def test_default_package_seed_fails_closed_on_corrupt_zero_row(db: Session) -> None:
    db.add(SiteAiPackage(id=0, is_active=False))
    db.commit()

    with pytest.raises(RuntimeError, match="package 0"):
        ensure_default_site_ai_package(db)

    assert db.get(SiteAiPackage, 0).is_active is False


def test_bootstrap_recreates_default_package_deleted_outside_stale_session(
    postgres_database_engine: Engine,
    artifact_storage: LocalArtifactStorage,
) -> None:
    with Session(
        postgres_database_engine,
        expire_on_commit=False,
    ) as stale_session:
        bootstrap_database(stale_session, storage=artifact_storage)
        cached = stale_session.get(SiteAiPackage, 0)
        assert cached is not None

        with Session(postgres_database_engine) as external_session:
            current = external_session.get(SiteAiPackage, 0)
            assert current is not None
            external_session.delete(current)
            external_session.commit()

        result = bootstrap_database(stale_session, storage=artifact_storage)

        assert result["default_package_id"] == 0

    with Session(postgres_database_engine) as verification_session:
        restored = verification_session.get(SiteAiPackage, 0)
        assert restored is not None
        assert restored.is_active is True


def test_bootstrap_rejects_default_package_inactivated_outside_stale_session(
    postgres_database_engine: Engine,
    artifact_storage: LocalArtifactStorage,
) -> None:
    with Session(
        postgres_database_engine,
        expire_on_commit=False,
    ) as stale_session:
        bootstrap_database(stale_session, storage=artifact_storage)
        cached = stale_session.get(SiteAiPackage, 0)
        assert cached is not None and cached.is_active is True

        with Session(postgres_database_engine) as external_session:
            current = external_session.get(SiteAiPackage, 0)
            assert current is not None
            current.is_active = False
            external_session.commit()

        with pytest.raises(RuntimeError, match="package 0"):
            bootstrap_database(stale_session, storage=artifact_storage)

    with Session(postgres_database_engine) as verification_session:
        current = verification_session.get(SiteAiPackage, 0)
        assert current is not None
        assert current.is_active is False


def test_bootstrap_seeds_required_rows_in_a_fresh_schema(
    postgres_database_engine: Engine,
    artifact_storage: LocalArtifactStorage,
) -> None:
    with Session(postgres_database_engine, expire_on_commit=False) as db:
        result = bootstrap_database(db, storage=artifact_storage)

        assert result == {
            "default_package_id": 0,
            "empty_artifact_file_id": 0,
            "empty_artifact_id": 0,
        }
        assert db.get(SiteAiPackage, 0).is_active is True
        artifact_file = db.get(ArtifactFile, 0)
        empty_artifact = db.get(Artifact, 0)
        assert artifact_file.written_bytes == 1
        assert empty_artifact.content_key.bytes[:5] == b"\0" * 5
        assert empty_artifact.size_bytes == 0
        assert empty_artifact.created_at >= PROJECT_EPOCH_UTC
        assert empty_artifact.storage_path == "artifact-pack://0/0/0"
        assert (
            artifact_storage.root / "packfiles" / "00000000000000000000.pack"
        ).read_bytes() == b"\0"


@pytest.mark.parametrize("precreate_interrupted_file", [False, True])
def test_bootstrap_retry_adopts_durable_file_after_database_rollback(
    postgres_database_engine: Engine,
    artifact_storage: LocalArtifactStorage,
    precreate_interrupted_file: bool,
) -> None:
    packfile = artifact_storage.root / "packfiles" / "00000000000000000000.pack"
    if precreate_interrupted_file:
        packfile.parent.mkdir()
        packfile.touch()

    with Session(postgres_database_engine) as setup_db:
        setup_db.add(SiteAiPackage(id=0, is_active=False))
        setup_db.commit()

    with Session(postgres_database_engine) as failed_db:
        with pytest.raises(RuntimeError, match="package 0"):
            bootstrap_database(failed_db, storage=artifact_storage)

    # File-system durability precedes the database commit.  The deliberately
    # invalid package row fails the same transaction after both sentinel rows
    # have reached PostgreSQL, so rollback leaves only the durable file.
    assert packfile.read_bytes() == b"\0"
    with Session(postgres_database_engine) as inspection_db:
        assert inspection_db.get(ArtifactFile, 0) is None
        assert inspection_db.get(Artifact, 0) is None
        package = inspection_db.get(SiteAiPackage, 0)
        assert package is not None
        package.is_active = True
        inspection_db.commit()

    with Session(postgres_database_engine) as retry_db:
        assert bootstrap_database(retry_db, storage=artifact_storage) == {
            "default_package_id": 0,
            "empty_artifact_file_id": 0,
            "empty_artifact_id": 0,
        }

    assert packfile.read_bytes() == b"\0"
    with Session(postgres_database_engine) as inspection_db:
        assert inspection_db.get(ArtifactFile, 0).written_bytes == 1
        assert inspection_db.get(Artifact, 0).content_key == artifact_content_key(b"")


@pytest.mark.parametrize("existing_row", ["artifact_file", "artifact"])
def test_bootstrap_fails_closed_on_partial_empty_artifact_metadata(
    postgres_database_engine: Engine,
    artifact_storage: LocalArtifactStorage,
    existing_row: str,
) -> None:
    with Session(postgres_database_engine) as setup_db:
        if existing_row == "artifact_file":
            setup_db.add(ArtifactFile(id=0, written_bytes=1))
        else:
            setup_db.add(Artifact(id=0, content_key=artifact_content_key(b"")))
        setup_db.commit()

    with Session(postgres_database_engine) as db:
        with pytest.raises(RuntimeError, match="must contain both id-0 rows"):
            bootstrap_database(db, storage=artifact_storage)

    packfile = artifact_storage.root / "packfiles" / "00000000000000000000.pack"
    assert packfile.exists() is False
    with Session(postgres_database_engine) as inspection_db:
        assert (inspection_db.get(ArtifactFile, 0) is not None) is (
            existing_row == "artifact_file"
        )
        assert (inspection_db.get(Artifact, 0) is not None) is (
            existing_row == "artifact"
        )


def test_concurrent_bootstraps_are_serialized_by_the_artifact_advisory_lock(
    postgres_database_engine: Engine,
    artifact_storage: LocalArtifactStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_initializer_entered = Event()
    release_first_initializer = Event()
    second_worker_started = Event()
    initialize_calls = 0
    original_initialize = artifact_storage.initialize_empty_artifact_packfile

    def controlled_initialize(*, committed_written_bytes: int | None) -> str:
        nonlocal initialize_calls
        initialize_calls += 1
        first_initializer_entered.set()
        if not release_first_initializer.wait(timeout=10):
            raise TimeoutError("test did not release the first bootstrap")
        return original_initialize(
            committed_written_bytes=committed_written_bytes,
        )

    monkeypatch.setattr(
        artifact_storage,
        "initialize_empty_artifact_packfile",
        controlled_initialize,
    )

    def run_bootstrap(*, started: Event | None = None) -> dict[str, int]:
        with Session(postgres_database_engine) as db:
            if started is not None:
                started.set()
            return bootstrap_database(db, storage=artifact_storage)

    first_result = None
    second_result = None
    waiting_lock_seen = False
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run_bootstrap)
        assert first_initializer_entered.wait(timeout=10)
        second = pool.submit(run_bootstrap, started=second_worker_started)
        assert second_worker_started.wait(timeout=10)
        try:
            deadline = monotonic() + 10
            with postgres_database_engine.connect() as inspection_connection:
                while monotonic() < deadline:
                    waiting_lock_count = inspection_connection.scalar(
                        text(
                            "SELECT count(*) FROM pg_catalog.pg_locks "
                            "WHERE locktype = 'advisory' "
                            "AND database = ("
                            "SELECT oid FROM pg_catalog.pg_database "
                            "WHERE datname = current_database()"
                            ") AND granted IS FALSE"
                        )
                    )
                    if int(waiting_lock_count or 0) == 1:
                        waiting_lock_seen = True
                        break
                    sleep(0.01)
        finally:
            release_first_initializer.set()
        first_result = first.result(timeout=10)
        second_result = second.result(timeout=10)

    expected = {
        "default_package_id": 0,
        "empty_artifact_file_id": 0,
        "empty_artifact_id": 0,
    }
    assert waiting_lock_seen is True
    assert initialize_calls == 1
    assert first_result == second_result == expected
    with Session(postgres_database_engine) as inspection_db:
        assert inspection_db.scalar(select(func.count()).select_from(ArtifactFile)) == 1
        assert inspection_db.scalar(select(func.count()).select_from(Artifact)) == 1
        assert (
            inspection_db.scalar(select(func.count()).select_from(SiteAiPackage)) == 1
        )
    assert (
        artifact_storage.root / "packfiles" / "00000000000000000000.pack"
    ).read_bytes() == b"\0"


def test_bootstrap_reuses_file_zero_after_normal_payload_append(
    db: Session,
    artifact_storage: LocalArtifactStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bootstrap_database(db, storage=artifact_storage)

    monkeypatch.setattr(
        "aichiver.storage.shared.build_artifact_storage",
        lambda: artifact_storage,
    )
    stored = store_artifact(db, b"payload", "application/octet-stream")
    db.commit()

    assert (stored.id, stored.file_id, stored.offset) == (1, 0, 1)
    assert db.get(ArtifactFile, 0).written_bytes == 8
    monkeypatch.setattr(
        artifact_storage,
        "initialize_empty_artifact_packfile",
        lambda **_kwargs: pytest.fail(
            "committed bootstrap metadata must use read-only verification"
        ),
    )
    assert bootstrap_database(db, storage=artifact_storage) == {
        "default_package_id": 0,
        "empty_artifact_file_id": 0,
        "empty_artifact_id": 0,
    }
    assert (
        artifact_storage.root / "packfiles" / "00000000000000000000.pack"
    ).read_bytes() == b"\0payload"


def test_empty_artifact_lookup_never_enters_the_storage_write_path(
    db: Session,
    artifact_storage: LocalArtifactStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bootstrap_database(db, storage=artifact_storage)
    monkeypatch.setattr(
        "aichiver.storage.shared.build_artifact_storage",
        lambda: pytest.fail("empty content must reuse Artifact 0"),
    )

    empty_artifact = store_artifact(db, b"", "application/octet-stream")

    assert empty_artifact.id == 0
    assert empty_artifact.storage_path == "artifact-pack://0/0/0"


@pytest.mark.parametrize(
    ("damage", "expected_error"),
    [
        ("missing", "missing"),
        ("truncated", "shorter than committed metadata"),
        ("wrong_first_byte", "invalid contents"),
    ],
)
def test_bootstrap_does_not_repair_damaged_committed_file_zero(
    postgres_database_engine: Engine,
    artifact_storage: LocalArtifactStorage,
    damage: str,
    expected_error: str,
) -> None:
    with Session(postgres_database_engine) as db:
        bootstrap_database(db, storage=artifact_storage)
    packfile = artifact_storage.root / "packfiles" / "00000000000000000000.pack"
    if damage == "missing":
        packfile.unlink()
        damaged_bytes = None
    elif damage == "truncated":
        packfile.write_bytes(b"")
        damaged_bytes = b""
    else:
        packfile.write_bytes(b"x")
        damaged_bytes = b"x"

    with Session(postgres_database_engine) as failed_db:
        with pytest.raises(RuntimeError, match=expected_error):
            bootstrap_database(failed_db, storage=artifact_storage)

    if damaged_bytes is None:
        assert packfile.exists() is False
    else:
        assert packfile.read_bytes() == damaged_bytes
    with Session(postgres_database_engine) as inspection_db:
        artifact_file = inspection_db.get(ArtifactFile, 0)
        artifact = inspection_db.get(Artifact, 0)
        assert artifact_file is not None and artifact_file.written_bytes == 1
        assert artifact is not None
        assert artifact.content_key == artifact_content_key(b"")


def test_empty_artifact_readiness_bypasses_a_stale_identity_map(
    postgres_database_engine: Engine,
    artifact_storage: LocalArtifactStorage,
) -> None:
    with Session(
        postgres_database_engine,
        expire_on_commit=False,
    ) as stale_session:
        bootstrap_database(stale_session, storage=artifact_storage)
        cached = stale_session.get(Artifact, 0)
        assert cached is not None

        with Session(postgres_database_engine) as external_session:
            current = external_session.get(Artifact, 0)
            assert current is not None
            external_session.delete(current)
            external_session.commit()

        assert cached in stale_session
        with pytest.raises(RuntimeError, match="has not been completed"):
            require_empty_artifact(stale_session, storage=artifact_storage)


@pytest.mark.parametrize(
    ("damage", "expected_error"),
    [
        ("deleted_file_row", "has not been completed"),
        ("wrong_content_key", "canonical empty-content identity"),
        ("zero_written_bytes", "written_bytes >= 1"),
    ],
)
def test_empty_artifact_readiness_rejects_external_metadata_tampering(
    postgres_database_engine: Engine,
    artifact_storage: LocalArtifactStorage,
    damage: str,
    expected_error: str,
) -> None:
    canonical_content_key = artifact_content_key(b"")
    damaged_content_key = artifact_content_key(b"not empty")
    packfile = artifact_storage.root / "packfiles" / "00000000000000000000.pack"

    with Session(
        postgres_database_engine,
        expire_on_commit=False,
    ) as stale_session:
        bootstrap_database(stale_session, storage=artifact_storage)
        cached_file = stale_session.get(ArtifactFile, 0)
        cached_artifact = stale_session.get(Artifact, 0)
        assert cached_file is not None and cached_file.written_bytes == 1
        assert (
            cached_artifact is not None
            and cached_artifact.content_key == canonical_content_key
        )

        with Session(postgres_database_engine) as external_session:
            current_file = external_session.get(ArtifactFile, 0)
            current_artifact = external_session.get(Artifact, 0)
            assert current_file is not None and current_artifact is not None
            if damage == "deleted_file_row":
                external_session.delete(current_file)
            elif damage == "wrong_content_key":
                current_artifact.content_key = damaged_content_key
            else:
                current_file.written_bytes = 0
            external_session.commit()

        # The long-lived session still holds the formerly valid objects.
        # require_empty_artifact must bypass them and read current DB truth.
        assert cached_file.written_bytes == 1
        assert cached_artifact.content_key == canonical_content_key
        with pytest.raises(RuntimeError, match=expected_error):
            require_empty_artifact(stale_session, storage=artifact_storage)

    assert packfile.read_bytes() == b"\0"
    with Session(postgres_database_engine) as verification_session:
        current_file = verification_session.get(ArtifactFile, 0)
        current_artifact = verification_session.get(Artifact, 0)
        assert current_artifact is not None
        if damage == "deleted_file_row":
            assert current_file is None
            assert current_artifact.content_key == canonical_content_key
        elif damage == "wrong_content_key":
            assert current_file is not None and current_file.written_bytes == 1
            assert current_artifact.content_key == damaged_content_key
        else:
            assert current_file is not None and current_file.written_bytes == 0
            assert current_artifact.content_key == canonical_content_key


def test_deleted_package_ids_are_not_reused(db: Session) -> None:
    ensure_default_site_ai_package(db)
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


def test_apex_defaults_to_zero_and_restricts_deleting_its_package(db: Session) -> None:
    default_package = ensure_default_site_ai_package(db)
    apex = ApexDomain(apex_hostname="example.com")
    db.add(apex)
    db.commit()

    assert apex.site_ai_package_id == 0
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is False

    db.delete(default_package)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    assert db.get(SiteAiPackage, 0) is not None


def test_package_owned_plan_identity_and_job_claim_epoch_are_database_backed(
    db: Session,
) -> None:
    ensure_default_site_ai_package(db)
    owner = SiteAiPackage(is_active=True)
    first_apex = ApexDomain(apex_hostname="example.com")
    second_apex = ApexDomain(apex_hostname="example.net")
    db.add_all([owner, first_apex, second_apex])
    db.flush()
    now = datetime.now(UTC)
    db.add_all(
        [
            CrawlPlan(
                site_ai_package_id=owner.id,
                apex_domain_id=first_apex.id,
                task_name="incremental",
                interval_seconds=60,
                next_run_at=now,
            ),
            CrawlPlan(
                site_ai_package_id=owner.id,
                apex_domain_id=second_apex.id,
                task_name="incremental",
                interval_seconds=60,
                next_run_at=now,
            ),
            CrawlPlan(
                site_ai_package_id=owner.id,
                apex_domain_id=None,
                task_name="package-wide",
                interval_seconds=300,
                next_run_at=now,
            ),
        ]
    )
    job = LlmJob(
        apex_domain_id=first_apex.id,
        operation="create",
        state="generating",
    )
    db.add(job)
    db.commit()

    assert job.claim_epoch == 0
    package_wide = db.scalar(
        select(CrawlPlan).where(CrawlPlan.task_name == "package-wide")
    )
    assert package_wide is not None
    assert package_wide.enabled is True
    assert package_wide.schedule_version == 0
    assert package_wide.last_settlement_token is None

    db.add(
        CrawlPlan(
            site_ai_package_id=owner.id,
            apex_domain_id=None,
            task_name="package-wide",
            interval_seconds=300,
            next_run_at=now,
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_postgres_rejects_publishing_job_without_activation_journal(
    db: Session,
) -> None:
    ensure_default_site_ai_package(db)
    target = SiteAiPackage(is_active=False)
    apex = ApexDomain(apex_hostname="missing-activation-journal.example")
    db.add_all([target, apex])
    db.flush()
    apex.pending_site_ai_package_id = target.id
    apex.site_ai_package_waiting = True
    db.add(
        LlmJob(
            apex_domain_id=apex.id,
            target_package_id=target.id,
            operation=OP_CREATE,
            state=STATE_PUBLISHING,
            candidate_digest="a" * 64,
            claim_epoch=1,
            activation_expected_current_package_id=None,
        )
    )

    with pytest.raises(IntegrityError) as caught:
        db.commit()

    assert (
        caught.value.orig.diag.constraint_name == "ck_llm_jobs_activation_journal_shape"
    )
    db.rollback()


def test_package_delete_cascades_plans_and_frontend_release_facts(
    db: Session,
) -> None:
    ensure_default_site_ai_package(db)
    owner = SiteAiPackage(is_active=True)
    apex = ApexDomain(apex_hostname="cascade.example")
    blacklist_rule = UrlBlacklistRule(kind="host", pattern="blocked.example")
    db.add_all([owner, apex, blacklist_rule])
    db.flush()

    revision = "r" * 43
    plan = CrawlPlan(
        site_ai_package_id=owner.id,
        apex_domain_id=apex.id,
        task_name="refresh",
        interval_seconds=60,
        next_run_at=datetime.now(UTC),
    )
    registration = FrontendRegistration(
        package_id=owner.id,
        registered_name="cascade-ui",
        static_root="frontend/dist",
    )
    manifest = FrontendReleaseManifest(
        package_id=owner.id,
        package_revision=revision,
        source_commit_oid="a" * 40,
        source_digest="b" * 64,
        registered_name="cascade-ui",
        static_root="frontend/dist",
        materialized_digest="c" * 64,
    )
    retention = FrontendReleaseRetention(
        package_revision=revision,
        superseded_until=datetime.now(UTC),
    )
    db.add_all([plan, registration, manifest, retention])
    db.commit()

    owner_id = owner.id
    plan_id = plan.id
    rule_id = blacklist_rule.id
    db.delete(owner)
    db.commit()

    assert db.get(SiteAiPackage, owner_id) is None
    assert (
        db.scalar(
            select(func.count()).select_from(CrawlPlan).where(CrawlPlan.id == plan_id)
        )
        == 0
    )
    assert (
        db.scalar(
            select(func.count())
            .select_from(FrontendRegistration)
            .where(FrontendRegistration.package_id == owner_id)
        )
        == 0
    )
    assert (
        db.scalar(
            select(func.count())
            .select_from(FrontendReleaseManifest)
            .where(FrontendReleaseManifest.package_revision == revision)
        )
        == 0
    )
    assert (
        db.scalar(
            select(func.count())
            .select_from(FrontendReleaseRetention)
            .where(FrontendReleaseRetention.package_revision == revision)
        )
        == 0
    )
    assert (
        db.scalar(
            select(func.count())
            .select_from(UrlBlacklistRule)
            .where(UrlBlacklistRule.id == rule_id)
        )
        == 1
    )
