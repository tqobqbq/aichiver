from __future__ import annotations

from types import SimpleNamespace

from unittest.mock import MagicMock

import pytest

from aichiver.application.artifact_storage.cleanup import cleanup_orphan_artifacts

from aichiver.application.artifact_storage.health import build_artifact_storage_health

from aichiver.application.artifact_storage.inventory import audit_artifact_storage

from aichiver.db.models import Artifact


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

    result = audit_artifact_storage(
        db, storage=storage, prefix="get-artifacts/", limit=1
    )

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
            ),
            SimpleNamespace(
                storage_path="get-artifacts/missing.html",
                size_bytes=20,
            ),
        ],
        post_rows=[],
    )
    storage = FakeStorage(["get-artifacts/kept.html", "get-artifacts/orphan.html"])

    result = build_artifact_storage_health(db, storage=storage, prefix="get-artifacts/")

    assert result["profile"] == "aichiver-artifact-storage-health-v1"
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
