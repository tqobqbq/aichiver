from __future__ import annotations

from pathlib import Path
import stat

import pytest

from aichiver.infra import durable_fs


def test_atomic_replace_sets_mode_and_keeps_open_reader_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "notes.md"
    path.write_bytes(b"before")

    with path.open("rb") as reader:
        durable_fs.atomic_replace_bytes(path, b"after", mode=0o640)
        assert reader.read() == b"before"

    assert path.read_bytes() == b"after"
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert list(tmp_path.iterdir()) == [path]


def test_file_sync_failure_preserves_target_and_removes_temporary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "notes.md"
    path.write_bytes(b"before")

    def fail_sync(descriptor: int) -> None:
        raise OSError("sync failed")

    monkeypatch.setattr(durable_fs.os, "fsync", fail_sync)
    with pytest.raises(OSError, match="sync failed"):
        durable_fs.atomic_replace_bytes(path, b"after")

    assert path.read_bytes() == b"before"
    assert list(tmp_path.iterdir()) == [path]


def test_published_tree_is_removed_even_when_read_only(tmp_path: Path) -> None:
    staging = tmp_path / ".staging"
    (staging / "nested").mkdir(parents=True)
    (staging / "nested" / "file.txt").write_bytes(b"payload")
    target = tmp_path / "target"

    durable_fs.publish_directory(staging, target)
    (target / "nested").chmod(0o500)
    target.chmod(0o500)

    assert not staging.exists()
    assert (target / "nested" / "file.txt").read_bytes() == b"payload"
    assert durable_fs.remove_tree(target) is True
    assert durable_fs.remove_tree(target) is False
    assert list(tmp_path.iterdir()) == []
