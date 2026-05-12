from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.storage_lifecycle import audit_artifact_storage, cleanup_orphan_artifacts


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
    query.filter.return_value.all.return_value = rows
    return query


def _db_with_artifact_rows(*, get_rows: list[object], post_rows: list[object]):
    db = MagicMock()
    db.query.side_effect = [_query_with_rows(get_rows), _query_with_rows(post_rows)]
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
    assert result["orphan_keys"] == ["get-artifacts/orphan-a.html"]
    assert result["truncated"] is True


def test_cleanup_orphan_artifacts_deletes_only_unreferenced_storage_keys() -> None:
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

    result = cleanup_orphan_artifacts(db, storage=storage, prefix="get-artifacts/", limit=1)

    assert storage.deleted == ["get-artifacts/orphan-a.html"]
    assert result["mode"] == "delete"
    assert result["deleted_count"] == 1
    assert result["deleted_keys"] == ["get-artifacts/orphan-a.html"]
    assert result["orphan_count"] == 2
    assert result["truncated"] is True
