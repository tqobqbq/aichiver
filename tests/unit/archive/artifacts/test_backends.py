from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.artifact_locator import pack_artifact_id


def _storage(tmp_path: Path) -> LocalArtifactStorage:
    return LocalArtifactStorage(tmp_path / "storage", packfile_max_bytes=1024)


def test_empty_artifact_packfile_is_created_once_and_never_rewritten(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    packfile = storage.root / "packfiles" / "00000000000000000000.pack"

    storage.ensure_empty_packfile()
    assert packfile.read_bytes() == b"\0"

    packfile.write_bytes(b"\0payload")
    storage.ensure_empty_packfile()

    assert packfile.read_bytes() == b"\0payload"
    assert storage.packfile_sizes() == {0: 8}


def test_interrupted_empty_packfile_initialization_resumes(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    storage.path(0).touch()

    storage.ensure_empty_packfile()

    assert storage.path(0).read_bytes() == b"\0"


def test_artifact_ranges_read_exact_bytes_or_fail(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    storage.path(3).write_bytes(b"0123456789")

    assert storage.get_bytes(pack_artifact_id(3, 2), 4) == b"2345"
    assert storage.get_bytes(pack_artifact_id(3, 10), 0) == b""
    with pytest.raises(FileNotFoundError, match="byte range is unavailable"):
        storage.get_bytes(pack_artifact_id(3, 8), 4)
    with pytest.raises(FileNotFoundError):
        storage.get_bytes(pack_artifact_id(4, 0), 1)
