from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from threading import Barrier, BrokenBarrierError
from unittest.mock import MagicMock

import pytest
import xxhash
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import webarchiver.storage.local_backend as local_backend
import webarchiver.storage.shared as shared_storage
from webarchiver.db.models import Artifact, ArtifactFile
from webarchiver.db.model_base import TrialAwareSession
from webarchiver.storage.local_backend import LocalArtifactStorage, packfile_storage_key, parse_packfile_storage_key


def _session_factory(*, session_class=None):
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    ArtifactFile.__table__.create(engine)
    Artifact.__table__.create(engine)
    kwargs = {"class_": session_class} if session_class is not None else {}
    return sessionmaker(bind=engine, future=True, **kwargs)


@pytest.mark.parametrize("broken", [False, True])
def test_local_artifact_storage_rejects_symlink_storage_root(
    tmp_path,
    broken,
) -> None:
    target = tmp_path / ("missing" if broken else "outside")
    if not broken:
        target.mkdir()
    root = tmp_path / "storage"
    root.symlink_to(target, target_is_directory=True)

    with pytest.raises(RuntimeError, match="symlink or non-directory"):
        LocalArtifactStorage(str(root))


@pytest.mark.parametrize("broken", [False, True])
def test_local_artifact_storage_rejects_symlink_packfile_directory(
    tmp_path,
    broken,
) -> None:
    root = tmp_path / "storage"
    root.mkdir()
    target = tmp_path / ("missing" if broken else "outside")
    if not broken:
        target.mkdir()
    (root / "packfiles").symlink_to(target, target_is_directory=True)

    with pytest.raises(RuntimeError, match="symlink or non-directory"):
        LocalArtifactStorage(str(root))


@pytest.mark.parametrize("broken", [False, True])
def test_local_artifact_storage_rejects_canonical_packfile_symlink(
    tmp_path,
    broken,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path / "storage"))
    pack_root = storage.root / "packfiles"
    pack_root.mkdir()
    target = tmp_path / ("missing.pack" if broken else "outside.pack")
    if not broken:
        target.write_bytes(b"outside")
    (pack_root / "00000000000000000001.pack").symlink_to(target)
    factory = _session_factory()

    with factory() as db:
        with pytest.raises(RuntimeError, match="symlink or non-regular"):
            storage.put_bytes(b"must-not-escape", db=db)
        db.rollback()

    if not broken:
        assert target.read_bytes() == b"outside"


def test_local_artifact_storage_rejects_fifo_packfile_without_blocking(
    tmp_path,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path / "storage"))
    pack_root = storage.root / "packfiles"
    pack_root.mkdir()
    os.mkfifo(pack_root / "00000000000000000001.pack")
    factory = _session_factory()

    with factory() as db:
        with pytest.raises(RuntimeError, match="not a regular file"):
            storage.put_bytes(b"must-not-block", db=db)
        db.rollback()


def test_local_artifact_storage_appends_and_reads_packfile_bytes(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()

    with factory() as db:
        first = storage.put_bytes(b"alpha", db=db, content_hash="a" * 32)
        second = storage.put_bytes(b"beta", db=db, content_hash="b" * 32)
        db.commit()

    assert first.storage_key == "artifact-pack://1/0/5"
    assert second.storage_key == "artifact-pack://1/5/4"
    assert storage.get_bytes(first.storage_key) == b"alpha"
    assert storage.get_bytes(second.storage_key) == b"beta"


def test_local_artifact_storage_reads_only_the_requested_artifact_prefix(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()

    with factory() as db:
        first = storage.put_bytes(b"alpha", db=db)
        second = storage.put_bytes(b"beta", db=db)
        db.commit()

    assert storage.get_bytes_prefix(first.storage_key, 3) == b"alp"
    assert storage.get_bytes_prefix(first.storage_key, 100) == b"alpha"
    assert storage.get_bytes_prefix(second.storage_key, 2) == b"be"
    assert storage.get_bytes_prefix(second.storage_key, 0) == b""

    with pytest.raises(ValueError, match="non-negative"):
        storage.get_bytes_prefix(first.storage_key, -1)


def test_local_artifact_storage_matches_bytes_across_chunks_and_fails_on_tail_damage(
    tmp_path,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=4 * 1024 * 1024)
    factory = _session_factory()
    payload = b"a" * (local_backend._ARTIFACT_COMPARE_CHUNK_BYTES + 17)

    with factory() as db:
        stored = storage.put_bytes(payload, db=db)
        db.commit()

    assert storage.matches_bytes(stored.storage_key, payload) is True
    assert storage.matches_content_identity(
        stored.storage_key,
        size_bytes=len(payload),
        content_hash=xxhash.xxh3_128_hexdigest(payload),
    ) is True
    packfile = Path(storage.list_keys()[0])
    with packfile.open("r+b") as handle:
        handle.seek(int(stored.offset) + len(payload) - 1)
        handle.write(b"b")
    assert storage.matches_bytes(stored.storage_key, payload) is False
    assert storage.matches_content_identity(
        stored.storage_key,
        size_bytes=len(payload),
        content_hash=xxhash.xxh3_128_hexdigest(payload),
    ) is False
    with packfile.open("r+b") as handle:
        handle.truncate(int(stored.offset) + len(payload) - 1)
    assert storage.matches_bytes(stored.storage_key, payload) is False


def test_local_artifact_storage_refuses_missing_nonempty_packfile(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()

    with factory() as db:
        db.add(ArtifactFile(written_bytes=5))
        db.commit()

        with pytest.raises(
            FileNotFoundError,
            match="missing for a non-empty metadata row",
        ):
            storage.put_bytes(b"must-not-create-a-sparse-pack", db=db)
        db.rollback()

        assert db.query(ArtifactFile).one().written_bytes == 5
        assert storage.list_keys() == []


def test_local_artifact_storage_refuses_append_after_physical_truncation(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()

    with factory() as db:
        db.add(ArtifactFile(written_bytes=5))
        db.commit()
        packfile = tmp_path / "packfiles" / "00000000000000000001.pack"
        packfile.parent.mkdir(parents=True, exist_ok=True)
        packfile.write_bytes(b"abc")

        with pytest.raises(
            RuntimeError,
            match="shorter than its committed written_bytes",
        ):
            storage.put_bytes(b"must-not-mask-corruption", db=db)
        db.rollback()

        assert db.query(ArtifactFile).one().written_bytes == 5
        assert packfile.read_bytes() == b"abc"


def test_local_artifact_storage_fsyncs_each_dirty_pack_once_per_commit_across_instances(
    tmp_path,
    monkeypatch,
) -> None:
    root = tmp_path / "storage"
    first_storage = LocalArtifactStorage(str(root), packfile_max_bytes=1024)
    second_storage = LocalArtifactStorage(str(root), packfile_max_bytes=1024)
    factory = _session_factory()
    synced_packfiles: list[tuple[Path, int]] = []
    synced_directories: list[Path] = []
    monkeypatch.setattr(
        local_backend,
        "_fsync_packfile",
        lambda pending: synced_packfiles.append(
            (pending.path, pending.required_end)
        ),
    )
    monkeypatch.setattr(
        local_backend,
        "_fsync_directory",
        lambda directory: synced_directories.append(directory.path),
    )

    with factory() as db:
        first = first_storage.put_bytes(b"alpha", db=db)
        second = second_storage.put_bytes(b"beta", db=db)
        assert synced_packfiles == []
        assert synced_directories == []
        db.commit()

    packfile = (root / "packfiles" / "00000000000000000001.pack").resolve()
    assert first.file_id == second.file_id == 1
    assert synced_packfiles == [(packfile, len(b"alpha") + len(b"beta"))]
    assert synced_directories == [packfile.parent, root.resolve()]


def test_local_artifact_storage_durably_creates_storage_root_chain(
    tmp_path,
    monkeypatch,
) -> None:
    synced_directories: list[Path] = []
    monkeypatch.setattr(
        local_backend,
        "_fsync_directory",
        lambda directory: synced_directories.append(directory.path),
    )
    root = tmp_path / "new-parent" / "storage"

    LocalArtifactStorage(str(root), packfile_max_bytes=1024)

    assert synced_directories == [
        tmp_path,
        root.parent,
        root,
    ]


def test_local_artifact_storage_syncs_parent_when_adopting_rollback_orphan(
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    synced_packfiles: list[Path] = []
    synced_directories: list[Path] = []
    monkeypatch.setattr(
        local_backend,
        "_fsync_packfile",
        lambda pending: synced_packfiles.append(pending.path),
    )
    monkeypatch.setattr(
        local_backend,
        "_fsync_directory",
        lambda directory: synced_directories.append(directory.path),
    )

    with factory() as db:
        rolled_back = storage.put_bytes(b"rollback orphan", db=db)
        db.rollback()
        adopted = storage.put_bytes(b"committed", db=db)
        db.commit()

    packfile = Path(storage.list_keys()[0]).resolve()
    assert rolled_back.file_id == adopted.file_id == 1
    assert synced_packfiles == [packfile]
    assert synced_directories == [packfile.parent, tmp_path.resolve()]
    assert storage.get_bytes(adopted.storage_key) == b"committed"


def test_local_artifact_storage_syncs_parent_when_existing_empty_row_adopts_orphan(
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    synced_directories: list[Path] = []
    monkeypatch.setattr(
        local_backend,
        "_fsync_packfile",
        lambda _pending: None,
    )
    monkeypatch.setattr(
        local_backend,
        "_fsync_directory",
        lambda directory: synced_directories.append(directory.path),
    )

    with factory() as db:
        db.add(ArtifactFile(written_bytes=0))
        db.commit()
        storage.put_bytes(b"rollback orphan", db=db)
        db.rollback()
        adopted = storage.put_bytes(b"committed", db=db)
        db.commit()

    packfile = Path(storage.list_keys()[0]).resolve()
    assert synced_directories == [packfile.parent, tmp_path.resolve()]
    assert storage.get_bytes(adopted.storage_key) == b"committed"


def test_local_artifact_storage_range_delete_is_fail_closed(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    with factory() as db:
        stored = storage.put_bytes(b"must survive", db=db)
        db.commit()

    with pytest.raises(NotImplementedError, match="cannot delete its whole packfile"):
        storage.delete_key(stored.storage_key)

    assert storage.get_bytes(stored.storage_key) == b"must survive"


def test_local_artifact_storage_waits_for_root_commit_before_syncing_savepoint(
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    synced_packfiles: list[Path] = []
    monkeypatch.setattr(
        local_backend,
        "_fsync_packfile",
        lambda pending: synced_packfiles.append(pending.path),
    )
    monkeypatch.setattr(local_backend, "_fsync_directory", lambda _path: None)

    with factory() as db:
        savepoint = db.begin_nested()
        storage.put_bytes(b"alpha", db=db)
        savepoint.commit()
        assert synced_packfiles == []
        db.commit()

    assert len(synced_packfiles) == 1


def test_local_artifact_storage_session_commit_syncs_with_active_savepoint(
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    synced_packfiles: list[Path] = []
    monkeypatch.setattr(
        local_backend,
        "_fsync_packfile",
        lambda pending: synced_packfiles.append(pending.path),
    )
    monkeypatch.setattr(local_backend, "_fsync_directory", lambda _path: None)

    with factory() as db:
        db.begin_nested()
        storage.put_bytes(b"alpha", db=db)
        db.commit()

    assert len(synced_packfiles) == 1


def test_local_artifact_storage_nested_rollback_keeps_parent_dirty_pack_pending(
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    synced_packfiles: list[Path] = []
    monkeypatch.setattr(
        local_backend,
        "_fsync_packfile",
        lambda pending: synced_packfiles.append(pending.path),
    )
    monkeypatch.setattr(local_backend, "_fsync_directory", lambda _path: None)

    with factory() as db:
        storage.put_bytes(b"parent", db=db)
        savepoint = db.begin_nested()
        savepoint.rollback()
        assert synced_packfiles == []
        db.commit()

    assert len(synced_packfiles) == 1


def test_local_artifact_storage_session_events_apply_to_trial_aware_sessions(
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory(session_class=TrialAwareSession)
    synced_packfiles: list[Path] = []
    monkeypatch.setattr(
        local_backend,
        "_fsync_packfile",
        lambda pending: synced_packfiles.append(pending.path),
    )
    monkeypatch.setattr(local_backend, "_fsync_directory", lambda _path: None)

    with factory() as db:
        storage.put_bytes(b"trial", db=db)
        db.commit()

    assert len(synced_packfiles) == 1


def test_local_artifact_storage_rollback_leaves_unsynced_physical_orphan_and_clears_pending_state(
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    synced_packfiles: list[Path] = []
    synced_directories: list[Path] = []
    monkeypatch.setattr(
        local_backend,
        "_fsync_packfile",
        lambda pending: synced_packfiles.append(pending.path),
    )
    monkeypatch.setattr(
        local_backend,
        "_fsync_directory",
        lambda directory: synced_directories.append(directory.path),
    )

    with factory() as db:
        storage.put_bytes(b"orphan", db=db)
        [packfile] = storage.list_keys()
        db.rollback()

        assert Path(packfile).read_bytes() == b"orphan"
        assert db.query(ArtifactFile).count() == 0
        db.commit()  # a later no-write transaction must not sync the orphan

    assert synced_packfiles == []
    assert synced_directories == []


def test_local_artifact_storage_no_write_commit_does_not_sync(tmp_path, monkeypatch) -> None:
    LocalArtifactStorage(str(tmp_path))
    factory = _session_factory()
    synced: list[Path] = []
    monkeypatch.setattr(
        local_backend,
        "_fsync_packfile",
        lambda pending: synced.append(pending.path),
    )
    monkeypatch.setattr(
        local_backend,
        "_fsync_directory",
        lambda directory: synced.append(directory.path),
    )

    with factory() as db:
        db.commit()

    assert synced == []


@pytest.mark.parametrize("failure_target", ["packfile", "directory"])
def test_local_artifact_storage_sync_failure_prevents_commit_and_leaves_no_database_rows(
    tmp_path,
    monkeypatch,
    failure_target,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)

    def fail_sync(*_args: object) -> None:
        raise OSError(f"{failure_target} sync failed")

    if failure_target == "packfile":
        monkeypatch.setattr(local_backend, "_fsync_packfile", fail_sync)
    else:
        monkeypatch.setattr(local_backend, "_fsync_directory", fail_sync)

    with factory() as db:
        shared_storage.store_artifact(db, b"must not commit", "application/octet-stream")
        with pytest.raises(OSError, match=f"{failure_target} sync failed"):
            db.commit()
        db.rollback()

        assert db.query(ArtifactFile).count() == 0
        assert db.query(Artifact).count() == 0

    assert storage.list_keys()  # physical rollback orphan is explicitly allowed


def test_local_artifact_storage_truncation_before_commit_blocks_database_metadata(
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    payload = b"must be complete before metadata commits"

    with factory() as db:
        shared_storage.store_artifact(db, payload, "application/octet-stream")
        packfile = Path(storage.list_keys()[0])
        packfile.write_bytes(payload[:-1])

        with pytest.raises(
            RuntimeError,
            match="shorter than the pending database range",
        ):
            db.commit()
        db.rollback()

        assert db.query(ArtifactFile).count() == 0
        assert db.query(Artifact).count() == 0


def test_local_artifact_storage_inode_replacement_before_commit_blocks_metadata(
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    payload = b"identity-bound-payload"

    with factory() as db:
        shared_storage.store_artifact(
            db,
            payload,
            "application/octet-stream",
        )
        packfile = Path(storage.list_keys()[0])
        original_inode = packfile.stat().st_ino
        packfile.unlink()
        packfile.write_bytes(b"x" * len(payload))
        assert packfile.stat().st_ino != original_inode

        with pytest.raises(RuntimeError, match="identity changed before commit"):
            db.commit()
        db.rollback()

        assert db.query(ArtifactFile).count() == 0
        assert db.query(Artifact).count() == 0


def test_local_artifact_storage_rejects_a_short_write_before_staging_metadata(
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    monkeypatch.setattr(local_backend.os, "pwrite", lambda *_args: 0)
    with factory() as db:
        with pytest.raises(OSError, match="write was incomplete"):
            storage.put_bytes(b"short write", db=db)
        db.rollback()
        assert db.query(ArtifactFile).count() == 0


def test_content_addressed_artifact_reuse_keeps_one_size_hash_row_and_one_pack_write(
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    synced_packfiles: list[Path] = []
    monkeypatch.setattr(
        local_backend,
        "_fsync_packfile",
        lambda pending: synced_packfiles.append(pending.path),
    )
    monkeypatch.setattr(local_backend, "_fsync_directory", lambda _path: None)

    with factory() as db:
        first = shared_storage.store_artifact(db, b"same payload", "text/plain")
        monkeypatch.setattr(
            storage,
            "get_bytes",
            lambda _key: pytest.fail("local exact reuse should use chunked comparison"),
        )
        second = shared_storage.store_artifact(db, b"same payload", "application/octet-stream")
        db.commit()

        assert first.id == second.id
        assert db.query(Artifact).count() == 1
        assert db.query(ArtifactFile).one().written_bytes == len(b"same payload")

    assert len(storage.list_keys()) == 1
    assert Path(storage.list_keys()[0]).read_bytes() == b"same payload"
    assert len(synced_packfiles) == 1


@pytest.mark.parametrize("damage", ["missing", "truncated", "same_length_wrong"])
def test_active_artifact_reuse_fails_closed_when_pack_range_is_untrusted(
    tmp_path,
    monkeypatch,
    damage,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    payload = b"trusted payload"

    with factory() as db:
        artifact = shared_storage.store_artifact(
            db,
            payload,
            "application/octet-stream",
        )
        db.commit()
        artifact_id = int(artifact.id)
        original_location = (
            int(artifact.file_id),
            int(artifact.offset),
            int(artifact.size_bytes),
            str(artifact.content_hash),
        )
        packfile = Path(storage.list_keys()[0])
        if damage == "missing":
            packfile.unlink()
        elif damage == "truncated":
            packfile.write_bytes(payload[:-1])
        else:
            packfile.write_bytes(b"x" * len(payload))

        with pytest.raises(shared_storage.ArtifactReuseIntegrityError):
            shared_storage.store_artifact(
                db,
                payload,
                "application/octet-stream",
            )
        db.rollback()

        persisted = db.get(Artifact, artifact_id)
        assert persisted is not None
        assert (
            persisted.file_id,
            persisted.offset,
            persisted.size_bytes,
            persisted.content_hash,
        ) == original_location
        assert db.query(Artifact).count() == 1


def test_active_artifact_reuse_rejects_exact_size_hash_collision(
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(
        shared_storage.xxhash,
        "xxh3_128_hexdigest",
        lambda _data: "f" * 32,
    )

    with factory() as db:
        artifact = shared_storage.store_artifact(db, b"alpha", "text/plain")
        db.commit()
        artifact_id = int(artifact.id)
        original_location = artifact.storage_path

        with pytest.raises(
            shared_storage.ArtifactReuseIntegrityError,
            match="do not match",
        ):
            shared_storage.store_artifact(db, b"bravo", "text/plain")
        db.rollback()

        persisted = db.get(Artifact, artifact_id)
        assert persisted is not None
        assert persisted.storage_path == original_location
        assert storage.get_bytes(original_location) == b"alpha"
        assert db.query(Artifact).count() == 1


def test_local_artifact_storage_creates_new_packfile_when_append_would_exceed_limit(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=8)
    factory = _session_factory()

    with factory() as db:
        first = storage.put_bytes(b"12345", db=db)
        second = storage.put_bytes(b"6789", db=db)
        third = storage.put_bytes(b"x", db=db)
        db.commit()

    assert first.storage_key == "artifact-pack://1/0/5"
    assert second.storage_key == "artifact-pack://2/0/4"
    assert third.storage_key == "artifact-pack://1/5/1"
    assert storage.get_bytes(second.storage_key) == b"6789"


def test_local_artifact_storage_allows_single_payload_to_exceed_packfile_limit(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=4)
    factory = _session_factory()

    with factory() as db:
        stored = storage.put_bytes(b"larger", db=db)
        followup = storage.put_bytes(b"ok", db=db)
        db.commit()

    assert stored.storage_key == "artifact-pack://1/0/6"
    assert followup.storage_key == "artifact-pack://2/0/2"
    assert storage.get_bytes(stored.storage_key) == b"larger"


def test_local_artifact_storage_lists_packfiles_with_cursor(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1)
    factory = _session_factory()

    with factory() as db:
        storage.put_bytes(b"a", db=db)
        storage.put_bytes(b"b", db=db)
        storage.put_bytes(b"c", db=db)
        db.commit()

    first = storage.list_keys_page(limit=2)
    second = storage.list_keys_page(limit=2, cursor=first["next_cursor"])

    assert first["has_more"] is True
    assert len(first["keys"]) == 2
    assert second["has_more"] is False
    assert len(second["keys"]) == 1


def test_packfile_storage_key_parser_round_trips() -> None:
    key = packfile_storage_key(file_id=12, offset=34, size_bytes=56)
    parsed = parse_packfile_storage_key(key)

    assert key == "artifact-pack://12/34/56"
    assert parsed.file_id == 12
    assert parsed.offset == 34
    assert parsed.size_bytes == 56


def test_local_artifact_storage_serializes_sqlite_offset_allocation_across_sessions(
    tmp_path: Path,
    monkeypatch,
) -> None:
    database_path = tmp_path / "artifacts.sqlite"
    engine = create_engine(
        f"sqlite+pysqlite:///{database_path}",
        future=True,
        connect_args={"timeout": 5},
    )
    ArtifactFile.__table__.create(engine)
    factory = sessionmaker(bind=engine, future=True)
    storage = LocalArtifactStorage(str(tmp_path / "storage"), packfile_max_bytes=1024)

    with factory() as db:
        db.add(ArtifactFile(written_bytes=0))
        db.commit()

    writers_ready = Barrier(2)
    claims_ready = Barrier(2)
    original_claim = storage._claim_writable_file

    def delayed_claim(db, *, size_bytes: int):
        row = original_claim(db, size_bytes=size_bytes)
        try:
            claims_ready.wait(timeout=0.5)
        except BrokenBarrierError:
            pass
        return row

    monkeypatch.setattr(storage, "_claim_writable_file", delayed_claim)

    def write(payload: bytes) -> str:
        writers_ready.wait()
        with factory() as db:
            stored = storage.put_bytes(payload, db=db)
            db.commit()
            return stored.storage_key

    payloads = (b"alpha", b"beta")
    with ThreadPoolExecutor(max_workers=2) as executor:
        keys = tuple(executor.map(write, payloads))

    assert len(set(keys)) == 2
    assert sorted(storage.get_bytes(key) for key in keys) == sorted(payloads)
    with factory() as db:
        assert db.execute(select(ArtifactFile.written_bytes)).scalar_one() == sum(map(len, payloads))
    engine.dispose()


def test_local_artifact_storage_does_not_replace_postgresql_row_locking(tmp_path: Path) -> None:
    storage = LocalArtifactStorage(str(tmp_path))
    db = MagicMock()
    db.get_bind.return_value.dialect.name = "postgresql"

    storage._lock_sqlite_packfile_allocator(db)

    db.execute.assert_not_called()


def test_local_artifact_storage_backend_capability_profile_describes_packfiles(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=99)

    profile = storage.backend_capability_profile()

    assert profile["backend"] == "local-packfile"
    assert profile["content_addressed_put"]["hash_algorithm"] == "xxh3-128"
    assert profile["packfile"] == {
        "max_bytes": 99,
        "single_writer_per_file": True,
        "storage_key_format": "artifact-pack://{file_id}/{offset}/{size_bytes}",
    }
