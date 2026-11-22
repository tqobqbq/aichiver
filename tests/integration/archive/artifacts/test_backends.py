from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

import aichiver.archive.artifacts.local_backend as local_backend
import aichiver.artifact_identity as artifact_identity
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.artifact_locator import pack_artifact_id, unpack_artifact_id
from aichiver.db.bootstrap import bootstrap_database
from aichiver.db.models import Artifact, ArtifactFile


@pytest.fixture
def factory(postgres_database_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=postgres_database_engine, future=True)


@pytest.fixture
def syncs(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Path]]:
    """Record packfile and directory syncs instead of waiting for the disk."""

    observed: dict[str, list[Path]] = {"files": [], "directories": []}
    monkeypatch.setattr(
        local_backend.os, "fsync",
        lambda descriptor: observed["files"].append(Path(os.readlink(f"/proc/self/fd/{descriptor}"))),
    )
    monkeypatch.setattr(local_backend, "fsync_directory", lambda path: observed["directories"].append(Path(path)))
    return observed


def _storage(tmp_path: Path, capacity: int = 1024) -> LocalArtifactStorage:
    return LocalArtifactStorage(tmp_path / "storage", packfile_max_bytes=capacity)


def test_appends_and_reads_packfile_bytes(tmp_path, factory) -> None:
    storage = _storage(tmp_path)

    with factory() as db:
        first = storage.put_bytes(b"alpha", db=db)
        second = storage.put_bytes(b"beta", db=db)
        db.commit()

    assert (first, second) == (pack_artifact_id(1, 0), pack_artifact_id(1, 5))
    assert storage.get_bytes(first, 5) == b"alpha"
    assert storage.get_bytes(second, 4) == b"beta"


def test_allocator_refreshes_a_stale_identity_map_after_an_external_append(
    tmp_path, postgres_database_engine: Engine,
) -> None:
    storage = _storage(tmp_path)
    stale_factory = sessionmaker(bind=postgres_database_engine, autoflush=False, expire_on_commit=False)

    with stale_factory() as stale:
        bootstrap_database(stale, storage=storage)
        cached = stale.get(ArtifactFile, 0)
        with stale_factory() as external:
            first = storage.put_bytes(b"alpha", db=external)
            external.commit()
        assert cached.written_bytes == 1
        second = storage.put_bytes(b"beta", db=stale)
        third = storage.put_bytes(b"gamma", db=stale)
        stale.commit()

    assert (first, second, third) == (pack_artifact_id(0, 1), pack_artifact_id(0, 6), pack_artifact_id(0, 10))
    assert storage.path(0).read_bytes() == b"\0alphabetagamma"


def test_each_dirty_packfile_is_synced_once_at_root_commit(tmp_path, factory, syncs) -> None:
    first_storage, second_storage = _storage(tmp_path), _storage(tmp_path)

    with factory() as db:
        first = first_storage.put_bytes(b"alpha", db=db)
        second = second_storage.put_bytes(b"beta", db=db)
        savepoint = db.begin_nested()
        first_storage.put_bytes(b"gamma", db=db)
        savepoint.commit()
        assert syncs == {"files": [], "directories": []}
        db.commit()
        db.commit()  # a later no-write commit syncs nothing

    packfile = first_storage.path(1)
    assert unpack_artifact_id(first)[0] == unpack_artifact_id(second)[0] == 1
    assert syncs == {"files": [packfile], "directories": [packfile.parent]}


def test_rollback_leaves_an_unsynced_orphan_and_the_next_file_gets_a_new_id(tmp_path, factory, syncs) -> None:
    storage = _storage(tmp_path)

    with factory() as db:
        orphan = storage.put_bytes(b"rollback orphan", db=db)
        db.rollback()
        assert db.query(ArtifactFile).count() == 0
        adopted = storage.put_bytes(b"committed", db=db)
        db.commit()

    assert (unpack_artifact_id(orphan)[0], unpack_artifact_id(adopted)[0]) == (1, 2)
    assert storage.path(1).read_bytes() == b"rollback orphan"
    assert syncs == {"files": [storage.path(2)], "directories": [storage.packfiles]}


def test_nested_rollback_keeps_the_parents_pending_sync(tmp_path, factory, syncs) -> None:
    storage = _storage(tmp_path)

    with factory() as db:
        storage.put_bytes(b"parent", db=db)
        db.begin_nested().rollback()
        db.commit()

    assert syncs["files"] == [storage.path(1)]


@pytest.mark.parametrize("failure", ["files", "directories"])
def test_sync_failure_prevents_commit_and_leaves_no_rows(tmp_path, factory, monkeypatch, failure) -> None:
    storage = _storage(tmp_path)

    def fail(*_args: object) -> None:
        raise OSError("sync failed")

    monkeypatch.setattr(*((local_backend.os, "fsync") if failure == "files" else (local_backend, "fsync_directory")), fail)
    with factory() as db:
        store_artifact(db, b"must not commit", storage=storage)
        with pytest.raises(OSError, match="sync failed"):
            db.commit()
        db.rollback()

        assert db.query(ArtifactFile).count() == 0
        assert db.query(Artifact).count() == 0


def test_content_addressed_reuse_writes_the_payload_once(tmp_path, factory) -> None:
    storage = _storage(tmp_path)

    with factory() as db:
        first = store_artifact(db, b"same payload", storage=storage)
        second = store_artifact(db, b"same payload", storage=storage)
        db.commit()

        assert first.id == second.id
        assert db.query(Artifact).count() == 1
        assert db.query(ArtifactFile).one().written_bytes == len(b"same payload")
    assert storage.packfile_sizes() == {1: len(b"same payload")}


def test_concurrent_managed_allocations_write_one_artifact(tmp_path, factory) -> None:
    storage = _storage(tmp_path)
    payload = b"shared concurrent payload"
    barrier = Barrier(2)

    def store():
        with factory() as db:
            barrier.wait(timeout=5)
            identity = store_artifact(db, payload, storage=storage).id
            db.commit()
            return identity

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(store) for _ in range(2)]
        identities = [future.result(timeout=10) for future in futures]

    assert identities[0] == identities[1]
    with factory() as db:
        assert db.query(Artifact).count() == 1
        assert db.query(ArtifactFile).one().written_bytes == len(payload)
    assert storage.get_bytes(identities[0], len(payload)) == payload


def test_unmanaged_content_insert_conflict_propagates(tmp_path, factory, monkeypatch) -> None:
    storage = _storage(tmp_path)
    payload = b"concurrent direct SQL insertion"
    content_key = artifact_identity.artifact_content_key(payload)
    put_bytes = storage.put_bytes

    def competing_insert(data, *, db):
        # Interleave an unmanaged writer after the managed writer's locked lookup.
        with factory() as external:
            identity = put_bytes(data, db=external)
            external.execute(Artifact.__table__.insert().values(id=identity, content_key=content_key))
            external.commit()
        return put_bytes(data, db=db)

    monkeypatch.setattr(storage, "put_bytes", competing_insert)
    with factory() as db:
        with pytest.raises(IntegrityError):
            store_artifact(db, payload, storage=storage)
        db.rollback()
        retained = db.query(Artifact).one()
        assert retained.content_key == content_key
        assert db.query(ArtifactFile).one().written_bytes == len(payload)
        assert storage.get_bytes(retained.id, len(payload)) == payload


def test_committed_reuse_does_not_wait_for_the_content_allocation_lock(tmp_path, factory) -> None:
    storage = _storage(tmp_path)
    payload = b"immutable shared artifact"
    lock_key = artifact_identity.artifact_advisory_lock_key(artifact_identity.artifact_content_key(payload))
    with factory.begin() as db:
        artifact_id = store_artifact(db, payload, storage=storage).id

    with factory() as allocating, factory() as reusing:
        allocating.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key})
        reusing.execute(text("SET LOCAL lock_timeout = '250ms'"))

        assert store_artifact(reusing, payload, storage=storage).id == artifact_id
        reusing.commit()


def test_empty_artifact_reserves_byte_zero_before_the_following_payload(tmp_path, factory) -> None:
    storage = _storage(tmp_path)
    payload = b"bytes after the empty artifact"

    with factory() as db:
        bootstrap_database(db, storage=storage)
        empty = store_artifact(db, b"", storage=storage)
        nonempty = store_artifact(db, payload, storage=storage)
        db.commit()

        assert (empty.id, nonempty.id) == (0, pack_artifact_id(0, 1))
        assert db.query(ArtifactFile).one().written_bytes == 1 + len(payload)
    assert storage.path(0).read_bytes() == b"\0" + payload


def test_a_content_key_hit_reuses_the_identity_without_reading_the_packfile(tmp_path, factory) -> None:
    storage = _storage(tmp_path)

    with factory() as db:
        artifact = store_artifact(db, b"trusted payload", storage=storage)
        db.commit()
        storage.path(artifact.file_id).unlink()

        assert store_artifact(db, b"trusted payload", storage=storage).id == artifact.id
        assert db.query(Artifact).count() == 1


def test_a_content_key_collision_is_treated_as_the_same_identity(tmp_path, factory, monkeypatch) -> None:
    storage = _storage(tmp_path)
    monkeypatch.setattr(artifact_identity.xxhash, "xxh3_128_digest", lambda _data: b"\xff" * 16)

    with factory() as db:
        artifact = store_artifact(db, b"alpha", storage=storage)
        db.commit()

        assert store_artifact(db, b"bravo", storage=storage).id == artifact.id
        assert storage.get_bytes(artifact.id, 5) == b"alpha"


def test_packfiles_roll_over_without_scanning_older_space(tmp_path, factory) -> None:
    storage = _storage(tmp_path, capacity=8)

    with factory() as db:
        ids = [storage.put_bytes(data, db=db) for data in (b"12345", b"6789", b"x", b"12345678", b"y", b"larger-than-8")]
        db.commit()

    assert ids == [
        pack_artifact_id(1, 0), pack_artifact_id(2, 0), pack_artifact_id(2, 4),
        pack_artifact_id(3, 0), pack_artifact_id(4, 0), pack_artifact_id(5, 0),
    ]
    assert storage.get_bytes(ids[-1], 13) == b"larger-than-8"
