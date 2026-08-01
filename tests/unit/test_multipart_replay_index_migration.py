from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
import xxhash
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event
from sqlalchemy.orm import Session

import webarchiver.storage.shared as shared_storage
from webarchiver.db import models
from webarchiver.request_identity import normalize_request_identity
from webarchiver.settings import get_settings


def _migration():
    return importlib.import_module(
        "migrations.versions.0105_remove_replay_index_normalize_multipart"
    )


def _operations(connection) -> Operations:
    return Operations(MigrationContext.configure(connection))


class _ArtifactStorage:
    def __init__(self) -> None:
        self.payloads: dict[str, bytes] = {}
        self.writes: list[bytes] = []

    def put_bytes(self, data: bytes, *, db, content_hash, content_type):
        _ = db, content_hash, content_type
        self.writes.append(data)
        offset = 10_000 + len(self.writes) * 1_000
        self.payloads[f"artifact-pack://1/{offset}/{len(data)}"] = data
        return SimpleNamespace(file_id=1, offset=offset)

    def get_bytes(self, key: str) -> bytes:
        return self.payloads[key]


def _seed_multipart_capture(
    db: Session,
    storage: _ArtifactStorage,
    *,
    capture_id: int,
    boundary: str,
    artifact_offset: int,
    valid: bool = True,
) -> tuple[int, int]:
    content_type = f"multipart/form-data; boundary={boundary}"
    content_type_row = models.ContentTypeCode(name=content_type)
    db.add(content_type_row)
    db.flush()
    body = (
        b"--"
        + boundary.encode("ascii")
        + b'\r\nContent-Disposition: form-data; name="x"\r\n\r\nvalue\r\n'
        + (b"--" + boundary.encode("ascii") + b"--\r\n" if valid else b"")
    )
    artifact = models.Artifact(
        file_id=1,
        offset=artifact_offset,
        size_bytes=len(body),
        content_hash=xxhash.xxh3_128_hexdigest(body),
        is_deleted=False,
    )
    db.add(artifact)
    db.flush()
    storage.payloads[artifact.storage_path] = body
    request_body = models.RequestBody(
        artifact_id=artifact.id,
        request_content_type_code=content_type_row.id,
    )
    post_url = models.PostUrl(
        full_domain_id=1,
        scheme_code=1,
        path="/submit",
        original_url="https://example.com/submit",
        request_content_type_code=content_type_row.id,
        is_deleted=False,
    )
    db.add_all([request_body, post_url])
    db.flush()
    db.add(
        models.PostCapture(
            id=capture_id,
            url_id=post_url.id,
            script_id=1,
            request_body_id=request_body.id,
            response_artifact_id=None,
            is_deleted=False,
        )
    )
    db.flush()
    return int(request_body.id), int(post_url.id)


@pytest.fixture
def migration_db(monkeypatch):
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)

    @event.listens_for(engine, "connect")
    def _foreign_keys(connection, _record) -> None:
        connection.execute("PRAGMA foreign_keys=ON")

    models.Base.metadata.create_all(engine)
    replay_table = sa.Table(
        "replay_urlkey_capture_index",
        sa.MetaData(),
        sa.Column("id", sa.Integer, primary_key=True),
    )
    replay_table.create(engine)
    storage = _ArtifactStorage()
    migration = _migration()
    monkeypatch.setattr(migration, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    with Session(engine) as db:
        db.add_all(
            [
                models.ArtifactFile(id=1, written_bytes=0),
                models.ApexDomain(id=1, apex_hostname="example.com", is_deleted=False),
                models.SchemeCode(id=1, name="https"),
                models.CrawlerScript(id=1, script_path="scripts/domain/example.py"),
            ]
        )
        db.flush()
        db.add(
            models.FullDomain(
                id=1,
                apex_domain_id=1,
                subdomain=None,
                is_deleted=False,
            )
        )
        db.commit()
    yield engine, storage, migration
    engine.dispose()


def test_upgrade_merges_historical_multipart_facts_and_drops_replay_projection(
    migration_db,
    monkeypatch,
) -> None:
    engine, storage, migration = migration_db
    with Session(engine) as db:
        first_body_id, first_url_id = _seed_multipart_capture(
            db,
            storage,
            capture_id=1,
            boundary="BrowserBoundaryOne",
            artifact_offset=100,
        )
        second_body_id, second_url_id = _seed_multipart_capture(
            db,
            storage,
            capture_id=2,
            boundary="BrowserBoundaryTwo",
            artifact_offset=1_000,
        )
        db.commit()

    with engine.begin() as connection:
        monkeypatch.setattr(migration, "op", _operations(connection))
        migration.upgrade()

    inspector = sa.inspect(engine)
    assert "replay_urlkey_capture_index" not in inspector.get_table_names()
    with Session(engine) as db:
        captures = db.query(models.PostCapture).order_by(models.PostCapture.id).all()
        assert captures[0].request_body_id == captures[1].request_body_id
        assert captures[0].url_id == captures[1].url_id

        normalized_body = db.get(models.RequestBody, captures[0].request_body_id)
        normalized_url = db.get(models.PostUrl, captures[0].url_id)
        normalized_type = db.get(
            models.ContentTypeCode,
            normalized_body.request_content_type_code,
        )
        assert normalized_type.name == "multipart/form-data"
        assert normalized_url.request_content_type_code == normalized_type.id
        assert normalized_url.is_deleted is False
        assert db.get(models.RequestBody, first_body_id) is None
        assert db.get(models.RequestBody, second_body_id) is None
        assert db.get(models.PostUrl, first_url_id).is_deleted is True
        assert db.get(models.PostUrl, second_url_id).is_deleted is True

        artifact = db.get(models.Artifact, normalized_body.artifact_id)
        expected = normalize_request_identity(
            "multipart/form-data; boundary=BrowserBoundaryOne",
            (
                b'--BrowserBoundaryOne\r\nContent-Disposition: form-data; name="x"'
                b"\r\n\r\nvalue\r\n--BrowserBoundaryOne--\r\n"
            ),
            fixed_boundary=get_settings().multipart_boundary,
        )
        assert storage.get_bytes(artifact.storage_path) == expected.body
        assert storage.writes == [expected.body]


def test_upgrade_reports_malformed_multipart_without_partial_rewrite(
    migration_db,
    monkeypatch,
) -> None:
    engine, storage, migration = migration_db
    with Session(engine) as db:
        old_body_id, old_url_id = _seed_multipart_capture(
            db,
            storage,
            capture_id=7,
            boundary="IncompleteBoundary",
            artifact_offset=400,
            valid=False,
        )
        db.commit()

    with engine.begin() as connection:
        monkeypatch.setattr(migration, "op", _operations(connection))
        with pytest.warns(RuntimeWarning, match="malformed historical multipart"):
            migration.upgrade()

    assert "replay_urlkey_capture_index" not in sa.inspect(engine).get_table_names()
    with Session(engine) as db:
        capture = db.get(models.PostCapture, 7)
        assert capture.request_body_id == old_body_id
        assert capture.url_id == old_url_id
        assert db.get(models.RequestBody, old_body_id) is not None
        assert db.get(models.PostUrl, old_url_id).is_deleted is False


def test_upgrade_is_idempotent_when_replay_table_is_already_absent(
    migration_db,
    monkeypatch,
) -> None:
    engine, _storage, migration = migration_db
    with engine.begin() as connection:
        operations = _operations(connection)
        monkeypatch.setattr(migration, "op", operations)
        migration.upgrade()
        migration.upgrade()

    assert "replay_urlkey_capture_index" not in sa.inspect(engine).get_table_names()


def test_upgrade_failure_rolls_back_relational_rewrite_after_pack_append(
    migration_db,
    monkeypatch,
) -> None:
    engine, storage, migration = migration_db
    with Session(engine) as db:
        old_body_id, old_url_id = _seed_multipart_capture(
            db,
            storage,
            capture_id=9,
            boundary="RollbackBoundary",
            artifact_offset=900,
        )
        db.commit()

    with pytest.raises(RuntimeError, match="forced replay table drop failure"):
        with engine.begin() as connection:
            operations = _operations(connection)
            monkeypatch.setattr(migration, "op", operations)
            monkeypatch.setattr(
                operations,
                "drop_table",
                lambda *_args, **_kwargs: (_ for _ in ()).throw(
                    RuntimeError("forced replay table drop failure")
                ),
            )
            migration.upgrade()

    assert "replay_urlkey_capture_index" in sa.inspect(engine).get_table_names()
    with Session(engine) as db:
        capture = db.get(models.PostCapture, 9)
        assert capture.request_body_id == old_body_id
        assert capture.url_id == old_url_id
        assert db.get(models.RequestBody, old_body_id) is not None
        assert db.get(models.PostUrl, old_url_id).is_deleted is False
        assert (
            db.query(models.ContentTypeCode)
            .filter(models.ContentTypeCode.name == "multipart/form-data")
            .one_or_none()
            is None
        )

    # Artifact packs are append-only and live outside the database transaction.
    # The normalized bytes remain physically present but no Artifact row points
    # at them, so ordinary orphan-tail maintenance can reclaim them later.
    assert len(storage.writes) == 1
