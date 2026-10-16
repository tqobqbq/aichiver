from __future__ import annotations

from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session

import aichiver.archive.artifacts.health as health_module
from aichiver.archive.artifacts.health import build_artifact_storage_health
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.db.models import ArtifactFile


def _health(engine: Engine, root: Path, files: dict[int, int], packs: dict[int, bytes]) -> dict[str, object]:
    storage = LocalArtifactStorage(root, packfile_max_bytes=1 << 20)
    for file_id, payload in packs.items():
        storage.path(file_id).write_bytes(payload)
    with Session(engine) as db:
        db.add_all(ArtifactFile(id=file_id, written_bytes=written) for file_id, written in files.items())
        db.commit()
        return build_artifact_storage_health(db, storage=storage)


def test_matching_metadata_and_packfiles_are_healthy(tmp_path, postgres_database_engine: Engine) -> None:
    health = _health(postgres_database_engine, tmp_path, {1: 10, 2: 3}, {1: b"0123456789", 2: b"abcdef"})

    assert health == {
        "status": "healthy",
        "artifact_file_count": 2,
        "packfile_count": 2,
        "metadata_written_bytes": 13,
        "packfile_bytes": 16,
        "missing_file_ids": [],
        "truncated_file_ids": [],
        "orphan_file_ids": [],
    }


def test_missing_truncated_and_orphan_packfiles_need_attention(tmp_path, postgres_database_engine: Engine) -> None:
    health = _health(
        postgres_database_engine, tmp_path, {1: 10, 2: 5, 3: 1}, {2: b"abc", 3: b"x", 4: b"orphan"},
    )

    assert health["status"] == "needs_attention"
    assert (health["missing_file_ids"], health["truncated_file_ids"], health["orphan_file_ids"]) == ([1], [2], [4])


def test_diagnostic_lists_are_bounded(tmp_path, postgres_database_engine: Engine, monkeypatch) -> None:
    monkeypatch.setattr(health_module, "_DETAIL_LIMIT", 2)

    health = _health(postgres_database_engine, tmp_path, {}, {file_id: b"x" for file_id in range(1, 6)})

    assert health["packfile_count"] == 5
    assert health["orphan_file_ids"] == [1, 2]
