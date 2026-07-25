from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from webarchiver.application.storage_lifecycle import (
    audit_artifact_storage,
    build_artifact_storage_health,
    cleanup_orphan_artifacts,
)
from webarchiver.db.models import Artifact, ArtifactFile
from webarchiver.db.session import Base
from webarchiver.storage.local_backend import LocalArtifactStorage


class FakeStorage:
    def __init__(self, keys: list[str]) -> None:
        self.keys = keys
        self.deleted: list[str] = []
        self.listed_prefix: str | None = None

    def list_keys(self, prefix: str | None = None) -> list[str]:
        self.listed_prefix = prefix
        if prefix:
            return [key for key in self.keys if key.startswith(prefix)]
        return list(self.keys)

    def delete_key(self, key: str) -> None:
        self.deleted.append(key)


def _query_with_rows(rows: list[object]):
    query = MagicMock()
    query.all.return_value = rows
    query.filter.return_value = query
    query.order_by.return_value = query
    query.with_for_update.return_value = query
    query.limit.return_value = query
    query.one_or_none.return_value = rows[0] if rows else None
    return query


def _db_with_artifact_rows(
    *,
    get_rows: list[object],
    post_rows: list[object],
):
    db = MagicMock()
    artifact_rows = list(get_rows) + list(post_rows)
    rows_by_model = {
        Artifact: artifact_rows,
    }
    db.query.side_effect = lambda model: _query_with_rows(rows_by_model[model])
    return db


def _local_pack_db() -> tuple[object, Session]:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return engine, Session(engine)


def _write_packfile(root: Path, file_id: int, payload: bytes) -> Path:
    pack_root = root / "packfiles"
    pack_root.mkdir(parents=True, exist_ok=True)
    path = pack_root / f"{file_id:020d}.pack"
    path.write_bytes(payload)
    return path


def _artifact(
    artifact_id: int,
    *,
    file_id: int,
    offset: int,
    size_bytes: int,
    digest_character: str,
) -> Artifact:
    return Artifact(
        id=artifact_id,
        file_id=file_id,
        offset=offset,
        size_bytes=size_bytes,
        content_hash=digest_character * 32,
    )


def test_audit_artifact_storage_reports_unreferenced_storage_keys() -> None:
    db = _db_with_artifact_rows(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/page.html")],
        post_rows=[SimpleNamespace(storage_path="post-artifacts/request.json")],
    )
    storage = FakeStorage(
        [
            "get-artifacts/page.html",
            "post-artifacts/request.json",
            "tmp/orphan.bin",
        ]
    )

    result = audit_artifact_storage(db, storage=storage, limit=20)

    assert result == {
        "mode": "audit",
        "storage_backend": "FakeStorage",
        "prefix": None,
        "referenced_count": 2,
        "stored_count": 3,
        "orphan_count": 1,
        "orphan_key_limit": 20,
        "orphan_key_count": 1,
        "orphan_key_truncated": False,
        "orphan_keys": ["tmp/orphan.bin"],
        "truncated": False,
    }


def test_audit_artifact_storage_applies_prefix_and_output_limit() -> None:
    db = _db_with_artifact_rows(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/kept.html")],
        post_rows=[],
    )
    storage = FakeStorage(
        [
            "get-artifacts/kept.html",
            "get-artifacts/orphan-a.html",
            "get-artifacts/orphan-b.html",
            "post-artifacts/orphan-request.json",
        ]
    )

    result = audit_artifact_storage(db, storage=storage, prefix="get-artifacts/", limit=1)

    assert storage.listed_prefix == "get-artifacts/"
    assert result["stored_count"] == 3
    assert result["orphan_count"] == 2
    assert result["orphan_key_limit"] == 1
    assert result["orphan_key_count"] == 1
    assert result["orphan_key_truncated"] is True
    assert result["orphan_keys"] == ["get-artifacts/orphan-a.html"]
    assert result["truncated"] is True


def test_build_artifact_storage_health_reports_counts_without_payload_reads() -> None:
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(
                storage_path="get-artifacts/kept.html",
                size_bytes=10,
                is_deleted=False,
            ),
            SimpleNamespace(
                storage_path="get-artifacts/missing.html",
                size_bytes=20,
                is_deleted=False,
            ),
        ],
        post_rows=[],
    )
    storage = FakeStorage(["get-artifacts/kept.html", "get-artifacts/orphan.html"])

    result = build_artifact_storage_health(db, storage=storage, prefix="get-artifacts/")

    assert result["profile"] == "webarchiver-artifact-storage-health-v1"
    assert result["status"] == "needs_attention"
    assert result["active_artifact_count"] == 2
    assert result["referenced_key_count"] == 2
    assert result["stored_key_count"] == 2
    assert result["orphan_count"] == 1
    assert result["missing_reference_count"] == 1
    assert result["logical_referenced_bytes"] == 30
    assert {"referenced_bytes", "packfile_count", "packfile_bytes"}.isdisjoint(result)
    assert "local_packfile_writes_rely_on_database_row_locks" in result["limitations"]
    assert "not_multi_host_object_storage" in result["limitations"]


def test_local_pack_inventory_joins_file_id_physical_pack_and_live_ranges(tmp_path) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    pack_path = _write_packfile(tmp_path, 1, b"0123456789")
    try:
        db.add(ArtifactFile(id=1, written_bytes=10))
        db.add_all(
            [
                _artifact(
                    11,
                    file_id=1,
                    offset=0,
                    size_bytes=4,
                    digest_character="a",
                ),
                _artifact(
                    12,
                    file_id=1,
                    offset=4,
                    size_bytes=6,
                    digest_character="b",
                ),
            ]
        )
        deleted_overlap = _artifact(
            13,
            file_id=1,
            offset=2,
            size_bytes=5,
            digest_character="c",
        )
        deleted_overlap.is_deleted = True
        db.add(deleted_overlap)
        db.commit()

        audit = audit_artifact_storage(db, storage=storage, limit=20)
        health = build_artifact_storage_health(db, storage=storage)

        assert audit["integrity_status"] == "healthy"
        assert audit["live_pack_file_ids_count"] == 1
        assert audit["valid_physical_pack_count"] == 1
        assert audit["physical_orphan_pack_paths_count"] == 0
        assert audit["physical_orphan_pack_paths"] == []
        assert {
            "referenced_count",
            "stored_count",
            "orphan_count",
            "orphan_keys",
            "truncated",
        }.isdisjoint(audit)
        assert health["status"] == "healthy"
        assert health["active_artifact_count"] == 2
        assert health["artifact_file_row_count"] == 1
        assert health["valid_physical_pack_count"] == 1
        assert health["valid_physical_pack_bytes"] == 10
        assert health["missing_pack_file_ids_count"] == 0
        assert health["range_beyond_eof_artifact_ids_count"] == 0
        assert health["overlap_pairs_count"] == 0
        assert storage.list_keys() == [str(pack_path)]
    finally:
        db.close()
        engine.dispose()

def test_local_pack_inventory_rejects_noncanonical_filename_for_live_file_id(
    tmp_path,
) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    pack_root = tmp_path / "packfiles"
    pack_root.mkdir(parents=True, exist_ok=True)
    noncanonical_path = pack_root / "1.pack"
    noncanonical_path.write_bytes(b"data")
    try:
        db.add(ArtifactFile(id=1, written_bytes=4))
        db.add(
            _artifact(
                101,
                file_id=1,
                offset=0,
                size_bytes=4,
                digest_character="1",
            )
        )
        db.commit()

        audit = audit_artifact_storage(db, storage=storage, limit=20)
        health = build_artifact_storage_health(db, storage=storage)

        assert audit["integrity_status"] == "needs_attention"
        assert audit["live_pack_file_ids_count"] == 1
        assert audit["valid_physical_pack_count"] == 0
        assert audit["physical_orphan_pack_paths_count"] == 0
        assert audit["invalid_pack_paths"] == [str(noncanonical_path)]
        assert health["status"] == "needs_attention"
        assert health["missing_live_pack_file_ids"] == [1]
        assert health["listed_pack_count"] == 1
        assert health["listed_pack_bytes"] == 4
        assert health["valid_physical_pack_count"] == 0
        assert health["valid_physical_pack_bytes"] == 0
        assert health["invalid_pack_bytes"] == 4
    finally:
        db.close()
        engine.dispose()


@pytest.mark.parametrize("broken", [False, True])
def test_local_pack_inventory_reports_canonical_packfile_symlink_without_following(
    tmp_path,
    broken,
) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    pack_root = tmp_path / "packfiles"
    pack_root.mkdir()
    target = tmp_path / ("missing.pack" if broken else "outside.pack")
    if not broken:
        target.write_bytes(b"data")
    linked = pack_root / "00000000000000000001.pack"
    linked.symlink_to(target)
    try:
        db.add(ArtifactFile(id=1, written_bytes=4))
        db.add(
            _artifact(
                102,
                file_id=1,
                offset=0,
                size_bytes=4,
                digest_character="2",
            )
        )
        db.commit()

        result = build_artifact_storage_health(db, storage=storage)

        assert result["status"] == "needs_attention"
        assert result["symlink_pack_paths"] == [str(linked)]
        assert result["symlink_pack_paths_count"] == 1
        assert result["invalid_pack_paths"] == [str(linked)]
        assert result["valid_physical_pack_count"] == 0
        assert result["listed_entry_count"] == 1
        assert result["listed_pack_count"] == 0
        assert result["missing_live_pack_file_ids"] == [1]
    finally:
        db.close()
        engine.dispose()


def test_local_pack_inventory_reports_nonregular_pack_entry(tmp_path) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    pack_root = tmp_path / "packfiles"
    pack_root.mkdir()
    nonregular = pack_root / "00000000000000000001.pack"
    nonregular.mkdir()
    try:
        result = build_artifact_storage_health(db, storage=storage)

        assert result["status"] == "needs_attention"
        assert result["nonregular_pack_paths"] == [str(nonregular)]
        assert result["nonregular_pack_paths_count"] == 1
        assert result["valid_physical_pack_count"] == 0
        assert result["listed_pack_count"] == 0
    finally:
        db.close()
        engine.dispose()


def test_local_pack_health_separates_live_reclaimable_and_physical_orphan_packs(
    tmp_path,
) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    live_path = _write_packfile(tmp_path, 1, b"live")
    reclaimable_path = _write_packfile(tmp_path, 2, b"dead")
    try:
        db.add_all(
            [
                ArtifactFile(id=1, written_bytes=4),
                ArtifactFile(id=2, written_bytes=4),
                _artifact(
                    111,
                    file_id=1,
                    offset=0,
                    size_bytes=4,
                    digest_character="2",
                ),
            ]
        )
        db.commit()

        reclaimable_only = build_artifact_storage_health(db, storage=storage)

        assert reclaimable_only["status"] == "healthy"
        assert reclaimable_only["capacity_status"] == "reclaimable"
        assert reclaimable_only["live_pack_file_ids"] == [1]
        assert reclaimable_only["reclaimable_pack_file_ids"] == [2]
        assert reclaimable_only["reclaimable_pack_paths"] == [
            str(reclaimable_path)
        ]
        assert reclaimable_only["physical_orphan_file_ids"] == []
        assert reclaimable_only["live_pack_file_ids_count"] == 1
        assert reclaimable_only["valid_physical_pack_count"] == 2
        assert reclaimable_only["artifact_file_row_count"] == 2
        assert reclaimable_only["unreferenced_tail_bytes"] == 4
        assert live_path.exists()

        orphan_path = _write_packfile(tmp_path, 3, b"orphan")
        with_orphan = build_artifact_storage_health(db, storage=storage)

        assert with_orphan["status"] == "needs_attention"
        assert with_orphan["physical_orphan_file_ids"] == [3]
        assert with_orphan["physical_orphan_pack_paths"] == [str(orphan_path)]
        assert with_orphan["physical_orphan_pack_paths_count"] == 1
        assert with_orphan["reclaimable_pack_file_ids"] == [2]
    finally:
        db.close()
        engine.dispose()


def test_local_pack_health_detects_missing_physical_pack(tmp_path) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    try:
        db.add(ArtifactFile(id=7, written_bytes=4))
        db.add(
            _artifact(
                71,
                file_id=7,
                offset=0,
                size_bytes=4,
                digest_character="c",
            )
        )
        db.commit()

        result = build_artifact_storage_health(db, storage=storage)

        assert result["status"] == "needs_attention"
        assert result["missing_pack_file_ids_count"] == 1
        assert result["missing_pack_file_ids"] == [7]
        assert result["missing_reference_file_ids_count"] == 1
        assert result["physical_orphan_pack_paths_count"] == 0
    finally:
        db.close()
        engine.dispose()


def test_local_pack_health_detects_truncation_and_range_beyond_eof(tmp_path) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    _write_packfile(tmp_path, 3, b"123456")
    try:
        db.add(ArtifactFile(id=3, written_bytes=10))
        db.add(
            _artifact(
                31,
                file_id=3,
                offset=4,
                size_bytes=4,
                digest_character="d",
            )
        )
        db.commit()

        result = build_artifact_storage_health(db, storage=storage)

        assert result["status"] == "needs_attention"
        assert result["truncated_pack_file_ids_count"] == 1
        assert result["truncated_pack_file_ids"] == [3]
        assert result["range_beyond_eof_artifact_ids_count"] == 1
        assert result["range_beyond_eof_artifact_ids"] == [31]
    finally:
        db.close()
        engine.dispose()


def test_local_pack_health_detects_overlapping_live_ranges(tmp_path) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    _write_packfile(tmp_path, 5, b"0123456789")
    try:
        db.add(ArtifactFile(id=5, written_bytes=10))
        db.add_all(
            [
                _artifact(
                    51,
                    file_id=5,
                    offset=0,
                    size_bytes=6,
                    digest_character="e",
                ),
                _artifact(
                    52,
                    file_id=5,
                    offset=5,
                    size_bytes=3,
                    digest_character="f",
                ),
            ]
        )
        db.commit()

        result = build_artifact_storage_health(db, storage=storage)

        assert result["status"] == "needs_attention"
        assert result["overlap_pairs_count"] == 1
        assert result["overlap_pairs"] == [
            {
                "file_id": 5,
                "left_artifact_id": 51,
                "right_artifact_id": 52,
            }
        ]
    finally:
        db.close()
        engine.dispose()


def test_local_pack_health_enumerates_every_overlapping_range_pair(tmp_path) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    _write_packfile(tmp_path, 6, b"0123456789")
    try:
        db.add(ArtifactFile(id=6, written_bytes=10))
        db.add_all(
            [
                _artifact(
                    61,
                    file_id=6,
                    offset=0,
                    size_bytes=4,
                    digest_character="3",
                ),
                _artifact(
                    62,
                    file_id=6,
                    offset=1,
                    size_bytes=9,
                    digest_character="4",
                ),
                _artifact(
                    63,
                    file_id=6,
                    offset=3,
                    size_bytes=2,
                    digest_character="5",
                ),
            ]
        )
        db.commit()

        result = build_artifact_storage_health(db, storage=storage)

        assert result["overlap_pairs_count"] == 3
        assert result["overlap_pairs"] == [
            {
                "file_id": 6,
                "left_artifact_id": 61,
                "right_artifact_id": 62,
            },
            {
                "file_id": 6,
                "left_artifact_id": 61,
                "right_artifact_id": 63,
            },
            {
                "file_id": 6,
                "left_artifact_id": 62,
                "right_artifact_id": 63,
            },
        ]
    finally:
        db.close()
        engine.dispose()


def test_local_pack_health_uses_live_range_union_for_usage_metrics(tmp_path) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    _write_packfile(tmp_path, 8, b"01234567890123456789012")
    try:
        db.add(ArtifactFile(id=8, written_bytes=20))
        db.add_all(
            [
                _artifact(
                    81,
                    file_id=8,
                    offset=2,
                    size_bytes=4,
                    digest_character="6",
                ),
                _artifact(
                    82,
                    file_id=8,
                    offset=5,
                    size_bytes=4,
                    digest_character="7",
                ),
                _artifact(
                    83,
                    file_id=8,
                    offset=12,
                    size_bytes=2,
                    digest_character="8",
                ),
            ]
        )
        db.commit()

        result = build_artifact_storage_health(db, storage=storage)

        assert result["logical_referenced_bytes"] == 10
        assert result["live_range_union_bytes"] == 9
        assert result["overlap_bytes"] == 1
        assert result["live_range_unions"] == [
            {
                "file_id": 8,
                "ranges": [
                    {"offset": 2, "end": 9, "size_bytes": 7},
                    {"offset": 12, "end": 14, "size_bytes": 2},
                ],
                "range_count": 2,
                "ranges_truncated": False,
                "union_bytes": 9,
            }
        ]
        assert result["hole_bytes"] == 5
        assert result["unreferenced_tail_bytes"] == 6
        assert result["unused_written_bytes"] == 11
        assert result["physical_tail_bytes"] == 3
        assert result["physical_tail_file_ids"] == [8]
        assert {
            "integrity_issue_count",
            "integrity_issue_category_count",
            "live_pack_count",
            "referenced_bytes",
            "tail_bytes",
            "unused_bytes",
            "physical_pack_count",
            "physical_pack_bytes",
            "physical_orphan_pack_count",
            "reclaimable_pack_count",
            "orphan_pack_paths",
            "invalid_pack_file_bytes",
            "missing_pack_count",
            "truncated_pack_count",
            "range_beyond_eof_count",
            "range_beyond_written_bytes_count",
            "overlap_count",
            "invalid_pack_path_count",
            "symlink_pack_path_count",
            "nonregular_pack_path_count",
            "packfile_count",
            "packfile_bytes",
            "listed_packfile_count",
            "listed_packfile_bytes",
            "referenced_key_count",
            "stored_key_count",
            "orphan_count",
            "missing_reference_count",
        }.isdisjoint(result)
        assert {"tail_bytes", "unused_bytes"}.isdisjoint(result["pack_usage"][0])
    finally:
        db.close()
        engine.dispose()


def test_local_pack_health_bounds_overlap_samples_but_keeps_exact_count(
    tmp_path,
) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    _write_packfile(tmp_path, 10, b"x" * 20)
    try:
        db.add(ArtifactFile(id=10, written_bytes=20))
        db.add_all(
            [
                _artifact(
                    101,
                    file_id=10,
                    offset=0,
                    size_bytes=10,
                    digest_character="a",
                ),
                _artifact(
                    102,
                    file_id=10,
                    offset=1,
                    size_bytes=8,
                    digest_character="b",
                ),
                _artifact(
                    103,
                    file_id=10,
                    offset=2,
                    size_bytes=6,
                    digest_character="c",
                ),
                _artifact(
                    104,
                    file_id=10,
                    offset=3,
                    size_bytes=4,
                    digest_character="d",
                ),
            ]
        )
        db.commit()

        result = build_artifact_storage_health(
            db,
            storage=storage,
            detail_limit=2,
        )

        assert result["detail_limit"] == 2
        assert result["overlap_pairs_count"] == 6
        assert len(result["overlap_pairs"]) == 2
        assert result["overlap_pairs_truncated"] is True
    finally:
        db.close()
        engine.dispose()


def test_local_pack_health_bounds_pack_diagnostics_with_exact_totals(
    tmp_path,
) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    orphan_paths = [
        _write_packfile(tmp_path, file_id, f"orphan-{file_id}".encode())
        for file_id in (11, 12, 13)
    ]
    try:
        result = build_artifact_storage_health(
            db,
            storage=storage,
            detail_limit=2,
        )

        assert result["physical_orphan_pack_paths_count"] == 3
        assert result["physical_orphan_pack_paths"] == [
            str(path) for path in orphan_paths[:2]
        ]
        assert result["physical_orphan_pack_paths_truncated"] is True
        assert result["physical_orphan_file_ids_count"] == 3
        assert result["physical_orphan_file_ids"] == [11, 12]
        assert result["physical_orphan_file_ids_truncated"] is True
        diagnostic_list_keys = [
            key
            for key, value in result.items()
            if isinstance(value, list) and key != "limitations"
        ]
        assert diagnostic_list_keys
        for key in diagnostic_list_keys:
            assert f"{key}_count" in result
            assert f"{key}_truncated" in result
    finally:
        db.close()
        engine.dispose()


def test_local_pack_inventory_rejects_prefix_instead_of_guessing(tmp_path) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    try:
        with pytest.raises(ValueError, match="prefix filtering is unsupported"):
            audit_artifact_storage(
                db,
                storage=storage,
                prefix="artifact-pack://1/",
            )
        with pytest.raises(ValueError, match="prefix filtering is unsupported"):
            build_artifact_storage_health(
                db,
                storage=storage,
                prefix="artifact-pack://1/",
            )
        with pytest.raises(ValueError, match="prefix filtering is unsupported"):
            cleanup_orphan_artifacts(
                db,
                storage=storage,
                prefix="artifact-pack://1/",
            )
    finally:
        db.close()
        engine.dispose()


def test_cleanup_non_pack_backend_fails_closed_without_safe_delete_protocol() -> None:
    db = _db_with_artifact_rows(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/kept.html")],
        post_rows=[],
    )
    storage = FakeStorage(
        [
            "get-artifacts/kept.html",
            "get-artifacts/orphan-a.html",
            "get-artifacts/orphan-b.html",
        ]
    )

    with pytest.raises(RuntimeError, match="generation-safe backend deletion"):
        cleanup_orphan_artifacts(
            db,
            storage=storage,
            prefix="get-artifacts/",
            limit=1,
        )

    assert storage.deleted == []


def test_cleanup_local_packfile_orphan_remains_fail_closed(tmp_path) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    pack_path = _write_packfile(tmp_path, 9, b"rollback orphan")
    try:
        result = cleanup_orphan_artifacts(db, storage=storage, limit=10)

        assert result["cleanup_status"] == "unsupported_for_packfile_backend"
        assert result["cleanup_candidate_pack_paths"] == [str(pack_path)]
        assert result["cleanup_candidate_pack_paths_count"] == 1
        assert result["cleanup_candidate_pack_paths_truncated"] is False
        assert {
            "referenced_count",
            "stored_count",
            "orphan_count",
            "orphan_keys",
            "deleted_count",
            "deleted_keys",
            "cleanup_candidate_count",
            "cleanup_blocked_keys",
        }.isdisjoint(result)
        assert pack_path.read_bytes() == b"rollback orphan"
    finally:
        db.close()
        engine.dispose()


def test_cleanup_local_packfile_is_unsupported_with_no_candidates(tmp_path) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    try:
        result = cleanup_orphan_artifacts(db, storage=storage, limit=10)

        assert result["cleanup_status"] == "unsupported_for_packfile_backend"
        assert result["cleanup_fail_closed"] is True
        assert result["cleanup_candidate_pack_paths_count"] == 0
        assert result["cleanup_candidate_pack_paths"] == []
    finally:
        db.close()
        engine.dispose()


def test_cleanup_local_packfile_never_reports_live_pack_as_orphan_or_candidate(
    tmp_path,
) -> None:
    engine, db = _local_pack_db()
    storage = LocalArtifactStorage(str(tmp_path))
    live_path = _write_packfile(tmp_path, 1, b"live")
    reclaimable_path = _write_packfile(tmp_path, 2, b"dead")
    orphan_path = _write_packfile(tmp_path, 3, b"orphan")
    try:
        db.add_all(
            [
                ArtifactFile(id=1, written_bytes=4),
                ArtifactFile(id=2, written_bytes=4),
                _artifact(
                    121,
                    file_id=1,
                    offset=0,
                    size_bytes=4,
                    digest_character="9",
                ),
            ]
        )
        db.commit()

        result = cleanup_orphan_artifacts(db, storage=storage, limit=10)

        assert result["cleanup_status"] == "unsupported_for_packfile_backend"
        assert result["live_pack_file_ids_count"] == 1
        assert result["physical_orphan_pack_paths_count"] == 1
        assert result["physical_orphan_pack_paths"] == [str(orphan_path)]
        assert result["cleanup_candidate_pack_paths_count"] == 2
        assert result["cleanup_candidate_pack_paths"] == [
            str(reclaimable_path),
            str(orphan_path),
        ]
        assert str(live_path) not in result["cleanup_candidate_pack_paths"]
        assert live_path.read_bytes() == b"live"
        assert reclaimable_path.read_bytes() == b"dead"
        assert orphan_path.read_bytes() == b"orphan"
    finally:
        db.close()
        engine.dispose()
