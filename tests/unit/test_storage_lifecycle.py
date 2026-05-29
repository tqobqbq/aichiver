from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from webarchiver.application.storage_lifecycle import audit_artifact_storage, cleanup_orphan_artifacts, repair_missing_artifact_storage_references
from webarchiver.db.models import (
    GeneratedSiteCrawlerPayload,
    GetArtifact,
    PendingNetworkResponse,
    PostArtifact,
)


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


class FakePagedStorage:
    def __init__(self, page: dict[str, object]) -> None:
        self.page = page
        self.list_keys_called = False
        self.page_calls: list[dict[str, object]] = []
        self.deleted: list[str] = []

    def list_keys(self, prefix: str | None = None) -> list[str]:
        self.list_keys_called = True
        raise AssertionError("paged deletion plan must not call full list_keys")

    def list_keys_page(self, *, prefix: str | None = None, limit: int = 100, cursor: str | None = None) -> dict[str, object]:
        self.page_calls.append({"prefix": prefix, "limit": limit, "cursor": cursor})
        return self.page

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


class ObjectLockCapabilityStorage(FakeStorage):
    def __init__(self, keys: list[str], metadata_by_key: dict[str, dict[str, object]] | None = None) -> None:
        super().__init__(keys)
        self.metadata_by_key = metadata_by_key or {}
        self.metadata_requests: list[str] = []

    def backend_capability_profile(self) -> dict[str, object]:
        return {
            "profile": "artifact-storage-backend-capability-profile-v1",
            "backend": "s3-compatible",
            "object_store_profile": "s3-api",
            "s3_compatible": True,
            "retention": {
                "versioning_supported": True,
                "object_lock_supported": True,
                "lifecycle_policy_supported": True,
            },
            "inventory": {
                "scheduled_inventory_supported": True,
                "inventory_manifest_formats": ["parquet", "csv"],
            },
        }

    def object_lock_metadata(self, key: str) -> dict[str, object]:
        self.metadata_requests.append(key)
        if key not in self.metadata_by_key:
            return {
                "profile": "s3-object-lock-object-metadata-v1",
                "verification_status": "object_lock_metadata_missing",
                "object_lock_status": "missing",
                "retention_mode": None,
                "legal_hold_status": None,
                "error_kind": "object_lock_not_configured",
            }
        return self.metadata_by_key[key]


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
    pending_response_rows: list[object] | None = None,
    fixity_work_rows: list[object] | None = None,
):
    db = MagicMock()
    rows_by_model = {
        GetArtifact: get_rows,
        PostArtifact: post_rows,
        PendingNetworkResponse: pending_response_rows or [],
    }
    db.query.side_effect = lambda model: _query_with_rows(rows_by_model[model])
    return db


def _db_with_filterable_storage_rows(
    *,
    get_rows: list[object],
    post_rows: list[object],
    pending_response_rows: list[object] | None = None,
):
    rows_by_model = {
        GetArtifact: get_rows,
        PostArtifact: post_rows,
        PendingNetworkResponse: pending_response_rows or [],
    }
    db = MagicMock()

    def query_model(model: type):
        query = MagicMock()

        def filter_rows(*expressions):
            rows = rows_by_model[model]
            filtered = [
                row
                for row in rows
                if all(_storage_filter_matches(row, expression) for expression in expressions)
            ]
            filtered_query = MagicMock()
            filtered_query.all.return_value = filtered
            return filtered_query

        query.filter.side_effect = filter_rows
        query.all.side_effect = AssertionError("paged reference lookup must not load all rows")
        return query

    db.query.side_effect = query_model
    return db


def _storage_filter_matches(row: object, expression: object) -> bool:
    operator_name = getattr(getattr(expression, "operator", None), "__name__", None)
    column_name = getattr(getattr(expression, "left", None), "name", None) or getattr(getattr(expression, "left", None), "key", None)
    if operator_name == "is_false":
        return getattr(row, column_name, False) is False
    if operator_name == "in_op":
        values = getattr(getattr(expression, "right", None), "value", None)
        return getattr(row, column_name, None) in set(values or [])
    return True


def _db_with_rows_by_model(
    *,
    get_rows: list[object],
    post_rows: list[object],
    pending_response_rows: list[object] | None = None,
    approved_deletion_plans: list[object] | None = None,
):
    rows_by_model = {
        GetArtifact: get_rows,
        PostArtifact: post_rows,
        PendingNetworkResponse: pending_response_rows or [],
    }

    def query_model(model: type):
        return _query_with_rows(rows_by_model[model])

    db = MagicMock()
    db.query.side_effect = query_model
    return db


def _db_with_storage_cost_rows(
    *,
    get_rows: list[object],
    post_rows: list[object],
    pending_response_rows: list[object] | None = None,
    generated_payload_rows: list[object] | None = None,
    fixity_work_rows: list[object] | None = None,
    fixity_result_rows: list[object] | None = None,
    inventory_run_rows: list[object] | None = None,
):
    rows_by_model = {
        GetArtifact: get_rows,
        PostArtifact: post_rows,
        PendingNetworkResponse: pending_response_rows or [],
        GeneratedSiteCrawlerPayload: generated_payload_rows or [],
    }
    db = MagicMock()
    db.query.side_effect = lambda model: _query_with_rows(rows_by_model[model])
    return db


def _db_with_storage_billing_rows(
    *,
    get_rows: list[object] | None = None,
    post_rows: list[object] | None = None,
    pending_response_rows: list[object] | None = None,
    generated_payload_rows: list[object] | None = None,
    fixity_work_rows: list[object] | None = None,
    fixity_result_rows: list[object] | None = None,
    inventory_run_rows: list[object] | None = None,
    price_rows: list[object] | None = None,
    reconciliation_rows: list[object] | None = None,
    allocation_rows: list[object] | None = None,
    allocation_rule_rows: list[object] | None = None,
    invoice_line_rows: list[object] | None = None,
):
    rows_by_model = {
        GetArtifact: get_rows or [],
        PostArtifact: post_rows or [],
        PendingNetworkResponse: pending_response_rows or [],
        GeneratedSiteCrawlerPayload: generated_payload_rows or [],
    }
    db = MagicMock()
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
        pending_response_rows=[
            SimpleNamespace(body_storage_path="pending/missing.bin", body_compressed_size=12),
        ],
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
            "artifact_kind": "get",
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
    assert "pending_response_references_not_repaired" in result["limitations"]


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








def test_cleanup_orphan_artifacts_rejects_missing_approved_plan_without_deleting() -> None:
    db = _db_with_rows_by_model(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/kept.html")],
        post_rows=[],
        approved_deletion_plans=[],
    )
    storage = FakeStorage(
        [
            "get-artifacts/kept.html",
            "get-artifacts/orphan-a.html",
        ]
    )

    try:
        cleanup_orphan_artifacts(
            db,
            storage=storage,
            prefix="get-artifacts/",
            limit=10,
            required_approved_plan_id="artifact-delete-plan:missing",
        )
    except ValueError as exc:
        assert "approved deletion plan not found" in str(exc)
    else:
        raise AssertionError("Expected missing approval to block deletion")

    assert storage.deleted == []
















def test_cleanup_orphan_artifacts_with_required_plan_skips_removed_approval_ledger_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    storage = FakeStorage(["get-artifacts/orphan-a.html"])
    try:
        with pytest.raises(ValueError, match="approved deletion plan not found"):
            cleanup_orphan_artifacts(
                db,
                storage=storage,
                prefix="get-artifacts/",
                limit=10,
                required_approved_plan_id="artifact-delete-plan:missing",
            )

        assert storage.deleted == []
    finally:
        db.close()
        engine.dispose()






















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


def test_cleanup_orphan_artifacts_does_not_delete_pending_response_body_objects() -> None:
    pending_key = "pending-network-responses/0007/ab/abcdef.gzip"
    db = _db_with_artifact_rows(
        get_rows=[],
        post_rows=[],
        pending_response_rows=[
            SimpleNamespace(body_storage_path=pending_key),
        ],
    )
    storage = FakeStorage([pending_key, "pending-network-responses/orphan.gzip"])

    result = cleanup_orphan_artifacts(db, storage=storage, prefix="pending-network-responses/", limit=10)

    assert storage.deleted == ["pending-network-responses/orphan.gzip"]
    assert result["deleted_keys"] == ["pending-network-responses/orphan.gzip"]
    assert result["orphan_count"] == 1
















def _create_storage_cost_observation_sqlite_tables(connection: object) -> None:
    for table_name in ("get_artifacts", "post_artifacts"):
        connection.execute(
            text(
                f"""
                CREATE TABLE {table_name} (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    storage_path TEXT,
                    content_hash VARCHAR(64),
                    size_bytes INTEGER NOT NULL,
                    content_type_code INTEGER,
                    payload_kind VARCHAR(64),
                    payload_role VARCHAR(32),
                    payload_storage_backend VARCHAR(64),
                    payload_hash_algorithm VARCHAR(32),
                    deleted_at DATETIME,
                    is_deleted BOOLEAN NOT NULL DEFAULT 0,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
                """
            )
        )
    connection.execute(
        text(
            """
            CREATE TABLE pending_network_responses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url_id INTEGER NOT NULL,
                url TEXT NOT NULL,
                method_code INTEGER NOT NULL,
                source_capture_kind VARCHAR(16) NOT NULL,
                source_capture_id INTEGER NOT NULL,
                status_code INTEGER,
                content_type VARCHAR(255),
                headers_json JSON,
                body_bytes BLOB NOT NULL,
                body_storage_backend VARCHAR(64),
                body_storage_path TEXT,
                body_digest VARCHAR(71),
                body_compression_codec VARCHAR(32),
                body_uncompressed_size BIGINT,
                body_compressed_size BIGINT,
                body_storage_json JSON,
                used_at DATETIME,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
            )
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE TABLE generated_site_crawler_payloads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                site_crawler_id INTEGER NOT NULL,
                generated_run_id INTEGER NOT NULL,
                script_id INTEGER NOT NULL,
                source_capture_kind VARCHAR(16),
                source_capture_id INTEGER,
                idempotency_key VARCHAR(255) NOT NULL UNIQUE,
                payload_storage_key TEXT,
                payload_digest VARCHAR(71),
                payload_size_bytes INTEGER,
                payload_content_type VARCHAR(120),
                payload_kind VARCHAR(64) NOT NULL,
                payload_role VARCHAR(32) NOT NULL,
                payload_storage_backend VARCHAR(64) NOT NULL,
                payload_hash_algorithm VARCHAR(32) NOT NULL,
                content_signature_algorithm VARCHAR(64),
                content_signature VARCHAR(71),
                duplicate_of_payload_id INTEGER,
                near_duplicate_decision VARCHAR(32),
                storage_decision VARCHAR(32) NOT NULL,
                decision_reason VARCHAR(120) NOT NULL,
                template_noise_ratio FLOAT,
                source_response_digest VARCHAR(71),
                schema_version VARCHAR(64),
                selector_version VARCHAR(64),
                storage_policy_json JSON NOT NULL,
                provenance_json JSON,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
            )
            """
        )
    )












































































