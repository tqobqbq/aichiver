from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.storage_lifecycle import (
    audit_artifact_storage,
    build_artifact_storage_health,
    cleanup_orphan_artifacts,
    repair_missing_artifact_storage_references,
)
from webarchiver.db.models import Artifact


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


class FakeReadableStorage(FakeStorage):
    def __init__(self, objects: dict[str, bytes]) -> None:
        super().__init__(list(objects))
        self.objects = objects
        self.read_keys: list[str] = []

    def get_bytes(self, key: str) -> bytes:
        self.read_keys.append(key)
        if key not in self.objects:
            raise FileNotFoundError(key)
        return self.objects[key]


class FakeRepairStorage(FakeReadableStorage):
    def __init__(self, objects: dict[str, bytes]) -> None:
        super().__init__(objects)
        self.written: dict[str, bytes] = {}

    def list_keys(self, prefix: str | None = None) -> list[str]:
        keys = list(self.objects) + list(self.written)
        if prefix:
            return [key for key in keys if key.startswith(prefix)]
        return keys

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None):
        self.written[key] = data
        self.objects[key] = data
        return SimpleNamespace(storage_key=key, size_bytes=len(data), content_hash=hashlib.sha256(data).hexdigest())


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
    assert result["referenced_bytes"] == 30
    assert "local_packfile_writes_rely_on_database_row_locks" in result["limitations"]
    assert "not_multi_host_object_storage" in result["limitations"]


def test_repair_missing_artifact_storage_references_copies_verified_duplicate_payload() -> None:
    payload = b"<html>same payload</html>"
    digest = hashlib.sha256(payload).hexdigest()
    source_key = f"get-artifacts/{digest[:2]}/{digest}.html"
    target_key = f"get-artifacts/{digest[:2]}/{digest}-missing.html"
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(
                id=1,
                storage_path=source_key,
                content_hash=digest,
                size_bytes=len(payload),
                is_deleted=False,
            ),
            SimpleNamespace(
                id=2,
                storage_path=target_key,
                content_hash=digest,
                size_bytes=len(payload),
                is_deleted=False,
            ),
        ],
        post_rows=[],
    )
    storage = FakeRepairStorage({source_key: payload})

    result = repair_missing_artifact_storage_references(
        db,
        storage=storage,
        prefix="get-artifacts/",
        limit=10,
        apply_repairs=True,
    )

    assert result["profile"] == "content-addressed-artifact-missing-reference-repair-executor-v1"
    assert result["apply_repairs"] is True
    assert result["missing_repairable_artifact_count"] == 1
    assert result["repair_candidate_count"] == 1
    assert result["repaired_count"] == 1
    assert result["failed_repair_count"] == 0
    assert result["repair_candidates"] == [
        {
            "artifact_kind": "artifact",
            "artifact_id": 2,
            "target_storage_key": target_key,
            "source_storage_key": source_key,
            "content_hash_prefix": digest[:16],
            "size_bytes": len(payload),
            "repair_status": "candidate",
        }
    ]
    assert storage.written[target_key] == payload
    assert result["execution_policy"]["repair_execution"] is True
    assert result["execution_policy"]["payload_bytes_read"] is True
    assert "source_payload_digest_verified_before_write" in result["limitations"]


def test_repair_missing_artifact_storage_references_dry_run_does_not_write() -> None:
    payload = b"same payload"
    digest = hashlib.sha256(payload).hexdigest()
    source_key = f"post-artifacts/{digest[:2]}/{digest}.bin"
    target_key = f"post-artifacts/{digest[:2]}/missing-{digest}.bin"
    db = _db_with_artifact_rows(
        get_rows=[],
        post_rows=[
            SimpleNamespace(
                id=1,
                storage_path=source_key,
                content_hash=digest,
                size_bytes=len(payload),
                is_deleted=False,
            ),
            SimpleNamespace(
                id=2,
                storage_path=target_key,
                content_hash=digest,
                size_bytes=len(payload),
                is_deleted=False,
            ),
        ],
    )
    storage = FakeRepairStorage({source_key: payload})

    result = repair_missing_artifact_storage_references(db, storage=storage, limit=10)

    assert result["apply_repairs"] is False
    assert result["repair_candidate_count"] == 1
    assert result["repaired_count"] == 0
    assert storage.written == {}
    assert result["execution_policy"]["dry_run"] is True
    assert result["execution_policy"]["payload_bytes_read"] is False


def test_repair_missing_artifact_storage_references_rejects_digest_mismatch_without_write() -> None:
    payload = b"source payload"
    expected_digest = hashlib.sha256(b"expected payload").hexdigest()
    source_key = f"get-artifacts/{expected_digest[:2]}/source.html"
    target_key = f"get-artifacts/{expected_digest[:2]}/target.html"
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(
                id=1,
                storage_path=source_key,
                content_hash=expected_digest,
                size_bytes=len(payload),
                is_deleted=False,
            ),
            SimpleNamespace(
                id=2,
                storage_path=target_key,
                content_hash=expected_digest,
                size_bytes=len(payload),
                is_deleted=False,
            ),
        ],
        post_rows=[],
    )
    storage = FakeRepairStorage({source_key: payload})

    result = repair_missing_artifact_storage_references(db, storage=storage, apply_repairs=True)

    assert result["repaired_count"] == 0
    assert result["failed_repair_count"] == 1
    assert result["failed_rows"][0]["error_kind"] == "source_digest_mismatch"
    assert storage.written == {}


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
    assert result["deleted_key_limit"] == 1
    assert result["deleted_key_count"] == 1
    assert result["deleted_key_truncated"] is True
    assert result["deleted_keys"] == ["get-artifacts/orphan-a.html"]
    assert result["orphan_count"] == 2
    assert result["truncated"] is True


def test_cleanup_orphan_artifacts_honors_min_age_before_deleting() -> None:
    now = datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc)
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(
                storage_path="get-artifacts/old-orphan.html",
                is_deleted=True,
                created_at=now - timedelta(days=10),
            ),
            SimpleNamespace(
                storage_path="get-artifacts/new-orphan.html",
                is_deleted=True,
                created_at=now - timedelta(minutes=5),
            ),
        ],
        post_rows=[],
    )
    storage = FakeStorage(["get-artifacts/new-orphan.html", "get-artifacts/old-orphan.html"])

    result = cleanup_orphan_artifacts(
        db,
        storage=storage,
        min_age_seconds=86_400,
        now=now,
        limit=10,
    )

    assert storage.deleted == ["get-artifacts/old-orphan.html"]
    assert result["deleted_key_limit"] == 10
    assert result["deleted_key_count"] == 1
    assert result["deleted_key_truncated"] is False
    assert result["deleted_keys"] == ["get-artifacts/old-orphan.html"]
    assert result["blocked_retention_key_limit"] == 10
    assert result["blocked_retention_key_count"] == 1
    assert result["blocked_retention_key_truncated"] is False
    assert result["blocked_retention_keys"] == ["get-artifacts/new-orphan.html"]


def test_cleanup_orphan_artifacts_marks_bounded_delete_and_retention_lists_truncated() -> None:
    now = datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc)
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(
                storage_path="get-artifacts/old-a.html",
                is_deleted=True,
                created_at=now - timedelta(days=10),
            ),
            SimpleNamespace(
                storage_path="get-artifacts/old-b.html",
                is_deleted=True,
                created_at=now - timedelta(days=10),
            ),
            SimpleNamespace(
                storage_path="get-artifacts/old-c.html",
                is_deleted=True,
                created_at=now - timedelta(days=10),
            ),
            SimpleNamespace(
                storage_path="get-artifacts/new-a.html",
                is_deleted=True,
                created_at=now - timedelta(minutes=5),
            ),
            SimpleNamespace(
                storage_path="get-artifacts/new-b.html",
                is_deleted=True,
                created_at=now - timedelta(minutes=5),
            ),
            SimpleNamespace(
                storage_path="get-artifacts/new-c.html",
                is_deleted=True,
                created_at=now - timedelta(minutes=5),
            ),
        ],
        post_rows=[],
    )
    storage = FakeStorage(
        [
            "get-artifacts/new-a.html",
            "get-artifacts/new-b.html",
            "get-artifacts/new-c.html",
            "get-artifacts/old-a.html",
            "get-artifacts/old-b.html",
            "get-artifacts/old-c.html",
        ]
    )

    result = cleanup_orphan_artifacts(
        db,
        storage=storage,
        min_age_seconds=86_400,
        now=now,
        limit=2,
    )

    assert storage.deleted == ["get-artifacts/old-a.html", "get-artifacts/old-b.html"]
    assert result["deleted_count"] == 2
    assert result["deleted_key_limit"] == 2
    assert result["deleted_key_count"] == 2
    assert result["deleted_key_truncated"] is True
    assert result["deleted_keys"] == ["get-artifacts/old-a.html", "get-artifacts/old-b.html"]
    assert result["blocked_retention_count"] == 3
    assert result["blocked_retention_key_limit"] == 2
    assert result["blocked_retention_key_count"] == 2
    assert result["blocked_retention_key_truncated"] is True
    assert result["blocked_retention_keys"] == ["get-artifacts/new-a.html", "get-artifacts/new-b.html"]
