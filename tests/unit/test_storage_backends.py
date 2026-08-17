from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

import webarchiver.artifact_identity as artifact_identity
import webarchiver.storage.local_backend as local_backend
import webarchiver.storage.shared as shared_storage
from webarchiver.artifact_locator import ARTIFACT_OFFSET_LIMIT, pack_artifact_id
from webarchiver.db.bootstrap import bootstrap_database
from webarchiver.db.models import Artifact, ArtifactFile
from webarchiver.integer_limits import SIGNED_INT64_MAX
from webarchiver.storage.local_backend import (
    LocalArtifactStorage,
    packfile_storage_key,
    parse_packfile_storage_key,
)


@pytest.fixture
def _session_factory(postgres_database_engine: Engine):
    def build(*, session_class=None):
        kwargs = {"class_": session_class} if session_class is not None else {}
        return sessionmaker(bind=postgres_database_engine, future=True, **kwargs)

    return build


@pytest.mark.parametrize(
    "packfile_max_bytes",
    [0, True, ARTIFACT_OFFSET_LIMIT, ARTIFACT_OFFSET_LIMIT + 1],
)
def test_local_artifact_storage_rejects_unpersistable_packfile_capacity(
    tmp_path: Path,
    packfile_max_bytes: object,
) -> None:
    root = tmp_path / "must-not-be-created"

    with pytest.raises(ValueError, match="packfile_max_bytes"):
        LocalArtifactStorage(
            str(root),
            packfile_max_bytes=packfile_max_bytes,  # type: ignore[arg-type]
        )

    assert root.exists() is False


def test_empty_artifact_packfile_initialization_is_durable_and_idempotent(
    tmp_path: Path,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path / "storage"))

    key = storage.initialize_empty_artifact_packfile(
        committed_written_bytes=None,
    )
    packfile = storage.root / "packfiles" / "00000000000000000000.pack"

    assert key == "artifact-pack://0/0/0"
    assert packfile.read_bytes() == b"\0"
    assert (
        storage.initialize_empty_artifact_packfile(committed_written_bytes=1)
        == key
    )
    assert storage.verify_empty_artifact_packfile(committed_written_bytes=1) == key


def test_empty_artifact_packfile_verifier_accepts_normal_payload_after_byte_zero(
    tmp_path: Path,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path / "storage"))
    storage.initialize_empty_artifact_packfile(committed_written_bytes=None)
    packfile = storage.root / "packfiles" / "00000000000000000000.pack"
    packfile.write_bytes(b"\0ordinary payload")

    assert storage.verify_empty_artifact_packfile(
        committed_written_bytes=1
    ) == "artifact-pack://0/0/0"
    assert storage.verify_empty_artifact_packfile(
        committed_written_bytes=len(b"\0ordinary payload")
    ) == "artifact-pack://0/0/0"


def test_committed_empty_artifact_packfile_is_never_repaired(
    tmp_path: Path,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path / "storage"))
    storage.initialize_empty_artifact_packfile(committed_written_bytes=None)
    packfile = storage.root / "packfiles" / "00000000000000000000.pack"
    packfile.write_bytes(b"x")

    with pytest.raises(RuntimeError, match="invalid contents"):
        storage.initialize_empty_artifact_packfile(committed_written_bytes=1)

    assert packfile.read_bytes() == b"x"


def test_empty_artifact_packfile_rejects_committed_length_truncation(
    tmp_path: Path,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path / "storage"))
    storage.initialize_empty_artifact_packfile(committed_written_bytes=None)
    packfile = storage.root / "packfiles" / "00000000000000000000.pack"

    with pytest.raises(RuntimeError, match="shorter than committed metadata"):
        storage.verify_empty_artifact_packfile(committed_written_bytes=2)

    assert packfile.read_bytes() == b"\0"


def test_interrupted_empty_artifact_packfile_can_resume_before_metadata(
    tmp_path: Path,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path / "storage"))
    packfile = storage.root / "packfiles" / "00000000000000000000.pack"
    packfile.parent.mkdir()
    packfile.touch()

    storage.initialize_empty_artifact_packfile(committed_written_bytes=None)

    assert packfile.read_bytes() == b"\0"


def test_packfile_location_accepts_zero_file_id() -> None:
    key = packfile_storage_key(file_id=0, offset=0, size_bytes=0)

    assert parse_packfile_storage_key(key) == local_backend.PackfileLocation(
        file_id=0,
        offset=0,
        size_bytes=0,
    )


def test_allocated_write_rejects_signed_int64_overflow_before_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path / "storage"))
    open_packfile = MagicMock()
    monkeypatch.setattr(storage, "_open_packfile", open_packfile)

    with pytest.raises(ValueError, match="artifact byte range end exceeds"):
        storage.write_allocated_bytes(
            b"x",
            file_id=1,
            offset=SIGNED_INT64_MAX,
        )

    open_packfile.assert_not_called()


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
    _session_factory,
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
    _session_factory,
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


def test_local_artifact_storage_appends_and_reads_packfile_bytes(
    tmp_path,
    _session_factory,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()

    with factory() as db:
        first = storage.put_bytes(b"alpha", db=db)
        second = storage.put_bytes(b"beta", db=db)
        db.commit()

    assert first.storage_key == "artifact-pack://1/0/5"
    assert second.storage_key == "artifact-pack://1/5/4"
    assert storage.get_bytes(first.storage_key) == b"alpha"
    assert storage.get_bytes(second.storage_key) == b"beta"


def test_packfile_allocator_flushes_its_pending_offset_before_locked_refresh(
    tmp_path,
    postgres_database_engine: Engine,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = sessionmaker(
        bind=postgres_database_engine,
        future=True,
        autoflush=False,
        expire_on_commit=False,
    )

    with factory() as db:
        bootstrap_database(db, storage=storage)
        first = storage.put_bytes(b"alpha", db=db)
        second = storage.put_bytes(b"beta", db=db)
        db.commit()

    assert first.storage_key == "artifact-pack://0/1/5"
    assert second.storage_key == "artifact-pack://0/6/4"
    assert (
        storage.root / "packfiles" / "00000000000000000000.pack"
    ).read_bytes() == b"\0alphabeta"


def test_packfile_allocator_refreshes_stale_identity_map_after_external_append(
    tmp_path,
    postgres_database_engine: Engine,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = sessionmaker(
        bind=postgres_database_engine,
        future=True,
        autoflush=False,
        expire_on_commit=False,
    )

    with factory() as stale_session:
        bootstrap_database(stale_session, storage=storage)
        cached_file = stale_session.get(ArtifactFile, 0)
        assert cached_file is not None and cached_file.written_bytes == 1

        with factory() as external_session:
            first = storage.put_bytes(b"alpha", db=external_session)
            external_session.commit()

        assert cached_file.written_bytes == 1
        second = storage.put_bytes(b"beta", db=stale_session)
        stale_session.commit()

    assert first.storage_key == "artifact-pack://0/1/5"
    assert second.storage_key == "artifact-pack://0/6/4"
    assert (
        storage.root / "packfiles" / "00000000000000000000.pack"
    ).read_bytes() == b"\0alphabeta"


def test_local_artifact_storage_refuses_missing_nonempty_packfile(
    tmp_path,
    _session_factory,
) -> None:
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


def test_local_artifact_storage_refuses_append_after_physical_truncation(
    tmp_path,
    _session_factory,
) -> None:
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
    _session_factory,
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


def test_local_artifact_storage_uses_new_sequence_id_after_rollback_orphan(
    tmp_path,
    monkeypatch,
    _session_factory,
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

    packfiles = [Path(key).resolve() for key in storage.list_keys()]
    orphan, committed = packfiles
    assert rolled_back.file_id == 1
    assert adopted.file_id == 2
    assert synced_packfiles == [committed]
    assert synced_directories == [committed.parent, tmp_path.resolve()]
    assert orphan.read_bytes() == b"rollback orphan"
    assert storage.get_bytes(adopted.storage_key) == b"committed"


def test_local_artifact_storage_syncs_parent_when_existing_empty_row_adopts_orphan(
    tmp_path,
    monkeypatch,
    _session_factory,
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


def test_local_artifact_storage_range_delete_is_fail_closed(
    tmp_path,
    _session_factory,
) -> None:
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
    _session_factory,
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
    _session_factory,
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
    _session_factory,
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


def test_local_artifact_storage_session_events_apply_to_session_subclasses(
    tmp_path,
    monkeypatch,
    _session_factory,
) -> None:
    class CustomSession(Session):
        pass

    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory(session_class=CustomSession)
    synced_packfiles: list[Path] = []
    monkeypatch.setattr(
        local_backend,
        "_fsync_packfile",
        lambda pending: synced_packfiles.append(pending.path),
    )
    monkeypatch.setattr(local_backend, "_fsync_directory", lambda _path: None)

    with factory() as db:
        storage.put_bytes(b"subclass", db=db)
        db.commit()

    assert len(synced_packfiles) == 1


def test_local_artifact_storage_rollback_leaves_unsynced_physical_orphan_and_clears_pending_state(
    tmp_path,
    monkeypatch,
    _session_factory,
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


def test_local_artifact_storage_no_write_commit_does_not_sync(
    tmp_path,
    monkeypatch,
    _session_factory,
) -> None:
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
    _session_factory,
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
    _session_factory,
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
    _session_factory,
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
    _session_factory,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    monkeypatch.setattr(local_backend.os, "pwrite", lambda *_args: 0)
    with factory() as db:
        with pytest.raises(OSError, match="write was incomplete"):
            storage.put_bytes(b"short write", db=db)
        db.rollback()
        assert db.query(ArtifactFile).count() == 0


def test_content_addressed_artifact_reuse_keeps_one_content_key_row_and_one_pack_write(
    tmp_path,
    monkeypatch,
    _session_factory,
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
            shared_storage,
            "build_artifact_storage",
            lambda: pytest.fail("content-key hit must not access artifact storage"),
        )
        second = shared_storage.store_artifact(db, b"same payload", "application/octet-stream")
        db.commit()

        assert first.id == second.id
        assert db.query(Artifact).count() == 1
        assert db.query(ArtifactFile).one().written_bytes == len(b"same payload")

    assert len(storage.list_keys()) == 1
    assert Path(storage.list_keys()[0]).read_bytes() == b"same payload"
    assert len(synced_packfiles) == 1


def test_empty_artifact_sentinel_reserves_byte_zero_before_following_payload(
    tmp_path,
    monkeypatch,
    _session_factory,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    payload = b"bytes after the empty artifact"

    with factory() as db:
        bootstrap_database(db, storage=storage)
        empty = shared_storage.store_artifact(
            db,
            b"",
            "application/octet-stream",
        )
        nonempty = shared_storage.store_artifact(
            db,
            payload,
            "application/octet-stream",
        )
        db.commit()

        assert empty.id == 0
        assert nonempty.id == pack_artifact_id(0, 1)
        assert empty.file_id == nonempty.file_id
        assert (empty.offset, empty.size_bytes) == (0, 0)
        assert (nonempty.offset, nonempty.size_bytes) == (1, len(payload))
        assert db.query(Artifact).count() == 2
        assert db.query(ArtifactFile).one().written_bytes == 1 + len(payload)

    assert Path(storage.list_keys()[0]).read_bytes() == b"\0" + payload


@pytest.mark.parametrize("damage", ["missing", "truncated", "same_length_wrong"])
def test_active_content_key_hit_reuses_identity_without_reading_packfile(
    tmp_path,
    monkeypatch,
    damage,
    _session_factory,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    storage_build_count = 0

    def build_storage():
        nonlocal storage_build_count
        storage_build_count += 1
        return storage

    monkeypatch.setattr(shared_storage, "build_artifact_storage", build_storage)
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
            artifact.content_hash,
        )
        packfile = Path(storage.list_keys()[0])
        if damage == "missing":
            packfile.unlink()
        elif damage == "truncated":
            packfile.write_bytes(payload[:-1])
        else:
            packfile.write_bytes(b"x" * len(payload))

        reused = shared_storage.store_artifact(
            db,
            payload,
            "application/octet-stream",
        )

        persisted = db.get(Artifact, artifact_id)
        assert persisted is not None
        assert reused.id == artifact_id
        assert (
            persisted.file_id,
            persisted.offset,
            persisted.size_bytes,
            persisted.content_hash,
        ) == original_location
        assert db.query(Artifact).count() == 1
        assert storage_build_count == 1


def test_active_content_key_collision_is_treated_as_the_same_identity(
    tmp_path,
    monkeypatch,
    _session_factory,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()
    storage_build_count = 0

    def build_storage():
        nonlocal storage_build_count
        storage_build_count += 1
        return storage

    monkeypatch.setattr(shared_storage, "build_artifact_storage", build_storage)
    monkeypatch.setattr(
        artifact_identity.xxhash,
        "xxh3_128_digest",
        lambda _data: b"\xff" * 16,
    )

    with factory() as db:
        artifact = shared_storage.store_artifact(db, b"alpha", "text/plain")
        db.commit()
        artifact_id = int(artifact.id)
        original_location = artifact.storage_path

        reused = shared_storage.store_artifact(db, b"bravo", "text/plain")

        persisted = db.get(Artifact, artifact_id)
        assert persisted is not None
        assert reused.id == artifact_id
        assert persisted.storage_path == original_location
        assert storage.get_bytes(original_location) == b"alpha"
        assert db.query(Artifact).count() == 1
        assert storage_build_count == 1


def test_local_artifact_storage_creates_new_packfile_when_append_would_exceed_limit(
    tmp_path,
    _session_factory,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=8)
    factory = _session_factory()

    with factory() as db:
        first = storage.put_bytes(b"12345", db=db)
        second = storage.put_bytes(b"6789", db=db)
        third = storage.put_bytes(b"x", db=db)
        db.commit()

    assert first.storage_key == "artifact-pack://1/0/5"
    assert second.storage_key == "artifact-pack://2/0/4"
    assert third.storage_key == "artifact-pack://2/4/1"
    assert storage.get_bytes(second.storage_key) == b"6789"


def test_local_artifact_storage_does_not_scan_older_space_when_latest_pack_is_full(
    tmp_path,
    _session_factory,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=8)
    factory = _session_factory()

    with factory() as db:
        older_with_space = storage.put_bytes(b"old", db=db)
        latest_full = storage.put_bytes(b"12345678", db=db)
        newest = storage.put_bytes(b"x", db=db)
        db.commit()

    assert older_with_space.storage_key == "artifact-pack://1/0/3"
    assert latest_full.storage_key == "artifact-pack://2/0/8"
    assert newest.storage_key == "artifact-pack://3/0/1"
    assert storage.get_bytes(older_with_space.storage_key) == b"old"


def test_local_artifact_storage_allows_single_payload_to_exceed_packfile_limit(
    tmp_path,
    _session_factory,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=4)
    factory = _session_factory()

    with factory() as db:
        stored = storage.put_bytes(b"larger", db=db)
        followup = storage.put_bytes(b"ok", db=db)
        db.commit()

    assert stored.storage_key == "artifact-pack://1/0/6"
    assert followup.storage_key == "artifact-pack://2/0/2"
    assert storage.get_bytes(stored.storage_key) == b"larger"


def test_packfile_storage_key_parser_round_trips() -> None:
    key = packfile_storage_key(file_id=12, offset=34, size_bytes=56)
    parsed = parse_packfile_storage_key(key)

    assert key == "artifact-pack://12/34/56"
    assert parsed.file_id == 12
    assert parsed.offset == 34
    assert parsed.size_bytes == 56


def test_local_artifact_storage_backend_capability_profile_describes_packfiles(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=99)

    profile = storage.backend_capability_profile()

    assert profile["backend"] == "local-packfile"
    assert profile["content_addressed_put"] == {
        "hash_algorithm": "xxh3-128-trunc88",
        "unique_key": ["content_key"],
        "payload_digest_returned": False,
    }
    assert profile["packfile"] == {
        "max_bytes": 99,
        "single_writer_per_file": True,
        "storage_key_format": "artifact-pack://{file_id}/{offset}/{size_bytes}",
    }
