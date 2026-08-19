from __future__ import annotations

from pathlib import Path

from unittest.mock import MagicMock

import pytest

import aichiver.storage.local_backend as local_backend

from aichiver.artifact_locator import ARTIFACT_OFFSET_LIMIT

from aichiver.integer_limits import SIGNED_INT64_MAX

from aichiver.storage.local_backend import (
    LocalArtifactStorage,
    packfile_storage_key,
    parse_packfile_storage_key,
)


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
    assert storage.initialize_empty_artifact_packfile(committed_written_bytes=1) == key
    assert storage.verify_empty_artifact_packfile(committed_written_bytes=1) == key


def test_empty_artifact_packfile_verifier_accepts_normal_payload_after_byte_zero(
    tmp_path: Path,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path / "storage"))
    storage.initialize_empty_artifact_packfile(committed_written_bytes=None)
    packfile = storage.root / "packfiles" / "00000000000000000000.pack"
    packfile.write_bytes(b"\0ordinary payload")

    assert (
        storage.verify_empty_artifact_packfile(committed_written_bytes=1)
        == "artifact-pack://0/0/0"
    )
    assert (
        storage.verify_empty_artifact_packfile(
            committed_written_bytes=len(b"\0ordinary payload")
        )
        == "artifact-pack://0/0/0"
    )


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


def test_packfile_storage_key_parser_round_trips() -> None:
    key = packfile_storage_key(file_id=12, offset=34, size_bytes=56)
    parsed = parse_packfile_storage_key(key)

    assert key == "artifact-pack://12/34/56"
    assert parsed.file_id == 12
    assert parsed.offset == 34
    assert parsed.size_bytes == 56


def test_local_artifact_storage_backend_capability_profile_describes_packfiles(
    tmp_path,
) -> None:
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
