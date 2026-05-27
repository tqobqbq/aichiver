from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from webarchiver.application.storage_lifecycle import (
    approve_artifact_storage_deletion_plan,
    artifact_storage_backend_capability_profile,
    artifact_storage_billing_reconciliation_profile,
    artifact_storage_cost_allocation_rule_profile,
    artifact_storage_cost_allocation_profile,
    artifact_storage_cost_observation_profile,
    artifact_storage_deletion_approval_status,
    artifact_storage_deletion_plan,
    artifact_storage_deletion_plan_page,
    artifact_storage_immutable_write_policy_audit,
    artifact_storage_immutable_write_policy_audit_page,
    artifact_storage_inventory_manifest_ledger_reconciliation_profile,
    artifact_storage_inventory_manifest_profile,
    artifact_storage_inventory_audit_plan,
    artifact_storage_invoice_line_summary_profile,
    artifact_payload_contract_profile,
    artifact_storage_missing_reference_profile,
    artifact_storage_object_lock_readiness_profile,
    artifact_storage_object_lock_verification_profile,
    artifact_storage_ocfl_lifecycle_plan,
    artifact_storage_payload_fixity_sample_profile,
    artifact_storage_payload_fixity_work_item_liveness_profile,
    artifact_storage_payload_fixity_verifier_profile,
    artifact_storage_price_table_profile,
    artifact_storage_reference_profile,
    artifact_storage_wacz_fixity_inventory_plan,
    audit_artifact_storage,
    claim_next_artifact_storage_payload_fixity_work_item,
    cleanup_orphan_artifacts_for_deletion_plan_page,
    cleanup_orphan_artifacts,
    complete_artifact_storage_payload_fixity_work_item,
    enqueue_artifact_storage_payload_fixity_work_items,
    heartbeat_artifact_storage_payload_fixity_work_item,
    apply_artifact_storage_cost_allocation_rules,
    record_artifact_storage_billing_reconciliation,
    record_artifact_storage_cost_allocation,
    record_artifact_storage_cost_allocation_rule,
    record_artifact_storage_invoice_line_summary,
    record_artifact_storage_payload_fixity_result_ledger,
    record_artifact_storage_price_version,
    record_artifact_storage_inventory_manifest_run,
    reclaim_expired_artifact_storage_payload_fixity_work_items,
    repair_missing_artifact_storage_references,
    renew_artifact_storage_payload_fixity_work_item_claim,
    verify_next_artifact_storage_payload_fixity_work_item,
)
from webarchiver.db.models import (
    ArtifactStorageDeletionApproval,
    ArtifactStorageBillingReconciliation,
    ArtifactStorageCostAllocation,
    ArtifactStorageCostAllocationRule,
    ArtifactStorageFixityResult,
    ArtifactStorageFixityWorkItem,
    ArtifactStorageInventoryManifestRun,
    ArtifactStorageInvoiceLineSummary,
    ArtifactStoragePriceVersion,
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
        ArtifactStorageFixityWorkItem: fixity_work_rows or [],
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
        ArtifactStorageDeletionApproval: approved_deletion_plans or [],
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
        ArtifactStorageFixityWorkItem: fixity_work_rows or [],
        ArtifactStorageFixityResult: fixity_result_rows or [],
        ArtifactStorageInventoryManifestRun: inventory_run_rows or [],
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
        ArtifactStorageFixityWorkItem: fixity_work_rows or [],
        ArtifactStorageFixityResult: fixity_result_rows or [],
        ArtifactStorageInventoryManifestRun: inventory_run_rows or [],
        ArtifactStoragePriceVersion: price_rows or [],
        ArtifactStorageBillingReconciliation: reconciliation_rows or [],
        ArtifactStorageCostAllocation: allocation_rows or [],
        ArtifactStorageCostAllocationRule: allocation_rule_rows or [],
        ArtifactStorageInvoiceLineSummary: invoice_line_rows or [],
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


def test_artifact_storage_missing_reference_profile_finds_active_db_references_without_objects() -> None:
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(storage_path="get-artifacts/aa/present.html", size_bytes=100, is_deleted=False),
            SimpleNamespace(storage_path="get-artifacts/bb/missing.html", size_bytes=200, is_deleted=False),
            SimpleNamespace(storage_path="get-artifacts/cc/deleted.html", size_bytes=300, is_deleted=True),
        ],
        post_rows=[
            SimpleNamespace(storage_path="post-artifacts/dd/missing.bin", size_bytes=50, is_deleted=False),
        ],
        pending_response_rows=[
            SimpleNamespace(body_storage_path="pending/ee/missing.bin", body_compressed_size=25),
        ],
    )
    storage = FakeStorage(["get-artifacts/aa/present.html", "tmp/orphan.bin"])

    result = artifact_storage_missing_reference_profile(db, storage=storage, limit=10)

    assert result == {
        "profile": "s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1",
        "source": "storage_listing_joined_to_active_artifact_references",
        "storage_backend": "FakeStorage",
        "prefix": None,
        "stored_key_count": 2,
        "active_reference_count": 4,
        "distinct_referenced_storage_key_count": 4,
        "missing_reference_count": 3,
        "missing_storage_key_count": 3,
        "missing_reference_kind_counts": {"get": 1, "post": 1, "pending_response": 1},
        "missing_reference_key_limit": 10,
        "missing_reference_key_count": 3,
        "missing_reference_key_truncated": False,
        "missing_references": [
            {
                "storage_key": "get-artifacts/bb/missing.html",
                "active_reference_count": 1,
                "get_reference_count": 1,
                "post_reference_count": 0,
                "pending_response_reference_count": 0,
                "referenced_bytes": 200,
                "unknown_size_reference_count": 0,
            },
            {
                "storage_key": "pending/ee/missing.bin",
                "active_reference_count": 1,
                "get_reference_count": 0,
                "post_reference_count": 0,
                "pending_response_reference_count": 1,
                "referenced_bytes": 25,
                "unknown_size_reference_count": 0,
            },
            {
                "storage_key": "post-artifacts/dd/missing.bin",
                "active_reference_count": 1,
                "get_reference_count": 0,
                "post_reference_count": 1,
                "pending_response_reference_count": 0,
                "referenced_bytes": 50,
                "unknown_size_reference_count": 0,
            },
        ],
        "inventory_policy": {
            "reference": "s3_inventory_object_key_join_and_ozone_namespace_recon",
            "join_direction": "active_db_references_left_join_storage_inventory",
            "payload_bytes_read": False,
            "raw_urls_returned": False,
        },
        "limitations": [
            "metadata_only",
            "payload_bytes_not_read",
            "live_listing_required",
            "not_inventory_manifest_reader",
            "not_cross_page_consistent_snapshot",
            "not_payload_fixity_verification",
            "not_repair_execution",
            "raw_urls_not_returned",
        ],
    }


def test_artifact_storage_inventory_manifest_profile_joins_manifest_without_live_listing() -> None:
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(storage_path="get-artifacts/aa/present.html", size_bytes=100, is_deleted=False),
            SimpleNamespace(storage_path="get-artifacts/bb/missing.html", size_bytes=200, is_deleted=False),
        ],
        post_rows=[
            SimpleNamespace(storage_path="post-artifacts/dd/present.bin", size_bytes=50, is_deleted=False),
        ],
        pending_response_rows=[
            SimpleNamespace(body_storage_path="pending/ee/missing.bin", body_compressed_size=25),
        ],
    )
    manifest = b"\n".join(
        [
            json.dumps({"key": "get-artifacts/aa/present.html", "size": 100, "etag": "etag-a"}).encode(),
            json.dumps({"key": "post-artifacts/dd/present.bin", "size": 50}).encode(),
            json.dumps({"key": "get-artifacts/zz/orphan.html", "size": 75}).encode(),
        ]
    )
    storage = FakeReadableStorage({"inventory/daily.jsonl": manifest})

    result = artifact_storage_inventory_manifest_profile(
        db,
        storage=storage,
        manifest_key="inventory/daily.jsonl",
        manifest_format="jsonl",
        limit=10,
        complete_manifest=True,
    )

    assert storage.read_keys == ["inventory/daily.jsonl"]
    assert result["profile"] == "s3-inventory-inspired-artifact-storage-inventory-manifest-profile-v1"
    assert result["source"] == "storage_inventory_manifest_joined_to_active_artifact_references"
    assert result["inventory_manifest_format"] == "jsonl"
    assert result["manifest_row_scan_count"] == 3
    assert result["inventory_object_count"] == 3
    assert result["active_reference_count"] == 4
    assert result["referenced_inventory_key_count"] == 2
    assert result["orphan_candidate_key_count"] == 1
    assert result["orphan_candidate_keys"] == ["get-artifacts/zz/orphan.html"]
    assert result["missing_reference_key_count"] == 2
    assert result["missing_reference_keys"] == [
        "get-artifacts/bb/missing.html",
        "pending/ee/missing.bin",
    ]
    assert result["inventory_object_size_bytes_total"] == 225
    assert result["execution_policy"] == {
        "inventory_manifest_read": True,
        "live_storage_listing_read": False,
        "payload_bytes_read": False,
        "delete_execution": False,
        "repair_execution": False,
        "object_lock_verified": False,
    }
    assert "bounded_inventory_manifest_reader" in result["limitations"]
    assert "not_cross_manifest_consistent_snapshot" in result["limitations"]


def test_artifact_storage_inventory_manifest_profile_reads_csv_prefix_scope_without_missing_join() -> None:
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(storage_path="get-artifacts/aa/present.html", size_bytes=100, is_deleted=False),
            SimpleNamespace(storage_path="post-artifacts/dd/ignored.bin", size_bytes=50, is_deleted=False),
        ],
        post_rows=[],
    )
    manifest = b"Key,Size,StorageClass\nget-artifacts/aa/present.html,100,STANDARD\nget-artifacts/zz/orphan.html,75,STANDARD\npost-artifacts/dd/ignored.bin,50,STANDARD\n"
    storage = FakeReadableStorage({"inventory/daily.csv": manifest})

    result = artifact_storage_inventory_manifest_profile(
        db,
        storage=storage,
        manifest_key="inventory/daily.csv",
        manifest_format="csv",
        prefix="get-artifacts/",
        limit=1,
        complete_manifest=False,
    )

    assert result["inventory_manifest_format"] == "csv"
    assert result["prefix"] == "get-artifacts/"
    assert result["inventory_object_count"] == 2
    assert result["active_reference_count"] == 1
    assert result["orphan_candidate_key_count"] == 1
    assert result["orphan_candidate_key_truncated"] is False
    assert result["orphan_candidate_keys"] == ["get-artifacts/zz/orphan.html"]
    assert result["missing_reference_key_count"] is None
    assert result["missing_reference_keys"] == []


def test_artifact_storage_inventory_manifest_profile_rejects_oversized_manifest() -> None:
    db = _db_with_artifact_rows(get_rows=[], post_rows=[])
    storage = FakeReadableStorage({"inventory/daily.jsonl": b'{"key":"a"}\n'})

    with pytest.raises(ValueError, match="max_manifest_bytes"):
        artifact_storage_inventory_manifest_profile(
            db,
            storage=storage,
            manifest_key="inventory/daily.jsonl",
            max_manifest_bytes=1,
        )


def test_record_artifact_storage_inventory_manifest_run_writes_compact_ledger_without_raw_keys() -> None:
    manifest_key = "inventory/daily.jsonl"
    artifact_key = "get-artifacts/aa/page.html"
    missing_key = "get-artifacts/bb/missing.html"
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(storage_path=artifact_key, is_deleted=False, size_bytes=100),
            SimpleNamespace(storage_path=missing_key, is_deleted=False, size_bytes=200),
        ],
        post_rows=[],
    )
    storage = FakeReadableStorage(
        {
            manifest_key: (
                b'{"key":"get-artifacts/aa/page.html","size":100}\n'
                b'{"key":"get-artifacts/cc/orphan.html","size":50}\n'
            )
        }
    )

    result = record_artifact_storage_inventory_manifest_run(
        db,
        storage=storage,
        manifest_key=manifest_key,
        manifest_format="jsonl",
        prefix="get-artifacts/",
        limit=5,
        complete_manifest=True,
        worker_id="inventory-worker-a",
        run_id="inventory-run-1",
    )

    ledger = db.add.call_args.args[0]
    assert isinstance(ledger, ArtifactStorageInventoryManifestRun)
    assert ledger.manifest_run_key.startswith("artifact-inventory-run:")
    assert ledger.run_id == "inventory-run-1"
    assert ledger.worker_id == "inventory-worker-a"
    assert ledger.inventory_cursor.startswith("inventory-cursor:")
    assert ledger.manifest_key_hash_prefix == hashlib.sha256(manifest_key.encode("utf-8")).hexdigest()[:16]
    assert ledger.prefix_hash_prefix == hashlib.sha256(b"get-artifacts/").hexdigest()[:16]
    assert ledger.manifest_format == "jsonl"
    assert ledger.complete_manifest is True
    assert ledger.ingest_status == "recorded"
    assert ledger.inventory_object_count == 2
    assert ledger.active_reference_count == 2
    assert ledger.referenced_inventory_key_count == 1
    assert ledger.orphan_candidate_key_count == 1
    assert ledger.missing_reference_key_count == 1
    assert ledger.manifest_summary_json["raw_inventory_keys_stored"] is False
    db.commit.assert_called_once_with()
    db.refresh.assert_called_once_with(ledger)
    assert result["profile"] == "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-record-v1"
    assert result["manifest_key_hash_prefix"] == ledger.manifest_key_hash_prefix
    assert result["prefix_hash_prefix"] == ledger.prefix_hash_prefix
    assert result["inventory_cursor"] == ledger.inventory_cursor
    assert result["ledger_write_policy"]["cursor_persisted"] is True
    assert result["ledger_write_policy"]["raw_inventory_keys_stored"] is False
    assert result["execution_policy"]["inventory_manifest_ledger_write"] is True
    assert "single_manifest_ledger_record" in result["limitations"]
    serialized = json.dumps(result, sort_keys=True) + json.dumps(ledger.manifest_summary_json, sort_keys=True)
    assert manifest_key not in serialized
    assert artifact_key not in serialized
    assert missing_key not in serialized


def test_record_artifact_storage_inventory_manifest_run_skips_removed_ledger_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    storage = FakeReadableStorage({"inventory/daily.jsonl": b'{"key":"get-artifacts/aa/page.html"}\n'})
    try:
        result = record_artifact_storage_inventory_manifest_run(
            db,
            storage=storage,
            manifest_key="inventory/daily.jsonl",
            manifest_format="jsonl",
            prefix="get-artifacts/",
            complete_manifest=True,
            worker_id="inventory-worker-a",
            run_id="inventory-run-1",
        )

        assert result["ledger_status"] == "not_persisted_removed_ledger"
        assert result["ledger_table"] is None
        assert result["removed_table"] == "artifact_storage_inventory_manifest_runs"
        assert result["removed_ledger_table_query"] is False
        assert result["manifest_run_key"] is None
        assert result["run_id"] == "inventory-run-1"
        assert result["worker_id"] == "inventory-worker-a"
        assert result["manifest_format"] == "jsonl"
        assert result["ingest_status"] == "skipped_removed_ledger"
        assert result["execution_policy"]["inventory_manifest_read"] is False
        assert result["execution_policy"]["inventory_manifest_ledger_write"] is False
        assert result["execution_policy"]["removed_ledger_table_query"] is False
        assert "artifact_storage_inventory_manifest_run_ledger_removed" in result["limitations"]
        assert storage.read_keys == []
        assert "get-artifacts/aa/page.html" not in json.dumps(result, sort_keys=True)
    finally:
        db.close()
        engine.dispose()


def test_artifact_storage_inventory_manifest_ledger_reconciliation_profile_summarizes_compact_rows() -> None:
    manifest_key = "inventory/daily.jsonl"
    raw_cursor = "inventory-cursor:raw-value"
    rows = [
        SimpleNamespace(
            id=2,
            run_id="inventory-run-2",
            worker_id="worker-b",
            inventory_cursor=raw_cursor,
            manifest_key_hash=hashlib.sha256(manifest_key.encode("utf-8")).hexdigest(),
            manifest_key_hash_prefix=hashlib.sha256(manifest_key.encode("utf-8")).hexdigest()[:16],
            prefix_hash_prefix=hashlib.sha256(b"get-artifacts/").hexdigest()[:16],
            manifest_format="jsonl",
            complete_manifest=True,
            ingest_status="recorded",
            manifest_bytes_read=200,
            manifest_row_scan_count=3,
            inventory_object_count=2,
            active_reference_count=2,
            referenced_inventory_key_count=1,
            orphan_candidate_key_count=1,
            missing_reference_key_count=1,
            created_at=datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc),
        ),
        SimpleNamespace(
            id=1,
            run_id="inventory-run-1",
            worker_id="worker-a",
            inventory_cursor=raw_cursor,
            manifest_key_hash="b" * 64,
            manifest_key_hash_prefix="b" * 16,
            prefix_hash_prefix=None,
            manifest_format="csv",
            complete_manifest=False,
            ingest_status="recorded",
            manifest_bytes_read=100,
            manifest_row_scan_count=2,
            inventory_object_count=1,
            active_reference_count=1,
            referenced_inventory_key_count=1,
            orphan_candidate_key_count=0,
            missing_reference_key_count=None,
            created_at=datetime(2026, 5, 24, 11, 0, tzinfo=timezone.utc),
        ),
    ]
    query = _query_with_rows(rows)
    db = MagicMock()
    db.query.return_value = query

    result = artifact_storage_inventory_manifest_ledger_reconciliation_profile(db, limit=1)

    assert result["profile"] == (
        "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-reconciliation-profile-v1"
    )
    assert result["ledger_row_scan_limit"] == 1
    assert result["ledger_row_scan_count"] == 1
    assert result["ledger_row_truncated"] is True
    assert result["run_count"] == 1
    assert result["complete_manifest_run_count"] == 1
    assert result["distinct_inventory_cursor_count"] == 1
    assert result["duplicate_inventory_cursor_count"] == 0
    assert result["ingest_status_counts"] == {"recorded": 1}
    assert result["manifest_bytes_read_total"] == 200
    assert result["orphan_candidate_key_count_total"] == 1
    assert result["missing_reference_key_count_total"] == 1
    assert result["latest_created_at"] == "2026-05-24T12:00:00+00:00"
    assert result["ledger_policy"]["cursor_returned_as_hash_prefix"] is True
    assert result["execution_policy"]["inventory_manifest_ledger_read"] is True
    assert result["execution_policy"]["inventory_manifest_read"] is False
    assert "bounded_inventory_manifest_ledger_reconciliation_profile" in result["limitations"]
    ledger_row = result["ledger_rows"][0]
    assert ledger_row["inventory_cursor_hash_prefix"] == hashlib.sha256(raw_cursor.encode("utf-8")).hexdigest()[:16]
    assert "inventory_cursor" not in ledger_row
    serialized = json.dumps(result, sort_keys=True)
    assert manifest_key not in serialized
    assert raw_cursor not in serialized
    assert "get-artifacts/aa/page.html" not in serialized
    db.add.assert_not_called()
    db.commit.assert_not_called()
    db.refresh.assert_not_called()


def test_artifact_storage_inventory_manifest_ledger_reconciliation_profile_skips_removed_ledger_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = artifact_storage_inventory_manifest_ledger_reconciliation_profile(db, limit=10)

        assert result["ledger_status"] == "skipped_removed_ledger"
        assert result["ledger_table"] is None
        assert result["removed_table"] == "artifact_storage_inventory_manifest_runs"
        assert result["removed_ledger_table_query"] is False
        assert result["ledger_row_scan_count"] == 0
        assert result["run_count"] == 0
        assert result["ledger_rows"] == []
        assert result["execution_policy"]["inventory_manifest_ledger_read"] is False
        assert result["execution_policy"]["removed_ledger_table_query"] is False
        assert "artifact_storage_inventory_manifest_run_ledger_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_artifact_storage_inventory_manifest_ledger_reconciliation_profile_rejects_invalid_limit() -> None:
    db = MagicMock()

    with pytest.raises(ValueError, match="limit must be between 0 and 10000"):
        artifact_storage_inventory_manifest_ledger_reconciliation_profile(db, limit=-1)

    db.query.assert_not_called()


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


def test_artifact_storage_payload_fixity_sample_profile_selects_bounded_metadata_only_rows() -> None:
    selected_digest = "0" * 64
    rolling_digest = "1" * 64
    skipped_digest = "f" * 64
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(
                id=1,
                content_hash=selected_digest,
                size_bytes=512,
                content_type_code=1,
                is_deleted=False,
                storage_path="get-artifacts/00/hidden.html",
            ),
            SimpleNamespace(
                id=2,
                content_hash=skipped_digest,
                size_bytes=2048,
                content_type_code=2,
                is_deleted=False,
                storage_path="get-artifacts/ff/hidden.html",
            ),
            SimpleNamespace(
                id=3,
                content_hash="2" * 64,
                size_bytes=4096,
                content_type_code=3,
                is_deleted=True,
                storage_path="get-artifacts/22/deleted.html",
            ),
        ],
        post_rows=[
            SimpleNamespace(
                id=4,
                content_hash=rolling_digest,
                size_bytes=2_000_000,
                content_type_code=None,
                is_deleted=False,
                storage_path="post-artifacts/11/hidden.bin",
            ),
            SimpleNamespace(
                id=5,
                content_hash="not-a-digest",
                size_bytes=1,
                content_type_code=None,
                is_deleted=False,
                storage_path="post-artifacts/bad/hidden.bin",
            ),
        ],
    )

    result = artifact_storage_payload_fixity_sample_profile(
        db,
        daily_sample_rate=1.0,
        rolling_rescan_interval_days=1,
        sample_day="2026-05-23",
        sample_seed="unit-test-seed",
        digest_prefix_length=8,
        limit=1,
    )

    assert result["profile"] == "bagit-warcio-inspired-payload-fixity-sample-profile-v1"
    assert result["source"] == "active_content_addressed_artifact_metadata"
    assert result["sample_day"] == "2026-05-23"
    assert result["active_payload_reference_count"] == 3
    assert result["distinct_payload_digest_count"] == 3
    assert result["eligible_sample_count"] == 3
    assert result["sample_row_limit"] == 1
    assert result["sample_row_count"] == 1
    assert result["sample_row_truncated"] is True
    assert result["sample_rows"] == [
        {
            "artifact_kind": "get",
            "artifact_id": 1,
            "payload_digest_prefix": "00000000",
            "content_length_bucket": "lt_1KiB",
            "content_type_bucket": "content_type_code:1",
            "storage_backend": "artifact_storage",
            "sample_score_bucket": result["sample_rows"][0]["sample_score_bucket"],
            "sample_reasons": ["daily_random_sample", "rolling_rescan_window"],
            "fixity_status": "selected_for_future_payload_read",
        }
    ]
    assert result["manifest_policy"] == {
        "reference": "bagit_manifest_sha256_and_warc_payload_digest_fixity",
        "selection_model": "deterministic_daily_sample_plus_even_rolling_rescan",
        "payload_read_policy": "future_worker_reads_bounded_selected_payloads_only",
        "digest_algorithm": "sha256",
        "raw_urls_returned": False,
        "payload_bytes_returned": False,
        "artifact_paths_returned": False,
    }
    assert "payload_bytes_not_read" in result["limitations"]
    assert "artifact_paths_not_returned" in result["limitations"]
    assert "hidden" not in json.dumps(result)


def test_artifact_storage_payload_fixity_sample_profile_rejects_invalid_inputs_without_querying() -> None:
    db = MagicMock()

    invalid_kwargs = [
        {"daily_sample_rate": -0.1},
        {"daily_sample_rate": 1.1},
        {"rolling_rescan_interval_days": 0},
        {"sample_day": "not-a-date"},
        {"sample_seed": ""},
        {"digest_prefix_length": 7},
        {"digest_prefix_length": 65},
        {"limit": -1},
    ]
    for kwargs in invalid_kwargs:
        try:
            artifact_storage_payload_fixity_sample_profile(db, **kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {kwargs}")

    db.query.assert_not_called()


def test_enqueue_artifact_storage_payload_fixity_work_items_writes_compact_queue_rows() -> None:
    db = _db_with_artifact_rows(get_rows=[], post_rows=[])
    due_at = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    profile = {
        "profile": "bagit-warcio-inspired-payload-fixity-sample-profile-v1",
        "sample_day": "2026-05-24",
        "sample_seed_hash_prefix": "abcdef0123456789",
        "eligible_sample_count": 2,
        "sample_row_count": 2,
        "sample_rows": [
            {
                "artifact_kind": "get",
                "artifact_id": 7,
                "payload_digest_prefix": "a" * 16,
                "content_length_bucket": "lt_1KiB",
                "content_type_bucket": "text/html",
                "storage_backend": "artifact_storage",
                "sample_score_bucket": "lt_0_01",
                "sample_reasons": ["daily_random_sample"],
                "fixity_status": "selected_for_future_payload_read",
            },
            {
                "artifact_kind": "post",
                "artifact_id": 8,
                "payload_digest_prefix": "b" * 16,
                "content_length_bucket": "lt_1MiB",
                "content_type_bucket": "application/octet-stream",
                "storage_backend": "artifact_storage",
                "sample_score_bucket": "gte_0_1",
                "sample_reasons": ["rolling_rescan_window"],
                "fixity_status": "selected_for_future_payload_read",
            },
        ],
    }

    result = enqueue_artifact_storage_payload_fixity_work_items(
        db,
        profile,
        worker_id=" fixity-sample-worker-a ",
        enqueue_run_id=" fixity-enqueue-1 ",
        max_attempts=5,
        next_attempt_at=due_at,
    )

    assert result["profile"] == "artifact-storage-payload-fixity-work-queue-enqueue-v1"
    assert result["work_item_table"] == "artifact_storage_fixity_work_items"
    assert result["enqueue_run_id"] == "fixity-enqueue-1"
    assert result["worker_id"] == "fixity-sample-worker-a"
    assert result["enqueued_work_item_count"] == 2
    assert result["skipped_existing_work_item_count"] == 0
    assert result["work_item_status_counts"] == {"pending": 2, "already_queued": 0}
    assert result["execution_policy"]["durable_work_queue_write"] is True
    assert result["execution_policy"]["payload_bytes_read"] is False
    assert "durable_work_queue_enqueue_only" in result["limitations"]
    assert "not_payload_fixity_queue_consumer" in result["limitations"]
    assert db.add.call_count == 2
    first_row = db.add.call_args_list[0].args[0]
    second_row = db.add.call_args_list[1].args[0]
    assert isinstance(first_row, ArtifactStorageFixityWorkItem)
    assert first_row.enqueue_run_id == "fixity-enqueue-1"
    assert first_row.enqueue_worker_id == "fixity-sample-worker-a"
    assert first_row.sample_day == "2026-05-24"
    assert first_row.artifact_kind == "get"
    assert first_row.artifact_id == 7
    assert first_row.status == "pending"
    assert first_row.max_attempts == 5
    assert first_row.next_attempt_at == due_at
    assert first_row.expected_digest_prefix == "a" * 16
    assert first_row.work_item_json["payload_digest_prefix"] == "a" * 16
    assert second_row.artifact_kind == "post"
    assert second_row.expected_content_length_bucket == "lt_1MiB"
    db.flush.assert_called_once_with()
    serialized = json.dumps(result, sort_keys=True)
    assert "get-artifacts" not in serialized
    assert "post-artifacts" not in serialized


def test_enqueue_artifact_storage_payload_fixity_work_items_rejects_invalid_profile() -> None:
    db = MagicMock()

    with pytest.raises(ValueError, match="sample_profile must be"):
        enqueue_artifact_storage_payload_fixity_work_items(db, {"profile": "other"})

    db.add.assert_not_called()


def test_claim_next_artifact_storage_payload_fixity_work_item_claims_pending_row_without_payload_read() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:abc",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=7,
        expected_digest_prefix="a" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by=None,
        claim_token_hash=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    db = _db_with_artifact_rows(get_rows=[], post_rows=[], fixity_work_rows=[row])

    result = claim_next_artifact_storage_payload_fixity_work_item(
        db,
        worker_id=" fixity-worker-a ",
        visibility_timeout_seconds=120,
        now=now,
    )

    assert result["profile"] == "artifact-storage-payload-fixity-work-item-claim-next-v1"
    assert result["claim_next_result"] == "claimed"
    assert result["work_item_id"] == 11
    assert result["worker_id"] == "fixity-worker-a"
    assert result["visibility_timeout_seconds"] == 120
    assert isinstance(result["claim_token"], str)
    assert result["claim_token_hash_prefix"] == row.claim_token_hash[:16]
    assert result["execution_policy"]["claim_next_only"] is True
    assert result["execution_policy"]["payload_bytes_read"] is False
    assert "claim_token_returned_once" in result["limitations"]
    assert "claim_token_hash_only_persisted" in result["limitations"]
    assert row.status == "claimed"
    assert row.claimed_by == "fixity-worker-a"
    assert row.lease_expires_at == now + timedelta(seconds=120)
    assert row.attempt_count == 1
    assert result["claim_token"] not in json.dumps(row.work_item_json, sort_keys=True)
    assert "get-artifacts" not in json.dumps(result, sort_keys=True)
    db.flush.assert_called_once_with()


def test_claim_next_artifact_storage_payload_fixity_work_item_returns_idle_when_empty() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    db = _db_with_artifact_rows(get_rows=[], post_rows=[], fixity_work_rows=[])

    result = claim_next_artifact_storage_payload_fixity_work_item(
        db,
        worker_id="fixity-worker-a",
        visibility_timeout_seconds=120,
        now=now,
    )

    assert result["claim_next_result"] == "no_pending_work_item"
    assert result["claim_token"] is None
    assert result["work_item"] is None
    db.flush.assert_not_called()


def test_complete_artifact_storage_payload_fixity_work_item_completes_token_checked_claim() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    claim_token = "claim-token-1"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:abc",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=7,
        expected_digest_prefix="a" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-a",
        claim_token_hash=claim_token_hash,
        lease_expires_at=now + timedelta(seconds=120),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    db = _db_with_artifact_rows(get_rows=[], post_rows=[], fixity_work_rows=[row])

    result = complete_artifact_storage_payload_fixity_work_item(
        db,
        work_item_id=11,
        worker_id="fixity-worker-a",
        claim_token=claim_token,
        completion_status="completed",
        result_status="verified",
        now=now,
    )

    assert result["profile"] == "artifact-storage-payload-fixity-work-item-completion-v1"
    assert result["completion_result"] == "completed"
    assert result["completion_status"] == "completed"
    assert result["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert result["execution_policy"]["completion_only"] is True
    assert result["execution_policy"]["payload_bytes_read"] is False
    assert "claim_token_hash_only_verified" in result["limitations"]
    assert row.status == "completed"
    assert row.claimed_by is None
    assert row.claim_token_hash is None
    assert row.lease_expires_at is None
    assert row.last_result_status == "verified"
    assert row.last_error_kind is None
    assert result["claim_token_hash_prefix"] in json.dumps(row.work_item_json, sort_keys=True)
    assert claim_token not in json.dumps(row.work_item_json, sort_keys=True)
    assert "get-artifacts" not in json.dumps(result, sort_keys=True)
    db.flush.assert_called_once_with()


def test_complete_artifact_storage_payload_fixity_work_item_requeues_retry_until_attempts_exhausted() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    claim_token = "claim-token-1"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:abc",
        sample_day="2026-05-24",
        artifact_kind="post",
        artifact_id=8,
        expected_digest_prefix="b" * 16,
        expected_content_length_bucket="lt_1MiB",
        content_type_bucket="application/octet-stream",
        sample_score_bucket="gte_0_1",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-a",
        claim_token_hash=claim_token_hash,
        lease_expires_at=now + timedelta(seconds=120),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    db = _db_with_artifact_rows(get_rows=[], post_rows=[], fixity_work_rows=[row])

    result = complete_artifact_storage_payload_fixity_work_item(
        db,
        work_item_id=11,
        worker_id="fixity-worker-a",
        claim_token=claim_token,
        completion_status="retry",
        result_status="read_error",
        error_kind="TimeoutError",
        retry_delay_seconds=60,
        now=now,
    )

    assert result["completion_result"] == "pending"
    assert row.status == "pending"
    assert row.next_attempt_at == now + timedelta(seconds=60)
    assert row.claimed_by is None
    assert row.claim_token_hash is None
    assert row.last_result_status == "read_error"
    assert row.last_error_kind == "TimeoutError"
    db.flush.assert_called_once_with()


def test_complete_artifact_storage_payload_fixity_work_item_rejects_token_mismatch_without_mutation() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:abc",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=7,
        expected_digest_prefix="a" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-a",
        claim_token_hash=hashlib.sha256(b"expected").hexdigest(),
        lease_expires_at=now + timedelta(seconds=120),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    db = _db_with_artifact_rows(get_rows=[], post_rows=[], fixity_work_rows=[row])

    result = complete_artifact_storage_payload_fixity_work_item(
        db,
        work_item_id=11,
        worker_id="fixity-worker-a",
        claim_token="wrong",
        completion_status="completed",
        now=now,
    )

    assert result["completion_result"] == "claim_token_mismatch"
    assert row.status == "claimed"
    assert row.claimed_by == "fixity-worker-a"
    assert row.claim_token_hash == hashlib.sha256(b"expected").hexdigest()
    db.flush.assert_not_called()


def test_renew_artifact_storage_payload_fixity_work_item_claim_extends_token_checked_lease() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    claim_token = "claim-token-1"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:abc",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=7,
        expected_digest_prefix="a" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-a",
        claim_token_hash=claim_token_hash,
        lease_expires_at=now + timedelta(seconds=120),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    db = _db_with_artifact_rows(get_rows=[], post_rows=[], fixity_work_rows=[row])

    result = renew_artifact_storage_payload_fixity_work_item_claim(
        db,
        work_item_id=11,
        worker_id=" fixity-worker-a ",
        claim_token=claim_token,
        visibility_timeout_seconds=300,
        now=now,
    )

    assert result["profile"] == "artifact-storage-payload-fixity-work-item-claim-renewal-v1"
    assert result["renewal_result"] == "renewed"
    assert result["work_item_id"] == 11
    assert result["worker_id"] == "fixity-worker-a"
    assert result["visibility_timeout_seconds"] == 300
    assert result["lease_expires_at"] == (now + timedelta(seconds=300)).isoformat()
    assert result["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert result["execution_policy"]["renewal_only"] is True
    assert result["execution_policy"]["payload_bytes_read"] is False
    assert "claim_token_hash_only_verified" in result["limitations"]
    assert "not_background_heartbeat_loop" in result["limitations"]
    assert row.status == "claimed"
    assert row.claimed_by == "fixity-worker-a"
    assert row.lease_expires_at == now + timedelta(seconds=300)
    assert row.claim_token_hash == claim_token_hash
    assert result["claim_token_hash_prefix"] in json.dumps(row.work_item_json, sort_keys=True)
    assert claim_token not in json.dumps(result, sort_keys=True)
    assert claim_token not in json.dumps(row.work_item_json, sort_keys=True)
    db.flush.assert_called_once_with()


def test_renew_artifact_storage_payload_fixity_work_item_claim_rejects_token_mismatch_without_mutation() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    original_lease_expires_at = now + timedelta(seconds=120)
    row = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:abc",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=7,
        expected_digest_prefix="a" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-a",
        claim_token_hash=hashlib.sha256(b"expected").hexdigest(),
        lease_expires_at=original_lease_expires_at,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    db = _db_with_artifact_rows(get_rows=[], post_rows=[], fixity_work_rows=[row])

    result = renew_artifact_storage_payload_fixity_work_item_claim(
        db,
        work_item_id=11,
        worker_id="fixity-worker-a",
        claim_token="wrong",
        visibility_timeout_seconds=300,
        now=now,
    )

    assert result["renewal_result"] == "claim_token_mismatch"
    assert result["lease_expires_at"] == original_lease_expires_at.isoformat()
    assert row.status == "claimed"
    assert row.lease_expires_at == original_lease_expires_at
    assert row.claim_token_hash == hashlib.sha256(b"expected").hexdigest()
    db.flush.assert_not_called()


def test_renew_artifact_storage_payload_fixity_work_item_claim_rejects_expired_lease_without_mutation() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    claim_token = "claim-token-1"
    expired_at = now - timedelta(seconds=1)
    row = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:abc",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=7,
        expected_digest_prefix="a" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-a",
        claim_token_hash=hashlib.sha256(claim_token.encode("utf-8")).hexdigest(),
        lease_expires_at=expired_at,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    db = _db_with_artifact_rows(get_rows=[], post_rows=[], fixity_work_rows=[row])

    result = renew_artifact_storage_payload_fixity_work_item_claim(
        db,
        work_item_id=11,
        worker_id="fixity-worker-a",
        claim_token=claim_token,
        visibility_timeout_seconds=300,
        now=now,
    )

    assert result["renewal_result"] == "claim_expired"
    assert result["lease_expires_at"] == expired_at.isoformat()
    assert row.lease_expires_at == expired_at
    db.flush.assert_not_called()


def test_heartbeat_artifact_storage_payload_fixity_work_item_records_compact_progress_without_renewal() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    claim_token = "claim-token-1"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    lease_expires_at = now + timedelta(seconds=120)
    row = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:abc",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=7,
        expected_digest_prefix="a" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-a",
        claim_token_hash=claim_token_hash,
        lease_expires_at=lease_expires_at,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    db = _db_with_artifact_rows(get_rows=[], post_rows=[], fixity_work_rows=[row])

    result = heartbeat_artifact_storage_payload_fixity_work_item(
        db,
        work_item_id=11,
        worker_id=" fixity-worker-a ",
        claim_token=claim_token,
        worker_stage="reading_payload",
        progress_summary={
            "bytes_read": 1024,
            "storage_url": "https://private.example/object",
            "note": "bounded verifier",
        },
        now=now,
    )

    assert result["profile"] == "artifact-storage-payload-fixity-work-item-heartbeat-v1"
    assert result["heartbeat_result"] == "recorded"
    assert result["worker_id"] == "fixity-worker-a"
    assert result["worker_stage"] == "reading_payload"
    assert result["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert result["execution_policy"]["heartbeat_only"] is True
    assert result["execution_policy"]["lease_renewal"] is False
    assert "claim_token_hash_only_verified" in result["limitations"]
    assert "not_claim_renewal" in result["limitations"]
    assert row.lease_expires_at == lease_expires_at
    assert row.work_item_json["last_heartbeat"]["worker_stage"] == "reading_payload"
    assert row.work_item_json["last_heartbeat"]["progress_summary"] == {
        "bytes_read": 1024,
        "note": "bounded verifier",
    }
    assert claim_token not in json.dumps(result, sort_keys=True)
    assert claim_token not in json.dumps(row.work_item_json, sort_keys=True)
    assert "private.example" not in json.dumps(row.work_item_json, sort_keys=True)
    db.flush.assert_called_once_with()


def test_heartbeat_artifact_storage_payload_fixity_work_item_rejects_bad_token_without_mutation() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    original_json = {"profile": "artifact-storage-payload-fixity-work-item-row-v1"}
    row = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:abc",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=7,
        expected_digest_prefix="a" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-a",
        claim_token_hash=hashlib.sha256(b"expected").hexdigest(),
        lease_expires_at=now + timedelta(seconds=120),
        last_result_status=None,
        last_error_kind=None,
        work_item_json=dict(original_json),
    )
    db = _db_with_artifact_rows(get_rows=[], post_rows=[], fixity_work_rows=[row])

    result = heartbeat_artifact_storage_payload_fixity_work_item(
        db,
        work_item_id=11,
        worker_id="fixity-worker-a",
        claim_token="wrong",
        worker_stage="reading_payload",
        now=now,
    )

    assert result["heartbeat_result"] == "claim_token_mismatch"
    assert row.work_item_json == original_json
    db.flush.assert_not_called()


def test_artifact_storage_payload_fixity_work_item_liveness_profile_summarizes_heartbeat_pressure() -> None:
    now = datetime(2026, 5, 24, 12, 5, tzinfo=timezone.utc)
    active_row = SimpleNamespace(
        id=10,
        queue_key="artifact-fixity-work:active",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=6,
        expected_digest_prefix="0" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-a",
        claim_token_hash=hashlib.sha256(b"active").hexdigest(),
        lease_expires_at=now + timedelta(seconds=120),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={
            "last_heartbeat": {
                "heartbeat_at": (now - timedelta(seconds=30)).isoformat(),
                "worker_stage": "reading_payload",
            },
        },
    )
    stale_row = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:stale",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=7,
        expected_digest_prefix="a" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-a",
        claim_token_hash=hashlib.sha256(b"stale").hexdigest(),
        lease_expires_at=now + timedelta(seconds=60),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={
            "last_heartbeat": {
                "heartbeat_at": (now - timedelta(seconds=240)).isoformat(),
                "worker_stage": "writing_result",
            },
        },
    )
    missing_row = SimpleNamespace(
        id=12,
        queue_key="artifact-fixity-work:missing",
        sample_day="2026-05-24",
        artifact_kind="post",
        artifact_id=8,
        expected_digest_prefix="b" * 16,
        expected_content_length_bucket="lt_1MiB",
        content_type_bucket="application/octet-stream",
        sample_score_bucket="gte_0_1",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-b",
        claim_token_hash=hashlib.sha256(b"missing").hexdigest(),
        lease_expires_at=now + timedelta(seconds=60),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={},
    )
    expired_row = SimpleNamespace(
        id=13,
        queue_key="artifact-fixity-work:expired",
        sample_day="2026-05-24",
        artifact_kind="post",
        artifact_id=9,
        expected_digest_prefix="c" * 16,
        expected_content_length_bucket="lt_1MiB",
        content_type_bucket="application/octet-stream",
        sample_score_bucket="gte_0_1",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-c",
        claim_token_hash=hashlib.sha256(b"expired").hexdigest(),
        lease_expires_at=now - timedelta(seconds=1),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={},
    )
    db = _db_with_artifact_rows(
        get_rows=[],
        post_rows=[],
        fixity_work_rows=[active_row, stale_row, missing_row, expired_row],
    )

    result = artifact_storage_payload_fixity_work_item_liveness_profile(
        db,
        heartbeat_stale_after_seconds=120,
        limit=50,
        now=now,
    )

    assert result["profile"] == "artifact-storage-payload-fixity-work-item-liveness-profile-v1"
    assert result["claimed_work_item_scan_count"] == 4
    assert result["liveness_status_counts"] == {
        "active_heartbeat": 1,
        "stale_heartbeat": 1,
        "missing_heartbeat": 1,
        "expired_lease": 1,
    }
    assert result["worker_claim_counts"] == {
        "fixity-worker-a": 2,
        "fixity-worker-b": 1,
        "fixity-worker-c": 1,
    }
    assert result["heartbeat_stage_counts"] == {"reading_payload": 1, "writing_result": 1}
    assert result["claimed_work_items"][0]["claim_token_hash_prefix"] == hashlib.sha256(b"active").hexdigest()[:16]
    assert result["execution_policy"]["metadata_only"] is True
    assert "metadata_only_liveness_profile" in result["limitations"]
    assert "not_reclaim_execution" in result["limitations"]
    assert "not_claim_renewal" in result["limitations"]


def test_reclaim_expired_artifact_storage_payload_fixity_work_items_requeues_and_dead_letters() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    active_row = SimpleNamespace(
        id=10,
        queue_key="artifact-fixity-work:active",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=6,
        expected_digest_prefix="0" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-live",
        claim_token_hash=hashlib.sha256(b"active").hexdigest(),
        lease_expires_at=now + timedelta(seconds=30),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    reclaimable_row = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:reclaim",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=7,
        expected_digest_prefix="a" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-a",
        claim_token_hash=hashlib.sha256(b"expired").hexdigest(),
        lease_expires_at=now - timedelta(seconds=1),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    exhausted_row = SimpleNamespace(
        id=12,
        queue_key="artifact-fixity-work:exhausted",
        sample_day="2026-05-24",
        artifact_kind="post",
        artifact_id=8,
        expected_digest_prefix="b" * 16,
        expected_content_length_bucket="lt_1MiB",
        content_type_bucket="application/octet-stream",
        sample_score_bucket="gte_0_1",
        status="claimed",
        attempt_count=3,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-b",
        claim_token_hash=hashlib.sha256(b"exhausted").hexdigest(),
        lease_expires_at=now - timedelta(seconds=5),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    db = _db_with_artifact_rows(
        get_rows=[],
        post_rows=[],
        fixity_work_rows=[active_row, reclaimable_row, exhausted_row],
    )

    result = reclaim_expired_artifact_storage_payload_fixity_work_items(
        db,
        worker_id=" reclaim-worker-a ",
        limit=10,
        retry_delay_seconds=60,
        now=now,
    )

    assert result["profile"] == "artifact-storage-payload-fixity-work-item-expired-claim-reclaim-v1"
    assert result["worker_id"] == "reclaim-worker-a"
    assert result["expired_claim_scan_count"] == 3
    assert result["reclaimed_work_item_count"] == 1
    assert result["dead_lettered_work_item_count"] == 1
    assert result["skipped_active_lease_count"] == 1
    assert result["execution_policy"]["expired_claim_reclaim"] is True
    assert result["execution_policy"]["payload_bytes_read"] is False
    assert "bounded_expired_claim_reclaim" in result["limitations"]
    assert "not_claim_renewal" in result["limitations"]
    assert active_row.status == "claimed"
    assert active_row.claimed_by == "fixity-worker-live"
    assert reclaimable_row.status == "pending"
    assert reclaimable_row.claimed_by is None
    assert reclaimable_row.claim_token_hash is None
    assert reclaimable_row.lease_expires_at is None
    assert reclaimable_row.next_attempt_at == now + timedelta(seconds=60)
    assert reclaimable_row.last_result_status == "claim_expired_reclaimed"
    assert reclaimable_row.last_error_kind == "claim_expired"
    assert exhausted_row.status == "failed"
    assert exhausted_row.claimed_by is None
    assert exhausted_row.last_result_status == "claim_expired_retry_exhausted"
    assert result["reclaimed_work_items"][0]["claim_token_hash_prefix"] is None
    assert result["dead_lettered_work_items"][0]["status"] == "failed"
    serialized = json.dumps(result, sort_keys=True)
    assert "get-artifacts" not in serialized
    assert hashlib.sha256(b"expired").hexdigest() not in serialized
    assert hashlib.sha256(b"exhausted").hexdigest() not in serialized
    db.flush.assert_called_once_with()


def test_reclaim_expired_artifact_storage_payload_fixity_work_items_returns_idle_without_mutation() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    active_row = SimpleNamespace(
        id=10,
        queue_key="artifact-fixity-work:active",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=6,
        expected_digest_prefix="0" * 16,
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="fixity-worker-live",
        claim_token_hash=hashlib.sha256(b"active").hexdigest(),
        lease_expires_at=now + timedelta(seconds=30),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    db = _db_with_artifact_rows(get_rows=[], post_rows=[], fixity_work_rows=[active_row])

    result = reclaim_expired_artifact_storage_payload_fixity_work_items(
        db,
        worker_id="reclaim-worker-a",
        now=now,
    )

    assert result["reclaimed_work_item_count"] == 0
    assert result["dead_lettered_work_item_count"] == 0
    assert result["skipped_active_lease_count"] == 1
    assert active_row.status == "claimed"
    db.flush.assert_not_called()


def test_verify_next_artifact_storage_payload_fixity_work_item_consumes_queue_and_writes_result_ledger() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    body = b"payload"
    digest = hashlib.sha256(body).hexdigest()
    storage_key = "get-artifacts/hidden/payload.html"
    work_item = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:abc",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=7,
        expected_digest_prefix=digest[:16],
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by=None,
        claim_token_hash=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    artifact = SimpleNamespace(
        id=7,
        content_hash=digest,
        size_bytes=len(body),
        content_type_code=1,
        is_deleted=False,
        storage_path=storage_key,
    )
    db = _db_with_artifact_rows(get_rows=[artifact], post_rows=[], fixity_work_rows=[work_item])
    ledger_writer = MagicMock(
        return_value={"profile": "artifact-storage-payload-fixity-result-ledger-write-v1", "inserted_result_count": 1}
    )
    storage = FakeReadableStorage({storage_key: body})

    result = verify_next_artifact_storage_payload_fixity_work_item(
        db,
        storage=storage,
        worker_id=" fixity-consumer-a ",
        visibility_timeout_seconds=120,
        max_payload_bytes=1024,
        digest_prefix_length=16,
        retry_delay_seconds=60,
        now=now,
        result_ledger_writer_fn=ledger_writer,
    )

    assert result["profile"] == "artifact-storage-payload-fixity-work-item-verifier-run-v1"
    assert result["queue_consumer_result"] == "verified_work_item"
    assert result["work_item_id"] == 11
    assert result["verification_status_counts"] == {"verified": 1}
    assert result["payload_bytes_read_total"] == len(body)
    assert result["result_ledger_write_count"] == 1
    assert result["execution_policy"]["queue_consumer"] is True
    assert result["execution_policy"]["worker_heartbeat_write"] is True
    assert result["execution_policy"]["payload_bytes_read"] is True
    assert "single_work_item_queue_consumer" in result["limitations"]
    assert "inline_claim_heartbeat_only" in result["limitations"]
    assert "not_repair_executor" in result["limitations"]
    assert result["heartbeat"]["heartbeat_result"] == "recorded"
    assert result["heartbeat"]["worker_stage"] == "reading_payload"
    assert result["heartbeat"]["claim_token_hash_prefix"] is not None
    assert result["claim_next"]["claim_token"] is None
    assert result["completion"]["completion_result"] == "completed"
    assert work_item.status == "completed"
    assert work_item.claimed_by is None
    assert work_item.claim_token_hash is None
    assert work_item.last_result_status == "verified"
    assert storage.read_keys == [storage_key]
    ledger_writer.assert_called_once()
    ledger_profile = ledger_writer.call_args.args[1]
    assert ledger_profile["source"] == "artifact_storage_fixity_work_item_queue_plus_storage_bytes"
    assert ledger_profile["sample_rows"][0]["verification_status"] == "verified"
    serialized = json.dumps(result, sort_keys=True)
    assert result["heartbeat"]["claim_token_hash_prefix"] in json.dumps(work_item.work_item_json, sort_keys=True)
    assert "get-artifacts" not in serialized
    assert storage_key not in serialized


def test_verify_next_artifact_storage_payload_fixity_work_item_retries_read_error() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    digest = hashlib.sha256(b"payload").hexdigest()
    storage_key = "get-artifacts/hidden/payload.html"
    work_item = SimpleNamespace(
        id=11,
        queue_key="artifact-fixity-work:abc",
        sample_day="2026-05-24",
        artifact_kind="get",
        artifact_id=7,
        expected_digest_prefix=digest[:16],
        expected_content_length_bucket="lt_1KiB",
        content_type_bucket="text/html",
        sample_score_bucket="lt_0_01",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by=None,
        claim_token_hash=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "artifact-storage-payload-fixity-work-item-row-v1"},
    )
    artifact = SimpleNamespace(
        id=7,
        content_hash=digest,
        size_bytes=7,
        content_type_code=1,
        is_deleted=False,
        storage_path=storage_key,
    )

    class BrokenStorage(FakeReadableStorage):
        def get_bytes(self, key: str) -> bytes:
            self.read_keys.append(key)
            raise TimeoutError("slow")

    db = _db_with_artifact_rows(get_rows=[artifact], post_rows=[], fixity_work_rows=[work_item])
    result = verify_next_artifact_storage_payload_fixity_work_item(
        db,
        storage=BrokenStorage({}),
        worker_id="fixity-consumer-a",
        visibility_timeout_seconds=120,
        max_payload_bytes=1024,
        retry_delay_seconds=60,
        now=now,
        result_ledger_writer_fn=MagicMock(
            return_value={"profile": "artifact-storage-payload-fixity-result-ledger-write-v1", "inserted_result_count": 1}
        ),
    )

    assert result["verification_status_counts"] == {"read_error": 1}
    assert result["heartbeat"]["heartbeat_result"] == "recorded"
    assert result["completion"]["completion_result"] == "pending"
    assert work_item.status == "pending"
    assert work_item.next_attempt_at == now + timedelta(seconds=60)
    assert work_item.last_result_status == "read_error"
    assert work_item.last_error_kind == "TimeoutError"


def test_verify_next_artifact_storage_payload_fixity_work_item_returns_idle_when_no_work() -> None:
    now = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
    db = _db_with_artifact_rows(get_rows=[], post_rows=[], fixity_work_rows=[])
    result = verify_next_artifact_storage_payload_fixity_work_item(
        db,
        storage=FakeReadableStorage({}),
        worker_id="fixity-consumer-a",
        now=now,
        result_ledger_writer_fn=MagicMock(),
    )

    assert result["queue_consumer_result"] == "idle"
    assert result["payload_bytes_read_total"] == 0
    assert result["result_ledger_write_count"] == 0
    assert result["claim_next"]["claim_next_result"] == "no_pending_work_item"


def test_artifact_storage_payload_fixity_verifier_profile_reads_bounded_payload_bytes() -> None:
    verified_body = b"ok"
    mismatch_expected_body = b"expected"
    mismatch_actual_body = b"actual"
    large_body = b"too-large"
    missing_body = b"missing"
    verified_digest = hashlib.sha256(verified_body).hexdigest()
    mismatch_digest = hashlib.sha256(mismatch_expected_body).hexdigest()
    large_digest = hashlib.sha256(large_body).hexdigest()
    missing_digest = hashlib.sha256(missing_body).hexdigest()
    verified_key = "get-artifacts/hidden/verified.html"
    mismatch_key = "post-artifacts/hidden/mismatch.bin"
    large_key = "get-artifacts/hidden/large.html"
    missing_key = "post-artifacts/hidden/missing.bin"
    storage = FakeReadableStorage(
        {
            verified_key: verified_body,
            mismatch_key: mismatch_actual_body,
            large_key: large_body,
        }
    )
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(
                id=1,
                content_hash=verified_digest,
                size_bytes=len(verified_body),
                content_type_code=1,
                is_deleted=False,
                storage_path=verified_key,
            ),
            SimpleNamespace(
                id=3,
                content_hash=large_digest,
                size_bytes=999,
                content_type_code=2,
                is_deleted=False,
                storage_path=large_key,
            ),
        ],
        post_rows=[
            SimpleNamespace(
                id=2,
                content_hash=mismatch_digest,
                size_bytes=len(mismatch_expected_body),
                content_type_code=None,
                is_deleted=False,
                storage_path=mismatch_key,
            ),
            SimpleNamespace(
                id=4,
                content_hash=missing_digest,
                size_bytes=len(missing_body),
                content_type_code=None,
                is_deleted=False,
                storage_path=missing_key,
            ),
        ],
    )

    result = artifact_storage_payload_fixity_verifier_profile(
        db,
        storage=storage,
        daily_sample_rate=1.0,
        rolling_rescan_interval_days=1,
        sample_day="2026-05-23",
        sample_seed="unit-test-verifier-seed",
        digest_prefix_length=8,
        limit=4,
        max_payload_bytes=10,
    )

    assert result["profile"] == "bagit-warcio-inspired-payload-fixity-verifier-profile-v1"
    assert result["source"] == "active_content_addressed_artifact_metadata_plus_storage_bytes"
    assert result["sample_day"] == "2026-05-23"
    assert result["active_payload_reference_count"] == 4
    assert result["distinct_payload_digest_count"] == 4
    assert result["eligible_verification_count"] == 4
    assert result["selected_verification_count"] == 4
    assert result["sample_row_limit"] == 4
    assert result["sample_row_truncated"] is False
    assert result["verification_status_counts"] == {
        "verified": 1,
        "digest_mismatch": 1,
        "size_mismatch": 0,
        "missing_object": 1,
        "read_error": 0,
        "skipped_too_large": 1,
    }
    assert result["verification_error_kind_counts"] == {"FileNotFoundError": 1}
    assert result["payload_bytes_read_total"] == len(verified_body) + len(mismatch_actual_body)
    assert {row["verification_status"] for row in result["sample_rows"]} == {
        "verified",
        "digest_mismatch",
        "missing_object",
        "skipped_too_large",
    }
    assert result["execution_policy"] == {
        "metadata_only": False,
        "payload_bytes_read": True,
        "storage_inventory_read": False,
        "object_lock_verified": False,
        "repair_execution": False,
        "delete_execution": False,
    }
    assert "bounded_payload_byte_verification" in result["limitations"]
    assert "payload_bytes_read" in result["limitations"]
    assert "not_repair_executor" in result["limitations"]
    assert "artifact_paths_not_returned" in result["limitations"]
    serialized = json.dumps(result, sort_keys=True)
    assert "hidden" not in serialized
    assert verified_key in storage.read_keys
    assert mismatch_key in storage.read_keys
    assert missing_key in storage.read_keys
    assert large_key not in storage.read_keys


def test_artifact_storage_payload_fixity_verifier_profile_rejects_invalid_inputs_without_querying() -> None:
    db = MagicMock()

    invalid_kwargs = [
        {"daily_sample_rate": -0.1},
        {"daily_sample_rate": 1.1},
        {"rolling_rescan_interval_days": 0},
        {"sample_day": "not-a-date"},
        {"sample_seed": ""},
        {"digest_prefix_length": 7},
        {"digest_prefix_length": 65},
        {"limit": -1},
        {"max_payload_bytes": 0},
    ]
    for kwargs in invalid_kwargs:
        try:
            artifact_storage_payload_fixity_verifier_profile(db, storage=FakeReadableStorage({}), **kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {kwargs}")

    db.query.assert_not_called()


def test_record_artifact_storage_payload_fixity_result_ledger_writes_compact_rows() -> None:
    db = MagicMock()
    profile = {
        "profile": "bagit-warcio-inspired-payload-fixity-verifier-profile-v1",
        "sample_day": "2026-05-24",
        "sample_seed_hash_prefix": "abcdef0123456789",
        "eligible_verification_count": 2,
        "selected_verification_count": 2,
        "sample_rows": [
            {
                "artifact_kind": "get",
                "artifact_id": 7,
                "payload_digest_prefix": "a" * 16,
                "expected_digest_prefix": "a" * 16,
                "actual_digest_prefix": "a" * 16,
                "expected_content_length_bucket": "1-1KiB",
                "actual_content_length_bucket": "1-1KiB",
                "content_type_bucket": "text/html",
                "sample_reasons": ["daily_random_sample"],
                "sample_score_bucket": "0.00-0.01",
                "verification_status": "verified",
                "error_kind": None,
                "bytes_read": 512,
            },
            {
                "artifact_kind": "post",
                "artifact_id": 8,
                "payload_digest_prefix": "b" * 16,
                "expected_digest_prefix": "b" * 16,
                "actual_digest_prefix": None,
                "expected_content_length_bucket": "1-1KiB",
                "actual_content_length_bucket": "unknown",
                "content_type_bucket": "application/octet-stream",
                "sample_reasons": ["rolling_rescan_window"],
                "sample_score_bucket": "0.50-0.75",
                "verification_status": "missing_object",
                "error_kind": "FileNotFoundError",
                "bytes_read": 0,
            },
        ],
    }

    result = record_artifact_storage_payload_fixity_result_ledger(
        db,
        profile,
        worker_id=" payload-fixity-worker-a ",
        run_id=" fixity-run-1 ",
    )

    assert result["profile"] == "artifact-storage-payload-fixity-result-ledger-write-v1"
    assert result["result_table"] == "artifact_storage_fixity_results"
    assert result["run_id"] == "fixity-run-1"
    assert result["worker_id"] == "payload-fixity-worker-a"
    assert result["inserted_result_count"] == 2
    assert result["verification_status_counts"] == {"verified": 1, "missing_object": 1}
    assert result["execution_policy"]["result_ledger_write"] is True
    assert result["execution_policy"]["payload_bytes_stored"] is False
    assert "result_ledger_only" in result["limitations"]
    assert "not_payload_fixity_queue_consumer" in result["limitations"]
    assert db.add.call_count == 2
    first_row = db.add.call_args_list[0].args[0]
    second_row = db.add.call_args_list[1].args[0]
    assert isinstance(first_row, ArtifactStorageFixityResult)
    assert first_row.run_id == "fixity-run-1"
    assert first_row.worker_id == "payload-fixity-worker-a"
    assert first_row.sample_day == "2026-05-24"
    assert first_row.artifact_kind == "get"
    assert first_row.artifact_id == 7
    assert first_row.verification_status == "verified"
    assert first_row.bytes_read == 512
    assert first_row.result_json["payload_digest_prefix"] == "a" * 16
    assert second_row.verification_status == "missing_object"
    assert second_row.error_kind == "FileNotFoundError"
    db.flush.assert_called_once_with()
    serialized = json.dumps(result, sort_keys=True)
    assert "get-artifacts" not in serialized
    assert "post-artifacts" not in serialized


def test_record_artifact_storage_payload_fixity_result_ledger_rejects_invalid_profile() -> None:
    db = MagicMock()

    with pytest.raises(ValueError, match="verifier_profile must be"):
        record_artifact_storage_payload_fixity_result_ledger(db, {"profile": "other"})

    db.add.assert_not_called()


def test_artifact_storage_ocfl_lifecycle_plan_sizes_sharded_inventory_sidecars_without_payload_reads() -> None:
    result = artifact_storage_ocfl_lifecycle_plan(
        expected_payload_object_count=10_000,
        average_payload_bytes=1_000,
        inventory_segment_object_count=1_000,
        average_inventory_entry_bytes=200,
        shard_count=16,
    )

    assert result == {
        "profile": "ocfl-inspired-content-addressed-artifact-lifecycle-plan-v1",
        "source": "application.storage_lifecycle.artifact_storage_ocfl_lifecycle_plan",
        "lifecycle_model": "content_addressed_payload_objects_plus_sharded_ocfl_inventory_sidecars",
        "expected_payload_object_count": 10_000,
        "average_payload_bytes": 1_000,
        "estimated_payload_bytes": 10_000_000,
        "estimated_payload_tibibytes": 0.0,
        "inventory_segment_object_count": 1_000,
        "average_inventory_entry_bytes": 200,
        "estimated_inventory_segment_count": 10,
        "estimated_inventory_manifest_bytes": 2_000_000,
        "estimated_inventory_digest_sidecar_bytes": 1_280,
        "estimated_inventory_total_bytes": 2_001_280,
        "shard_count": 16,
        "estimated_payload_objects_per_shard": 625,
        "estimated_inventory_segments_per_shard": 1,
        "storage_root_layout": {
            "reference": "ocfl_storage_root_and_object_inventory",
            "root_conformance_declaration": "0=ocfl_1.1",
            "payload_key_shape": [
                "get-artifacts/{sha256[0:2]}/{sha256}.{html|bin}",
                "post-artifacts/{sha256[0:2]}/{sha256}.bin",
            ],
            "inventory_segment_key_shape": "artifact-inventory/{shard_id}/{segment_id}/inventory.json",
            "inventory_digest_sidecar": "inventory.json.sha256",
            "payload_content_address_algorithm": "sha256",
            "inventory_digest_algorithm": "sha256",
        },
        "ocfl_inspired_inventory_policy": {
            "object_inventory": "sharded_inventory_segments_not_one_ocfl_object_per_payload",
            "manifest_fields": [
                "payload_digest",
                "storage_key",
                "content_length",
                "content_type_bucket",
                "active_reference_count",
                "latest_reference_at",
                "fixity_status",
            ],
            "version_policy": "immutable_payload_v1_with_capture_history_in_db_warc_wacz",
            "inventory_digest_sidecar_required": True,
            "version_directory_writes": "future_archive_package_or_inventory_segment_versions_only",
        },
        "per_payload_ocfl_object_baseline": {
            "estimated_metadata_file_count": 40_000,
            "metadata_files_per_payload_object": 4,
            "recommendation": "avoid_per_payload_ocfl_object_at_billion_scale",
        },
        "deletion_safety_gates": {
            "reference_profile": "content-addressed-artifact-reference-profile-v1",
            "missing_reference_profile": "s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1",
            "immutable_write_policy_audit": "content-addressed-artifact-immutable-write-policy-audit-v1",
            "deletion_plan": "content-addressed-artifact-deletion-plan-v1",
            "approval_status": "content-addressed-artifact-deletion-approval-status-v1",
            "required_before_delete": [
                "active_reference_count_zero_for_candidate_key",
                "latest_deletion_plan_decision_approved",
                "current_plan_digest_matches_latest",
                "minimum_age_or_retention_policy_satisfied",
            ],
        },
        "limitations": [
            "capacity_plan_only",
            "metadata_only",
            "not_ocfl_runtime_writer",
            "not_ocfl_validator",
            "not_per_payload_ocfl_object_layout",
            "not_storage_inventory_reader",
            "not_delete_execution",
            "payload_bytes_not_read",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def test_artifact_storage_ocfl_lifecycle_plan_rejects_invalid_inputs() -> None:
    invalid_cases = [
        {"expected_payload_object_count": 0},
        {"average_payload_bytes": 0},
        {"inventory_segment_object_count": 0},
        {"average_inventory_entry_bytes": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_cases:
        try:
            artifact_storage_ocfl_lifecycle_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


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


def test_cleanup_orphan_artifacts_requires_matching_approved_plan_when_gate_is_set() -> None:
    planning_storage = FakeStorage(
        [
            "get-artifacts/kept.html",
            "get-artifacts/orphan-a.html",
        ]
    )
    plan = artifact_storage_deletion_plan(
        _db_with_artifact_rows(
            get_rows=[SimpleNamespace(storage_path="get-artifacts/kept.html")],
            post_rows=[],
        ),
        storage=planning_storage,
        prefix="get-artifacts/",
        limit=10,
    )
    db = _db_with_rows_by_model(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/kept.html")],
        post_rows=[],
        approved_deletion_plans=[
            SimpleNamespace(
                plan_id=plan["plan_id"],
                plan_digest=plan["plan_digest"],
                decision="approved",
                approved_by="alice",
            )
        ],
    )
    storage = FakeStorage(
        [
            "get-artifacts/kept.html",
            "get-artifacts/orphan-a.html",
        ]
    )

    result = cleanup_orphan_artifacts(
        db,
        storage=storage,
        prefix="get-artifacts/",
        limit=10,
        required_approved_plan_id=plan["plan_id"],
    )

    assert storage.deleted == ["get-artifacts/orphan-a.html"]
    assert result["required_approved_plan_id"] == plan["plan_id"]
    assert result["approval_gate"]["status"] == "approved"
    assert result["approval_gate"]["plan_id"] == plan["plan_id"]
    assert result["approval_gate"]["approved_by"] == "alice"
    assert result["approval_gate"]["plan_digest"] == result["current_deletion_plan_digest"]
    assert result["approval_gate"]["candidate_set_match"] is True


def test_cleanup_orphan_artifacts_for_deletion_plan_page_recomputes_page_and_deletes_only_matching_candidates() -> None:
    storage = FakePagedStorage(
        {
            "keys": [
                "get-artifacts/aa/kept.html",
                "get-artifacts/aa/orphan-a.html",
                "get-artifacts/aa/orphan-b.html",
            ],
            "next_cursor": "cursor-2",
            "has_more": True,
        }
    )
    planning_db = _db_with_filterable_storage_rows(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/aa/kept.html", is_deleted=False)],
        post_rows=[],
    )
    plan = artifact_storage_deletion_plan_page(
        planning_db,
        storage=storage,
        prefix="get-artifacts/",
        limit=3,
        cursor="cursor-1",
    )
    db = _db_with_rows_by_model(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/aa/kept.html", is_deleted=False)],
        post_rows=[],
        approved_deletion_plans=[
            SimpleNamespace(
                plan_id=plan["plan_id"],
                plan_digest=plan["plan_digest"],
                decision="approved",
                approved_by="alice",
            )
        ],
    )
    storage.page_calls.clear()

    result = cleanup_orphan_artifacts_for_deletion_plan_page(db, plan, storage=storage)

    assert storage.list_keys_called is False
    assert storage.page_calls == [{"prefix": "get-artifacts/", "limit": 3, "cursor": "cursor-1"}]
    assert storage.deleted == ["get-artifacts/aa/orphan-a.html", "get-artifacts/aa/orphan-b.html"]
    assert result["profile"] == "content-addressed-artifact-deletion-plan-page-delete-v1"
    assert result["mode"] == "delete_page"
    assert result["deleted_count"] == 2
    assert result["deleted_key_limit"] == 3
    assert result["deleted_key_count"] == 2
    assert result["deleted_key_truncated"] is False
    assert result["deleted_keys"] == ["get-artifacts/aa/orphan-a.html", "get-artifacts/aa/orphan-b.html"]
    assert result["approval_gate"]["candidate_set_match"] is True
    assert result["current_deletion_plan_digest"] == plan["plan_digest"]


def test_cleanup_orphan_artifacts_for_deletion_plan_page_rejects_digest_mismatch_without_deleting() -> None:
    plan = {
        "profile": "content-addressed-artifact-deletion-plan-page-v1",
        "plan_id": "artifact-delete-plan:old",
        "plan_digest": "sha256:" + "a" * 64,
        "prefix": "get-artifacts/",
        "page_limit": 2,
        "page_cursor": "cursor-1",
        "minimum_age_seconds": 0,
        "candidate_delete_keys": ["get-artifacts/aa/orphan-a.html"],
    }
    storage = FakePagedStorage(
        {
            "keys": [
                "get-artifacts/aa/kept.html",
                "get-artifacts/aa/orphan-a.html",
            ],
            "next_cursor": None,
            "has_more": False,
        }
    )
    db = _db_with_rows_by_model(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/aa/kept.html", is_deleted=False)],
        post_rows=[],
        approved_deletion_plans=[
            SimpleNamespace(
                plan_id=plan["plan_id"],
                plan_digest=plan["plan_digest"],
                decision="approved",
                approved_by="alice",
            )
        ],
    )

    try:
        cleanup_orphan_artifacts_for_deletion_plan_page(db, plan, storage=storage)
    except ValueError as exc:
        assert "approved deletion plan digest does not match current deletion plan page" in str(exc)
    else:
        raise AssertionError("Expected stale page plan digest to block deletion")

    assert storage.deleted == []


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


def test_cleanup_orphan_artifacts_rejects_plan_when_latest_decision_is_rejected() -> None:
    current_plan = artifact_storage_deletion_plan(
        _db_with_artifact_rows(
            get_rows=[SimpleNamespace(storage_path="get-artifacts/kept.html")],
            post_rows=[],
        ),
        storage=FakeStorage(
            [
                "get-artifacts/kept.html",
                "get-artifacts/orphan-a.html",
            ]
        ),
        prefix="get-artifacts/",
        limit=10,
    )
    db = _db_with_rows_by_model(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/kept.html")],
        post_rows=[],
        approved_deletion_plans=[
            SimpleNamespace(
                id=1,
                plan_id=current_plan["plan_id"],
                plan_digest=current_plan["plan_digest"],
                decision="approved",
                approved_by="alice",
                created_at=datetime(2026, 5, 21, 10, 0, tzinfo=timezone.utc),
            ),
            SimpleNamespace(
                id=2,
                plan_id=current_plan["plan_id"],
                plan_digest=current_plan["plan_digest"],
                decision="rejected",
                approved_by="bob",
                created_at=datetime(2026, 5, 21, 10, 5, tzinfo=timezone.utc),
            ),
        ],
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
            required_approved_plan_id=current_plan["plan_id"],
        )
    except ValueError as exc:
        assert "latest deletion plan decision is not approved" in str(exc)
    else:
        raise AssertionError("Expected latest rejected decision to block deletion")

    assert storage.deleted == []


def test_artifact_storage_deletion_approval_status_reports_latest_decision_without_candidate_keys() -> None:
    db = _db_with_rows_by_model(
        get_rows=[],
        post_rows=[],
        approved_deletion_plans=[
            SimpleNamespace(
                id=1,
                plan_id="artifact-delete-plan:abc123",
                plan_digest="sha256:" + "a" * 64,
                decision="approved",
                approved_by="alice",
                created_at=datetime(2026, 5, 21, 10, 0, tzinfo=timezone.utc),
                candidate_delete_count=2,
                blocked_referenced_count=1,
                blocked_retention_count=0,
                minimum_age_seconds=86_400,
            ),
            SimpleNamespace(
                id=2,
                plan_id="artifact-delete-plan:abc123",
                plan_digest="sha256:" + "a" * 64,
                decision="rejected",
                approved_by="bob",
                created_at=datetime(2026, 5, 21, 10, 5, tzinfo=timezone.utc),
                candidate_delete_count=2,
                blocked_referenced_count=1,
                blocked_retention_count=0,
                minimum_age_seconds=86_400,
            ),
        ],
    )

    result = artifact_storage_deletion_approval_status(db, plan_id=" artifact-delete-plan:abc123 ")

    assert result == {
        "profile": "content-addressed-artifact-deletion-approval-status-v1",
        "plan_id": "artifact-delete-plan:abc123",
        "decision_count": 2,
        "latest_decision": "rejected",
        "latest_plan_digest": "sha256:" + "a" * 64,
        "latest_approved_by": "bob",
        "latest_decision_at": "2026-05-21T10:05:00+00:00",
        "candidate_delete_count": 2,
        "blocked_referenced_count": 1,
        "blocked_retention_count": 0,
        "minimum_age_seconds": 86_400,
        "deletion_gate_open": False,
        "limitations": [
            "approval_metadata_only",
            "candidate_keys_not_persisted",
            "not_storage_delete_execution",
            "payload_bytes_not_read",
        ],
    }


def test_artifact_storage_deletion_approval_status_compares_current_plan_digest_without_candidate_keys() -> None:
    current_plan = {
        "plan_id": "artifact-delete-plan:abc123",
        "plan_digest": "sha256:" + "a" * 64,
        "candidate_delete_keys": ["must-not-be-copied"],
    }
    db = _db_with_rows_by_model(
        get_rows=[],
        post_rows=[],
        approved_deletion_plans=[
            SimpleNamespace(
                id=1,
                plan_id="artifact-delete-plan:abc123",
                plan_digest="sha256:" + "a" * 64,
                decision="approved",
                approved_by="alice",
                created_at=datetime(2026, 5, 21, 10, 0, tzinfo=timezone.utc),
                candidate_delete_count=2,
                blocked_referenced_count=1,
                blocked_retention_count=0,
                minimum_age_seconds=86_400,
            )
        ],
    )

    result = artifact_storage_deletion_approval_status(
        db,
        plan_id="artifact-delete-plan:abc123",
        current_plan=current_plan,
    )

    assert result["current_plan_digest"] == current_plan["plan_digest"]
    assert result["current_plan_id"] == current_plan["plan_id"]
    assert result["current_plan_digest_matches_latest"] is True
    assert result["current_plan_ready_for_delete_gate"] is True
    assert result["deletion_gate_open"] is True
    dumped = str(result)
    assert "must-not-be-copied" not in dumped


def test_artifact_storage_deletion_approval_status_marks_current_plan_not_ready_when_digest_differs() -> None:
    current_plan = {
        "plan_id": "artifact-delete-plan:abc123",
        "plan_digest": "sha256:" + "b" * 64,
    }
    db = _db_with_rows_by_model(
        get_rows=[],
        post_rows=[],
        approved_deletion_plans=[
            SimpleNamespace(
                id=1,
                plan_id="artifact-delete-plan:abc123",
                plan_digest="sha256:" + "a" * 64,
                decision="approved",
                approved_by="alice",
                created_at=datetime(2026, 5, 21, 10, 0, tzinfo=timezone.utc),
                candidate_delete_count=2,
                blocked_referenced_count=1,
                blocked_retention_count=0,
                minimum_age_seconds=86_400,
            )
        ],
    )

    result = artifact_storage_deletion_approval_status(
        db,
        plan_id="artifact-delete-plan:abc123",
        current_plan=current_plan,
    )

    assert result["deletion_gate_open"] is True
    assert result["current_plan_digest_matches_latest"] is False
    assert result["current_plan_ready_for_delete_gate"] is False


def test_artifact_storage_deletion_approval_status_reports_missing_plan_without_error() -> None:
    db = _db_with_rows_by_model(get_rows=[], post_rows=[], approved_deletion_plans=[])

    result = artifact_storage_deletion_approval_status(db, plan_id="artifact-delete-plan:missing")

    assert result["latest_decision"] is None
    assert result["decision_count"] == 0
    assert result["deletion_gate_open"] is False


def test_approve_artifact_storage_deletion_plan_skips_removed_ledger_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    plan = {
        "plan_id": "artifact-delete-plan:abc123",
        "plan_digest": "sha256:" + "a" * 64,
        "candidate_delete_count": 2,
        "blocked_referenced_count": 1,
        "blocked_retention_count": 0,
        "minimum_age_seconds": 86_400,
        "plan_fingerprint": {"candidate_delete_key_hashes": ["hash-a"]},
        "candidate_delete_keys": ["must-not-be-persisted"],
    }
    try:
        result = approve_artifact_storage_deletion_plan(
            db,
            plan,
            approved_by="alice",
            decision="approved",
        )

        assert result["approval_status"] == "not_persisted_removed_ledger"
        assert result["ledger_table"] is None
        assert result["removed_table"] == "artifact_storage_deletion_approvals"
        assert result["removed_ledger_table_query"] is False
        assert result["decision"] == "approved"
        assert result["execution_policy"]["approval_ledger_write"] is False
        assert result["execution_policy"]["removed_ledger_table_query"] is False
        assert "artifact_storage_deletion_approval_ledger_removed" in result["limitations"]
        assert "must-not-be-persisted" not in str(result)
    finally:
        db.close()
        engine.dispose()


def test_artifact_storage_deletion_approval_status_skips_removed_ledger_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    current_plan = {
        "plan_id": "artifact-delete-plan:abc123",
        "plan_digest": "sha256:" + "a" * 64,
        "candidate_delete_keys": ["must-not-be-copied"],
    }
    try:
        result = artifact_storage_deletion_approval_status(
            db,
            plan_id="artifact-delete-plan:abc123",
            current_plan=current_plan,
        )

        assert result["approval_status"] == "skipped_removed_ledger"
        assert result["ledger_table"] is None
        assert result["removed_table"] == "artifact_storage_deletion_approvals"
        assert result["removed_ledger_table_query"] is False
        assert result["decision_count"] == 0
        assert result["latest_decision"] is None
        assert result["deletion_gate_open"] is False
        assert result["current_plan_id_matches_requested"] is True
        assert result["current_plan_digest_matches_latest"] is False
        assert result["current_plan_ready_for_delete_gate"] is False
        assert result["execution_policy"]["approval_ledger_query"] is False
        assert result["execution_policy"]["removed_ledger_table_query"] is False
        assert "artifact_storage_deletion_approval_ledger_removed" in result["limitations"]
        assert "must-not-be-copied" not in str(result)
    finally:
        db.close()
        engine.dispose()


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


def test_cleanup_orphan_artifacts_for_plan_page_skips_removed_approval_ledger_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    storage = FakeStorage(["get-artifacts/orphan-a.html"])
    plan = {
        "profile": "content-addressed-artifact-deletion-plan-page-v1",
        "plan_id": "artifact-delete-plan:missing",
        "plan_digest": "sha256:" + "a" * 64,
        "prefix": "get-artifacts/",
        "page_limit": 10,
        "page_cursor": None,
        "minimum_age_seconds": 0,
    }
    try:
        with pytest.raises(ValueError, match="approved deletion plan not found"):
            cleanup_orphan_artifacts_for_deletion_plan_page(db, plan, storage=storage)

        assert storage.deleted == []
    finally:
        db.close()
        engine.dispose()


def test_cleanup_orphan_artifacts_rejects_approved_plan_digest_mismatch_without_deleting() -> None:
    current_plan = artifact_storage_deletion_plan(
        _db_with_artifact_rows(
            get_rows=[SimpleNamespace(storage_path="get-artifacts/kept.html")],
            post_rows=[],
        ),
        storage=FakeStorage(
            [
                "get-artifacts/kept.html",
                "get-artifacts/orphan-a.html",
            ]
        ),
        prefix="get-artifacts/",
        limit=10,
    )
    db = _db_with_rows_by_model(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/kept.html")],
        post_rows=[],
        approved_deletion_plans=[
            SimpleNamespace(
                plan_id=current_plan["plan_id"],
                plan_digest="sha256:" + "b" * 64,
                decision="approved",
                approved_by="alice",
            )
        ],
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
            required_approved_plan_id=current_plan["plan_id"],
        )
    except ValueError as exc:
        assert "approved deletion plan digest does not match current deletion plan" in str(exc)
    else:
        raise AssertionError("Expected digest mismatch to block deletion")

    assert storage.deleted == []


def test_artifact_storage_deletion_plan_blocks_referenced_keys_without_deleting() -> None:
    db = _db_with_artifact_rows(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/aa/shared.html", is_deleted=False)],
        post_rows=[SimpleNamespace(storage_path="post-artifacts/bb/request.bin", is_deleted=False)],
    )
    storage = FakeStorage(
        [
            "get-artifacts/aa/shared.html",
            "get-artifacts/orphan-a.html",
            "post-artifacts/bb/request.bin",
            "tmp/orphan.bin",
        ]
    )

    result = artifact_storage_deletion_plan(db, storage=storage, limit=10)

    assert storage.deleted == []
    assert result["profile"] == "content-addressed-artifact-deletion-plan-v1"
    assert result["mode"] == "dry_run"
    assert result["storage_backend"] == "FakeStorage"
    assert result["referenced_count"] == 2
    assert result["stored_count"] == 4
    assert result["orphan_count"] == 2
    assert result["candidate_delete_count"] == 2
    assert result["candidate_delete_key_limit"] == 10
    assert result["candidate_delete_key_count"] == 2
    assert result["candidate_delete_key_truncated"] is False
    assert result["candidate_delete_keys"] == ["get-artifacts/orphan-a.html", "tmp/orphan.bin"]
    assert result["blocked_referenced_count"] == 2
    assert result["blocked_referenced_key_limit"] == 10
    assert result["blocked_referenced_key_count"] == 2
    assert result["blocked_referenced_key_truncated"] is False
    assert result["blocked_referenced_keys"] == ["get-artifacts/aa/shared.html", "post-artifacts/bb/request.bin"]
    assert result["truncated"] is False
    assert result["plan_id"].startswith("artifact-delete-plan:")
    assert result["limitations"] == [
        "metadata_only",
        "payload_bytes_not_read",
        "dry_run_only",
        "not_retention_policy",
        "not_object_lock_verification",
    ]


def test_artifact_storage_deletion_plan_blocks_pending_response_body_objects() -> None:
    pending_key = "pending-network-responses/0007/ab/abcdef.gzip"
    db = _db_with_artifact_rows(
        get_rows=[],
        post_rows=[],
        pending_response_rows=[
            SimpleNamespace(body_storage_path=pending_key),
        ],
    )
    storage = FakeStorage([pending_key, "pending-network-responses/orphan.gzip"])

    result = artifact_storage_deletion_plan(db, storage=storage, prefix="pending-network-responses/", limit=10)

    assert result["referenced_count"] == 1
    assert result["candidate_delete_keys"] == ["pending-network-responses/orphan.gzip"]
    assert result["blocked_referenced_keys"] == [pending_key]


def test_artifact_storage_deletion_plan_page_uses_paged_storage_and_candidate_reference_lookup() -> None:
    storage = FakePagedStorage(
        {
            "keys": [
                "get-artifacts/aa/kept.html",
                "get-artifacts/aa/orphan.html",
                "pending-network-responses/0007/ab/body.br",
            ],
            "next_cursor": "cursor-2",
            "has_more": True,
        }
    )
    db = _db_with_filterable_storage_rows(
        get_rows=[
            SimpleNamespace(storage_path="get-artifacts/aa/kept.html", is_deleted=False),
            SimpleNamespace(storage_path="get-artifacts/aa/not-on-page.html", is_deleted=False),
        ],
        post_rows=[],
        pending_response_rows=[
            SimpleNamespace(body_storage_path="pending-network-responses/0007/ab/body.br"),
            SimpleNamespace(body_storage_path="pending-network-responses/0007/ab/not-on-page.br"),
        ],
    )

    result = artifact_storage_deletion_plan_page(
        db,
        storage=storage,
        prefix="get-artifacts/",
        limit=3,
        cursor="cursor-1",
    )

    assert storage.page_calls == [{"prefix": "get-artifacts/", "limit": 3, "cursor": "cursor-1"}]
    assert storage.list_keys_called is False
    assert result["profile"] == "content-addressed-artifact-deletion-plan-page-v1"
    assert result["mode"] == "dry_run_page"
    assert result["stored_count"] == 3
    assert result["referenced_count"] == 2
    assert result["orphan_count"] == 1
    assert result["candidate_delete_key_limit"] == 3
    assert result["candidate_delete_key_count"] == 1
    assert result["candidate_delete_key_truncated"] is False
    assert result["candidate_delete_keys"] == ["get-artifacts/aa/orphan.html"]
    assert result["blocked_referenced_key_limit"] == 3
    assert result["blocked_referenced_key_count"] == 2
    assert result["blocked_referenced_key_truncated"] is False
    assert result["blocked_referenced_keys"] == [
        "get-artifacts/aa/kept.html",
        "pending-network-responses/0007/ab/body.br",
    ]
    assert result["next_cursor"] == "cursor-2"
    assert result["has_more"] is True
    assert result["plan_fingerprint"]["page_cursor"] == "cursor-1"
    assert result["plan_fingerprint"]["page_limit"] == 3
    assert "page_scope_only" in result["limitations"]


def test_artifact_storage_deletion_plan_page_marks_retention_key_list_page_scoped() -> None:
    now = datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc)
    storage = FakePagedStorage(
        {
            "keys": [
                "get-artifacts/no-age.html",
                "get-artifacts/no-age-b.html",
            ],
            "next_cursor": None,
            "has_more": False,
        }
    )
    db = _db_with_filterable_storage_rows(
        get_rows=[],
        post_rows=[],
    )

    result = artifact_storage_deletion_plan_page(
        db,
        storage=storage,
        prefix="get-artifacts/",
        limit=2,
        min_age_seconds=86_400,
        now=now,
    )

    assert result["candidate_delete_keys"] == []
    assert result["candidate_delete_key_limit"] == 2
    assert result["candidate_delete_key_count"] == 0
    assert result["candidate_delete_key_truncated"] is False
    assert result["blocked_retention_keys"] == ["get-artifacts/no-age-b.html", "get-artifacts/no-age.html"]
    assert result["blocked_retention_count"] == 2
    assert result["blocked_retention_key_limit"] == 2
    assert result["blocked_retention_key_count"] == 2
    assert result["blocked_retention_key_truncated"] is False


def test_artifact_storage_deletion_plan_has_stable_plan_id_for_same_candidate_set() -> None:
    db = _db_with_artifact_rows(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/kept.html", is_deleted=False)],
        post_rows=[],
    )
    first_storage = FakeStorage(
        [
            "get-artifacts/orphan-b.html",
            "get-artifacts/kept.html",
            "get-artifacts/orphan-a.html",
        ]
    )
    second_storage = FakeStorage(
        [
            "get-artifacts/orphan-a.html",
            "get-artifacts/orphan-b.html",
            "get-artifacts/kept.html",
        ]
    )

    first = artifact_storage_deletion_plan(db, storage=first_storage, prefix="get-artifacts/", limit=10)
    db = _db_with_artifact_rows(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/kept.html", is_deleted=False)],
        post_rows=[],
    )
    second = artifact_storage_deletion_plan(db, storage=second_storage, prefix="get-artifacts/", limit=10)

    assert first["candidate_delete_keys"] == ["get-artifacts/orphan-a.html", "get-artifacts/orphan-b.html"]
    assert first["plan_id"] == second["plan_id"]
    assert first["plan_digest"] == second["plan_digest"]
    assert first["plan_digest"].startswith("sha256:")
    assert first["plan_fingerprint"] == {
        "candidate_delete_count": 2,
        "blocked_referenced_count": 1,
        "blocked_retention_count": 0,
        "minimum_age_seconds": 0,
        "prefix": "get-artifacts/",
        "truncated": False,
    }


def test_approve_artifact_storage_deletion_plan_records_minimal_plan_evidence() -> None:
    db = MagicMock()
    plan = {
        "profile": "content-addressed-artifact-deletion-plan-v1",
        "plan_id": "artifact-delete-plan:abc123",
        "plan_digest": "sha256:" + "a" * 64,
        "plan_fingerprint": {
            "candidate_delete_count": 2,
            "blocked_referenced_count": 1,
            "blocked_retention_count": 0,
            "minimum_age_seconds": 86_400,
            "prefix": "get-artifacts/",
            "truncated": False,
        },
        "candidate_delete_count": 2,
        "blocked_referenced_count": 1,
        "blocked_retention_count": 0,
        "minimum_age_seconds": 86_400,
    }

    result = approve_artifact_storage_deletion_plan(
        db,
        plan,
        approved_by="alice",
        approval_note="reviewed in change ticket 42",
    )

    approval = db.add.call_args.args[0]
    assert approval.plan_id == "artifact-delete-plan:abc123"
    assert approval.plan_digest == "sha256:" + "a" * 64
    assert approval.decision == "approved"
    assert approval.approved_by == "alice"
    assert approval.approval_note == "reviewed in change ticket 42"
    assert approval.candidate_delete_count == 2
    assert approval.blocked_referenced_count == 1
    assert approval.blocked_retention_count == 0
    assert approval.minimum_age_seconds == 86_400
    assert approval.plan_fingerprint_json == plan["plan_fingerprint"]
    assert result == {
        "profile": "content-addressed-artifact-deletion-approval-v1",
        "plan_id": "artifact-delete-plan:abc123",
        "plan_digest": "sha256:" + "a" * 64,
        "decision": "approved",
        "approved_by": "alice",
        "candidate_delete_count": 2,
        "blocked_referenced_count": 1,
        "blocked_retention_count": 0,
        "minimum_age_seconds": 86_400,
        "limitations": [
            "approval_metadata_only",
            "not_storage_delete_execution",
            "candidate_keys_not_persisted",
        ],
    }
    db.add.assert_called_once_with(approval)
    db.commit.assert_called_once_with()
    db.refresh.assert_called_once_with(approval)


def test_artifact_storage_deletion_plan_blocks_orphans_younger_than_min_age() -> None:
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
            SimpleNamespace(storage_path="get-artifacts/no-age.html", is_deleted=True, created_at=None),
        ],
        post_rows=[],
    )
    storage = FakeStorage(
        [
            "get-artifacts/new-orphan.html",
            "get-artifacts/no-age.html",
            "get-artifacts/old-orphan.html",
        ]
    )

    result = artifact_storage_deletion_plan(
        db,
        storage=storage,
        min_age_seconds=86_400,
        now=now,
        limit=10,
    )

    assert result["candidate_delete_keys"] == ["get-artifacts/old-orphan.html"]
    assert result["blocked_retention_keys"] == ["get-artifacts/new-orphan.html", "get-artifacts/no-age.html"]
    assert result["blocked_retention_count"] == 2
    assert result["blocked_retention_key_limit"] == 10
    assert result["blocked_retention_key_count"] == 2
    assert result["blocked_retention_key_truncated"] is False
    assert result["minimum_age_seconds"] == 86_400
    assert result["retention_evidence"] == "artifact_created_at"


def test_artifact_storage_deletion_plan_marks_bounded_key_lists_truncated() -> None:
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(storage_path="get-artifacts/kept-a.html", is_deleted=False),
            SimpleNamespace(storage_path="get-artifacts/kept-b.html", is_deleted=False),
            SimpleNamespace(storage_path="get-artifacts/kept-c.html", is_deleted=False),
        ],
        post_rows=[],
    )
    storage = FakeStorage(
        [
            "get-artifacts/kept-a.html",
            "get-artifacts/kept-b.html",
            "get-artifacts/kept-c.html",
            "get-artifacts/orphan-a.html",
            "get-artifacts/orphan-b.html",
            "get-artifacts/orphan-c.html",
        ]
    )

    result = artifact_storage_deletion_plan(db, storage=storage, prefix="get-artifacts/", limit=2)

    assert result["orphan_count"] == 3
    assert result["candidate_delete_key_limit"] == 2
    assert result["candidate_delete_key_count"] == 2
    assert result["candidate_delete_key_truncated"] is True
    assert result["candidate_delete_keys"] == ["get-artifacts/orphan-a.html", "get-artifacts/orphan-b.html"]
    assert result["blocked_referenced_count"] == 3
    assert result["blocked_referenced_key_limit"] == 2
    assert result["blocked_referenced_key_count"] == 2
    assert result["blocked_referenced_key_truncated"] is True
    assert result["blocked_referenced_keys"] == ["get-artifacts/kept-a.html", "get-artifacts/kept-b.html"]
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


def test_artifact_storage_reference_profile_counts_active_references_by_key_and_kind() -> None:
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(storage_path="get-artifacts/aa/shared.html", is_deleted=False, size_bytes=100),
            SimpleNamespace(storage_path="get-artifacts/aa/shared.html", is_deleted=False, size_bytes=100),
        ],
        post_rows=[SimpleNamespace(storage_path="post-artifacts/bb/request.bin", is_deleted=False, size_bytes=50)],
    )

    result = artifact_storage_reference_profile(db, limit=10)

    assert result == {
        "profile": "content-addressed-artifact-reference-profile-v1",
        "active_reference_count": 3,
        "pending_response_reference_count": 0,
        "active_reference_bytes": 250,
        "distinct_referenced_storage_bytes": 150,
        "unknown_size_reference_count": 0,
        "distinct_storage_key_count": 2,
        "multi_reference_key_count": 1,
        "top_referenced_key_limit": 10,
        "top_referenced_key_count": 2,
        "top_referenced_key_truncated": False,
        "top_referenced_keys": [
            {
                "storage_key": "get-artifacts/aa/shared.html",
                "active_reference_count": 2,
                "get_reference_count": 2,
                "post_reference_count": 0,
                "pending_response_reference_count": 0,
                "active_reference_bytes": 200,
                "referenced_storage_bytes": 100,
                "get_reference_bytes": 200,
                "post_reference_bytes": 0,
                "pending_response_reference_bytes": 0,
                "unknown_size_reference_count": 0,
            },
            {
                "storage_key": "post-artifacts/bb/request.bin",
                "active_reference_count": 1,
                "get_reference_count": 0,
                "post_reference_count": 1,
                "pending_response_reference_count": 0,
                "active_reference_bytes": 50,
                "referenced_storage_bytes": 50,
                "get_reference_bytes": 0,
                "post_reference_bytes": 50,
                "pending_response_reference_bytes": 0,
                "unknown_size_reference_count": 0,
            },
        ],
        "limitations": [
            "metadata_only",
            "payload_bytes_not_read",
            "not_reference_count_gc",
            "soft_deleted_rows_excluded_from_active_references",
            "top_referenced_keys_bounded",
        ],
    }


def test_artifact_storage_reference_profile_excludes_soft_deleted_rows_from_active_references() -> None:
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(storage_path="get-artifacts/aa/shared.html", is_deleted=False),
            SimpleNamespace(storage_path="get-artifacts/aa/shared.html", is_deleted=True),
        ],
        post_rows=[],
    )

    result = artifact_storage_reference_profile(db, limit=10)

    assert result["active_reference_count"] == 1
    assert result["top_referenced_keys"] == [
        {
            "storage_key": "get-artifacts/aa/shared.html",
            "active_reference_count": 1,
            "get_reference_count": 1,
            "post_reference_count": 0,
            "pending_response_reference_count": 0,
            "active_reference_bytes": 0,
            "referenced_storage_bytes": 0,
            "get_reference_bytes": 0,
            "post_reference_bytes": 0,
            "pending_response_reference_bytes": 0,
            "unknown_size_reference_count": 1,
        }
    ]


def test_artifact_payload_contract_profile_summarizes_contract_gaps_without_storage_keys() -> None:
    get_ok = SimpleNamespace(
        id=1,
        is_deleted=False,
        storage_path="get-artifacts/aa/ok.html",
        size_bytes=512,
        payload_kind="raw_response_body",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
    )
    get_missing_contract = SimpleNamespace(
        id=2,
        is_deleted=False,
        storage_path="get-artifacts/bb/missing.html",
        size_bytes=2048,
        payload_kind=None,
        payload_role=None,
        payload_storage_backend=None,
        payload_hash_algorithm=None,
    )
    post_ok = SimpleNamespace(
        id=3,
        is_deleted=False,
        storage_path="post-artifacts/cc/request.bin",
        size_bytes=64,
        payload_kind="raw_request_body",
        payload_role="request_evidence",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
    )
    generated_missing_key = SimpleNamespace(
        id=4,
        site_crawler_id=41,
        generated_run_id=30,
        payload_storage_key=None,
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=128,
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
    )
    rows_by_model = {
        GetArtifact: [get_ok, get_missing_contract],
        PostArtifact: [post_ok],
        GeneratedSiteCrawlerPayload: [generated_missing_key],
    }
    db = MagicMock()
    db.query.side_effect = lambda model: _query_with_rows(rows_by_model[model])

    result = artifact_payload_contract_profile(db, limit=3)

    assert result["profile"] == "webarchiver-unified-payload-contract-profile-v1"
    assert result["sampled_payload_reference_count"] == 4
    assert result["row_profile_count"] == 3
    assert result["row_profiles_truncated"] is True
    assert result["contract_status"] == "contract_gaps_observed"
    assert result["source_counts"] == {
        "generated_site_crawler_payloads": 1,
        "get_artifacts": 2,
        "post_artifacts": 1,
    }
    assert result["finding_counts"]["missing_payload_kind"] == 1
    assert result["finding_counts"]["missing_payload_role"] == 1
    assert result["finding_counts"]["stored_payload_missing_storage_key"] == 1
    assert result["contract_policy"]["payload_bytes_read"] is False
    assert result["contract_policy"]["storage_key_returned"] is False
    assert "screenshot_artifacts_not_in_unified_writer_gate" in result["ungated_payload_type_gaps"]
    assert "payload_storage_key_not_returned" in result["limitations"]
    assert all("storage_path" not in profile for profile in result["row_profiles"])
    assert result["row_profiles"][0]["storage_key_hash_prefix"] is not None


def test_artifact_storage_reference_profile_counts_pending_response_body_references() -> None:
    pending_key = "pending-network-responses/0007/ab/abcdef.gzip"
    db = _db_with_artifact_rows(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/aa/shared.html", is_deleted=False)],
        post_rows=[],
        pending_response_rows=[
            SimpleNamespace(body_storage_path=pending_key, body_compressed_size=30),
            SimpleNamespace(body_storage_path=pending_key, body_compressed_size=30),
        ],
    )

    result = artifact_storage_reference_profile(db, limit=10)

    assert result["active_reference_count"] == 3
    assert result["pending_response_reference_count"] == 2
    assert result["active_reference_bytes"] == 60
    assert result["distinct_referenced_storage_bytes"] == 30
    assert result["unknown_size_reference_count"] == 1
    assert result["top_referenced_keys"] == [
        {
            "storage_key": pending_key,
            "active_reference_count": 2,
            "get_reference_count": 0,
            "post_reference_count": 0,
            "pending_response_reference_count": 2,
            "active_reference_bytes": 60,
            "referenced_storage_bytes": 30,
            "get_reference_bytes": 0,
            "post_reference_bytes": 0,
            "pending_response_reference_bytes": 60,
            "unknown_size_reference_count": 0,
        },
        {
            "storage_key": "get-artifacts/aa/shared.html",
            "active_reference_count": 1,
            "get_reference_count": 1,
            "post_reference_count": 0,
            "pending_response_reference_count": 0,
            "active_reference_bytes": 0,
            "referenced_storage_bytes": 0,
            "get_reference_bytes": 0,
            "post_reference_bytes": 0,
            "pending_response_reference_bytes": 0,
            "unknown_size_reference_count": 1,
        },
    ]


def test_artifact_storage_cost_observation_profile_summarizes_metadata_ledgers_without_raw_keys() -> None:
    db = _db_with_storage_cost_rows(
        get_rows=[
            SimpleNamespace(storage_path="get-artifacts/aa/get.html", size_bytes=100, is_deleted=False),
        ],
        post_rows=[
            SimpleNamespace(storage_path="post-artifacts/bb/post.bin", size_bytes=50, is_deleted=False),
        ],
        pending_response_rows=[
            SimpleNamespace(body_storage_path="pending/cc/body.bin", body_compressed_size=25),
        ],
        generated_payload_rows=[
            SimpleNamespace(
                storage_decision="stored",
                payload_storage_key="generated-payloads/aa/payload.json",
                payload_size_bytes=40,
            ),
            SimpleNamespace(storage_decision="skipped", payload_storage_key=None, payload_size_bytes=90),
            SimpleNamespace(storage_decision="rejected", payload_storage_key=None, payload_size_bytes=None),
        ],
        fixity_work_rows=[
            SimpleNamespace(status="pending", attempt_count=0),
            SimpleNamespace(status="failed", attempt_count=3),
        ],
        fixity_result_rows=[
            SimpleNamespace(verification_status="verified", error_kind=None, bytes_read=150),
            SimpleNamespace(verification_status="failed", error_kind="digest_mismatch", bytes_read=50),
        ],
        inventory_run_rows=[
            SimpleNamespace(
                ingest_status="recorded",
                manifest_bytes_read=200,
                manifest_row_scan_count=3,
                inventory_object_count=2,
                manifest_summary_json={"inventory_object_size_bytes_total": 1000},
            )
        ],
    )

    result = artifact_storage_cost_observation_profile(db, limit=10)

    assert result["profile"] == "artifact-storage-cost-observation-profile-v1"
    summary = result["storage_observation_summary"]
    assert summary["active_artifact_reference_count"] == 3
    assert summary["distinct_artifact_storage_bytes"] == 175
    assert summary["generated_payload_stored_bytes"] == 40
    assert summary["generated_payload_avoided_bytes"] == 90
    assert summary["observed_storage_bytes_total"] == 215
    assert summary["observed_storage_object_count_total"] == 4
    assert result["generated_payload_storage_decision_counts"] == {
        "rejected": 1,
        "skipped": 1,
        "stored": 1,
    }
    assert result["fixity_observation_summary"]["fixity_payload_bytes_read_total"] == 200
    assert result["fixity_work_item_status_counts"] == {"failed": 1, "pending": 1}
    assert result["fixity_result_error_kind_counts"] == {"digest_mismatch": 1}
    assert result["inventory_observation_summary"]["inventory_object_size_bytes_total"] == 1000
    assert result["price_estimate_summary"]["estimate_available"] is False
    assert result["price_estimate_summary"]["estimated_total_cost_usd"] == 0.0
    assert result["execution_policy"]["payload_bytes_read"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "get-artifacts/aa/get.html" not in dumped
    assert "generated-payloads/aa/payload.json" not in dumped
    assert "metadata_only_storage_cost_observation_profile" in result["limitations"]


def test_artifact_storage_cost_observation_profile_rejects_invalid_limit() -> None:
    db = _db_with_storage_cost_rows(get_rows=[], post_rows=[])

    with pytest.raises(ValueError, match="limit must be non-negative"):
        artifact_storage_cost_observation_profile(db, limit=-1)


def test_artifact_storage_cost_observation_profile_builds_operator_price_estimate() -> None:
    db = _db_with_storage_cost_rows(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/aa/get.html", size_bytes=1024**3, is_deleted=False)],
        post_rows=[],
        generated_payload_rows=[
            SimpleNamespace(
                storage_decision="stored",
                payload_storage_key="generated-payloads/aa/payload.json",
                payload_size_bytes=1024**3,
            )
        ],
        fixity_work_rows=[SimpleNamespace(status="failed", attempt_count=3)],
        fixity_result_rows=[SimpleNamespace(verification_status="verified", error_kind=None, bytes_read=1024**3)],
        inventory_run_rows=[
            SimpleNamespace(
                ingest_status="recorded",
                manifest_bytes_read=100,
                manifest_row_scan_count=4,
                inventory_object_count=2_000_000,
                manifest_summary_json={"inventory_object_size_bytes_total": 1024**3},
            )
        ],
    )

    result = artifact_storage_cost_observation_profile(
        db,
        storage_price_usd_per_gib_month=0.25,
        request_price_usd_per_million_operations=0.5,
        inventory_scan_price_usd_per_million_objects=0.01,
        fixity_read_price_usd_per_gib=0.02,
    )

    estimate = result["price_estimate_summary"]
    assert estimate["profile"] == "artifact-storage-cost-price-estimate-summary-v1"
    assert estimate["estimate_available"] is True
    assert estimate["operator_supplied_price_estimate"] is True
    assert estimate["authoritative_price_table"] is False
    assert estimate["estimated_storage_gib_month"] == 2.0
    assert estimate["estimated_storage_cost_usd"] == 0.5
    assert estimate["estimated_request_operation_count"] == 10
    assert estimate["estimated_request_operation_cost_usd"] == 0.000005
    assert estimate["estimated_inventory_scan_cost_usd"] == 0.02
    assert estimate["estimated_fixity_read_gib"] == 1.0
    assert estimate["estimated_fixity_read_cost_usd"] == 0.02
    assert estimate["estimated_total_cost_usd"] == 0.540005
    assert "not_provider_invoice_ingest" in estimate["limitations"]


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


def test_artifact_storage_cost_observation_profile_skips_removed_cost_ledgers_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as connection:
        _create_storage_cost_observation_sqlite_tables(connection)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        db.add(
            GetArtifact(
                storage_path="get-artifacts/aa/get.html",
                size_bytes=100,
                is_deleted=False,
            )
        )
        db.add(
            GeneratedSiteCrawlerPayload(
                site_crawler_id=41,
                generated_run_id=30,
                script_id=12,
                idempotency_key="payload-cost-observation",
                payload_storage_key="generated-payloads/aa/payload.json",
                payload_digest="sha256:" + "a" * 64,
                payload_size_bytes=40,
                payload_content_type="application/json",
                payload_kind="ai_useful_payload",
                payload_role="primary",
                payload_storage_backend="artifact_storage",
                payload_hash_algorithm="sha256",
                storage_decision="stored",
                decision_reason="stored_single_primary_payload",
                storage_policy_json={},
            )
        )
        db.commit()

        result = artifact_storage_cost_observation_profile(db, limit=10)

        assert result["removed_ledger_status"] == "skipped_removed_ledgers"
        assert result["removed_ledger_table_query"] is False
        assert result["removed_ledger_tables"] == [
            "artifact_storage_fixity_work_items",
            "artifact_storage_fixity_results",
            "artifact_storage_inventory_manifest_runs",
        ]
        assert result["storage_observation_summary"]["observed_storage_bytes_total"] == 140
        assert result["fixity_observation_summary"]["fixity_work_item_count"] == 0
        assert result["fixity_observation_summary"]["fixity_result_count"] == 0
        assert result["inventory_observation_summary"]["inventory_manifest_run_count"] == 0
        assert result["execution_policy"]["fixity_result_ledger_query"] is False
        assert result["execution_policy"]["inventory_manifest_ledger_query"] is False
        assert result["execution_policy"]["removed_ledger_table_query"] is False
        assert "artifact_storage_fixity_result_ledger_removed" in result["limitations"]
        dumped = json.dumps(result, sort_keys=True)
        assert "get-artifacts/aa/get.html" not in dumped
        assert "generated-payloads/aa/payload.json" not in dumped
    finally:
        db.close()
        engine.dispose()


def test_artifact_storage_cost_observation_profile_rejects_invalid_price() -> None:
    db = _db_with_storage_cost_rows(get_rows=[], post_rows=[])

    with pytest.raises(ValueError, match="storage_price_usd_per_gib_month"):
        artifact_storage_cost_observation_profile(db, storage_price_usd_per_gib_month=-0.01)


def test_record_artifact_storage_price_version_writes_compact_idempotent_price_row() -> None:
    rows: list[object] = []
    db = MagicMock()
    db.query.return_value = _query_with_rows(rows)

    result = record_artifact_storage_price_version(
        db,
        provider="AWS",
        storage_backend="S3",
        storage_class="STANDARD",
        region="us-east-1",
        price_version="2026-05",
        storage_price_usd_per_gib_month=0.023,
        request_price_usd_per_million_operations=0.4,
        inventory_scan_price_usd_per_million_objects=0.0025,
        fixity_read_price_usd_per_gib=0.01,
        effective_from="2026-05-01T00:00:00Z",
        source="operator-price-card",
    )

    assert result["profile"] == "artifact-storage-price-version-record-v1"
    assert result["record_status"] == "inserted"
    assert result["price_version"]["provider"] == "aws"
    assert result["price_version"]["storage_backend"] == "s3"
    assert result["price_version"]["storage_class"] == "standard"
    assert result["price_version"]["price_version_key_hash_prefix"]
    assert result["raw_storage_keys_returned"] is False
    db.add.assert_called_once()
    db.commit.assert_called_once_with()


def test_record_artifact_storage_price_version_rejects_invalid_effective_window() -> None:
    db = MagicMock()
    db.query.return_value = _query_with_rows([])

    with pytest.raises(ValueError, match="effective_to must be after effective_from"):
        record_artifact_storage_price_version(
            db,
            provider="aws",
            storage_backend="s3",
            storage_class="standard",
            price_version="bad-window",
            storage_price_usd_per_gib_month=0.023,
            request_price_usd_per_million_operations=0.4,
            inventory_scan_price_usd_per_million_objects=0.0025,
            fixity_read_price_usd_per_gib=0.01,
            effective_from="2026-05-02T00:00:00Z",
            effective_to="2026-05-01T00:00:00Z",
        )


def test_artifact_storage_price_table_profile_returns_bounded_authoritative_versions() -> None:
    rows = [
        SimpleNamespace(
            price_version_key=f"price:{index}",
            provider="aws",
            storage_backend="s3",
            storage_class="standard",
            region="us-east-1",
            price_version=f"2026-05-{index}",
            currency="USD",
            storage_price_usd_per_gib_month=0.023 + index,
            request_price_usd_per_million_operations=0.4,
            inventory_scan_price_usd_per_million_objects=0.0025,
            fixity_read_price_usd_per_gib=0.01,
            effective_from=datetime(2026, 5, index + 1, tzinfo=timezone.utc),
            effective_to=None,
            status="active" if index != 2 else "retired",
            source="operator-price-card",
        )
        for index in range(3)
    ]
    db = MagicMock()
    db.query.return_value = _query_with_rows(rows)

    result = artifact_storage_price_table_profile(
        db,
        limit=2,
        provider="AWS",
        storage_backend="S3",
        storage_class="STANDARD",
        region="us-east-1",
    )

    assert result["profile"] == "artifact-storage-price-table-profile-v1"
    assert result["authoritative_price_table"] is True
    assert result["price_version_count"] == 2
    assert result["price_version_truncated"] is True
    assert result["active_price_version_count"] == 2
    assert result["price_versions"][0]["price_version_key_hash_prefix"]
    assert result["provider_filter"] == "aws"
    assert "not_provider_billing_reconciliation" in result["limitations"]


def test_artifact_storage_price_version_paths_skip_removed_ledger_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        record = record_artifact_storage_price_version(
            db,
            provider="AWS",
            storage_backend="S3",
            storage_class="STANDARD",
            region="us-east-1",
            price_version="2026-05",
            storage_price_usd_per_gib_month=0.023,
            request_price_usd_per_million_operations=0.4,
            inventory_scan_price_usd_per_million_objects=0.0025,
            fixity_read_price_usd_per_gib=0.01,
            effective_from="2026-05-01T00:00:00Z",
            source="operator-price-card",
        )

        assert record["record_status"] == "not_persisted_removed_ledger"
        assert record["ledger_table"] is None
        assert record["removed_table"] == "artifact_storage_price_versions"
        assert record["removed_ledger_table_query"] is False
        assert record["price_version"]["provider"] == "aws"
        assert record["execution_policy"]["price_version_ledger_write"] is False
        assert record["execution_policy"]["removed_ledger_table_query"] is False
        assert "artifact_storage_price_version_table_removed" in record["limitations"]

        profile = artifact_storage_price_table_profile(
            db,
            limit=10,
            provider="AWS",
            storage_backend="S3",
            storage_class="STANDARD",
        )

        assert profile["ledger_status"] == "skipped_removed_ledger"
        assert profile["ledger_table"] is None
        assert profile["removed_table"] == "artifact_storage_price_versions"
        assert profile["removed_ledger_table_query"] is False
        assert profile["authoritative_price_table"] is False
        assert profile["price_version_count"] == 0
        assert profile["execution_policy"]["price_version_ledger_query"] is False
        assert profile["execution_policy"]["removed_ledger_table_query"] is False
    finally:
        db.close()
        engine.dispose()


def test_record_artifact_storage_billing_reconciliation_writes_compact_cost_delta() -> None:
    price_row = SimpleNamespace(
        price_version_key="price:1",
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        region="us-east-1",
        price_version="2026-05",
        currency="USD",
        storage_price_usd_per_gib_month=0.25,
        request_price_usd_per_million_operations=0.5,
        inventory_scan_price_usd_per_million_objects=0.01,
        fixity_read_price_usd_per_gib=0.02,
        effective_from=datetime(2026, 5, 1, tzinfo=timezone.utc),
        effective_to=None,
        status="active",
        source="operator-price-card",
    )
    db = _db_with_storage_billing_rows(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/aa/get.html", size_bytes=1024**3, is_deleted=False)],
        generated_payload_rows=[
            SimpleNamespace(
                storage_decision="stored",
                payload_storage_key="generated-payloads/aa/payload.json",
                payload_size_bytes=1024**3,
            )
        ],
        fixity_work_rows=[SimpleNamespace(status="failed", attempt_count=3)],
        fixity_result_rows=[SimpleNamespace(verification_status="verified", error_kind=None, bytes_read=1024**3)],
        inventory_run_rows=[
            SimpleNamespace(
                ingest_status="recorded",
                manifest_bytes_read=100,
                manifest_row_scan_count=4,
                inventory_object_count=2_000_000,
                manifest_summary_json={"inventory_object_size_bytes_total": 1024**3},
            )
        ],
        price_rows=[price_row],
        reconciliation_rows=[],
    )

    result = record_artifact_storage_billing_reconciliation(
        db,
        provider="AWS",
        storage_backend="S3",
        storage_class="STANDARD",
        region="us-east-1",
        billing_period_start="2026-05-01T00:00:00Z",
        billing_period_end="2026-06-01T00:00:00Z",
        provider_billed_cost=0.6,
        source="provider-summary",
    )

    assert result["profile"] == "artifact-storage-billing-reconciliation-record-v1"
    assert result["record_status"] == "inserted"
    reconciliation = result["reconciliation"]
    assert reconciliation["provider"] == "aws"
    assert reconciliation["ledger_estimated_cost"] == 0.540005
    assert reconciliation["provider_billed_cost"] == 0.6
    assert reconciliation["provider_billed_cost_source"] == "operator_provider_billed_cost"
    assert reconciliation["cost_delta"] == 0.059995
    assert reconciliation["price_version_count"] == 1
    assert reconciliation["missing_price_count"] == 0
    assert reconciliation["observed_storage_bytes_total"] == 2 * 1024**3
    assert reconciliation["observed_request_operation_count"] == 10
    assert reconciliation["reconciliation_status"] == "delta_observed"
    assert reconciliation["provider_invoice_line_items_returned"] is False
    db.add.assert_called_once()
    db.commit.assert_called_once_with()


def test_record_artifact_storage_billing_reconciliation_can_use_invoice_line_summaries() -> None:
    price = SimpleNamespace(
        price_version_key="artifact-storage-price-version:abc123",
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        region="us-east-1",
        price_version="2026-05",
        currency="USD",
        storage_price_usd_per_gib_month=0.023,
        request_price_usd_per_million_operations=0.4,
        inventory_scan_price_usd_per_million_objects=0.0025,
        fixity_read_price_usd_per_gib=0.01,
        effective_from=datetime(2026, 5, 1, tzinfo=timezone.utc),
        effective_to=None,
        status="active",
        source="operator-price-card",
    )
    invoice_rows = [
        SimpleNamespace(
            invoice_line_key=f"invoice-line:{index}",
            invoice_source_hash_prefix="sourcehash",
            invoice_line_identifier_hash_prefix=f"linehash{index}",
            provider="aws",
            storage_backend="s3",
            storage_class="standard",
            region="us-east-1",
            currency="USD",
            billing_period_start=datetime(2026, 5, 1, tzinfo=timezone.utc),
            billing_period_end=datetime(2026, 6, 1, tzinfo=timezone.utc),
            invoice_line_kind="storage_gib_month",
            usage_unit="gib_month",
            usage_quantity=10.0,
            billed_cost=1.0 + index,
            line_status="recorded",
            source="provider-invoice-export",
            invoice_line_json={},
        )
        for index in range(2)
    ]
    db = _db_with_storage_billing_rows(price_rows=[price], invoice_line_rows=invoice_rows)

    result = record_artifact_storage_billing_reconciliation(
        db,
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        region="us-east-1",
        billing_period_start="2026-05-01T00:00:00Z",
        billing_period_end="2026-06-01T00:00:00Z",
        use_invoice_line_summaries=True,
        source="invoice-summary",
    )

    reconciliation = result["reconciliation"]
    assert reconciliation["provider_billed_cost"] == 3.0
    assert reconciliation["provider_billed_cost_source"] == "artifact_storage_invoice_line_summaries"
    assert reconciliation["invoice_line_summary_count"] == 2
    assert reconciliation["invoice_line_summary_billed_cost_total"] == 3.0
    assert result["provider_invoice_line_items_returned"] is False


def test_record_artifact_storage_billing_reconciliation_marks_missing_price() -> None:
    db = _db_with_storage_billing_rows(reconciliation_rows=[])

    result = record_artifact_storage_billing_reconciliation(
        db,
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        billing_period_start="2026-05-01T00:00:00Z",
        billing_period_end="2026-06-01T00:00:00Z",
        provider_billed_cost=1.0,
    )

    reconciliation = result["reconciliation"]
    assert reconciliation["reconciliation_status"] == "missing_price"
    assert reconciliation["missing_price_count"] == 1
    assert reconciliation["ledger_estimated_cost"] == 0.0


def test_artifact_storage_billing_reconciliation_profile_returns_bounded_ledger() -> None:
    rows = [
        SimpleNamespace(
            reconciliation_key=f"reconciliation:{index}",
            provider="aws",
            storage_backend="s3",
            storage_class="standard",
            region="us-east-1",
            currency="USD",
            billing_period_start=datetime(2026, 5, 1, tzinfo=timezone.utc),
            billing_period_end=datetime(2026, 6, 1, tzinfo=timezone.utc),
            provider_billed_cost=1.0 + index,
            ledger_estimated_cost=0.9 + index,
            cost_delta=0.1,
            cost_delta_ratio=0.1,
            price_version_count=1,
            missing_price_count=0,
            observed_storage_bytes_total=100,
            observed_request_operation_count=10,
            observed_inventory_scan_object_count=5,
            observed_fixity_read_bytes_total=20,
            reconciliation_status="matched" if index == 0 else "delta_observed",
            source="provider-summary",
            reconciliation_json={"price_version_counts": {"2026-05": 1}},
        )
        for index in range(3)
    ]
    db = _db_with_storage_billing_rows(reconciliation_rows=rows)

    result = artifact_storage_billing_reconciliation_profile(db, limit=2, provider="AWS")

    assert result["profile"] == "artifact-storage-billing-reconciliation-profile-v1"
    assert result["reconciliation_count"] == 2
    assert result["reconciliation_truncated"] is True
    assert result["provider_filter"] == "aws"
    assert result["reconciliation_status_counts"] == {"delta_observed": 1, "matched": 1}
    assert result["provider_invoice_line_items_returned"] is False
    assert "not_cost_allocation_ledger" in result["limitations"]


def test_record_artifact_storage_billing_reconciliation_skips_removed_ledger_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = record_artifact_storage_billing_reconciliation(
            db,
            provider="AWS",
            storage_backend="S3",
            storage_class="STANDARD",
            region="us-east-1",
            billing_period_start="2026-05-01T00:00:00Z",
            billing_period_end="2026-06-01T00:00:00Z",
            provider_billed_cost=0.6,
            source="provider-summary",
        )

        assert result["record_status"] == "not_persisted_removed_ledger"
        assert result["ledger_table"] is None
        assert result["removed_table"] == "artifact_storage_billing_reconciliations"
        assert result["removed_ledger_table_query"] is False
        assert result["removed_price_table"] == "artifact_storage_price_versions"
        assert result["removed_invoice_line_summary_table"] == "artifact_storage_invoice_line_summaries"
        assert result["reconciliation"]["provider"] == "aws"
        assert result["reconciliation"]["provider_billed_cost"] == 0.6
        assert result["reconciliation"]["reconciliation_status"] == "skipped_removed_ledger"
        assert result["execution_policy"]["billing_reconciliation_ledger_write"] is False
        assert result["execution_policy"]["removed_ledger_table_query"] is False
        assert result["execution_policy"]["removed_price_table_query"] is False
        assert result["execution_policy"]["cost_observation_query"] is False
        assert "artifact_storage_billing_reconciliation_ledger_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_artifact_storage_billing_reconciliation_profile_skips_removed_ledger_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = artifact_storage_billing_reconciliation_profile(
            db,
            limit=10,
            provider="AWS",
            status="matched",
        )

        assert result["ledger_status"] == "skipped_removed_ledger"
        assert result["ledger_table"] is None
        assert result["removed_table"] == "artifact_storage_billing_reconciliations"
        assert result["removed_ledger_table_query"] is False
        assert result["reconciliation_count"] == 0
        assert result["reconciliation_status_counts"] == {"skipped_removed_ledger": 1}
        assert result["execution_policy"]["billing_reconciliation_ledger_query"] is False
        assert result["execution_policy"]["removed_ledger_table_query"] is False
        assert "artifact_storage_billing_reconciliation_ledger_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_record_artifact_storage_invoice_line_summary_hashes_invoice_identifiers() -> None:
    db = _db_with_storage_billing_rows(invoice_line_rows=[])

    result = record_artifact_storage_invoice_line_summary(
        db,
        provider="AWS",
        storage_backend="s3",
        storage_class="standard",
        region="us-east-1",
        billing_period_start="2026-05-01T00:00:00Z",
        billing_period_end="2026-06-01T00:00:00Z",
        invoice_line_kind="storage_gib_month",
        usage_unit="gib_month",
        usage_quantity=12.5,
        billed_cost=0.29,
        invoice_source_identifier="invoice-raw-2026-05",
        invoice_line_identifier="line-secret-001",
        source="provider-invoice-export",
    )

    assert result["profile"] == "artifact-storage-invoice-line-summary-record-v1"
    assert result["record_status"] == "inserted"
    summary = result["invoice_line_summary"]
    assert summary["provider"] == "aws"
    assert summary["invoice_line_kind"] == "storage_gib_month"
    assert summary["usage_quantity"] == 12.5
    assert summary["billed_cost"] == 0.29
    assert summary["invoice_source_hash_prefix"]
    assert summary["invoice_line_identifier_hash_prefix"]
    assert summary["raw_invoice_line_identifier_returned"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "invoice-raw-2026-05" not in dumped
    assert "line-secret-001" not in dumped
    db.add.assert_called_once()
    db.commit.assert_called_once_with()


def test_record_artifact_storage_invoice_line_summary_rejects_negative_cost() -> None:
    db = _db_with_storage_billing_rows(invoice_line_rows=[])

    with pytest.raises(ValueError, match="billed_cost must be a non-negative finite number"):
        record_artifact_storage_invoice_line_summary(
            db,
            provider="aws",
            storage_backend="s3",
            storage_class="standard",
            billing_period_start="2026-05-01T00:00:00Z",
            billing_period_end="2026-06-01T00:00:00Z",
            invoice_line_kind="request_operations",
            usage_unit="operation",
            usage_quantity=100.0,
            billed_cost=-1.0,
        )


def test_artifact_storage_invoice_line_summary_profile_returns_bounded_ledger() -> None:
    rows = [
        SimpleNamespace(
            invoice_line_key=f"invoice-line:{index}",
            invoice_source_hash_prefix="sourcehash",
            invoice_line_identifier_hash_prefix=f"linehash{index}",
            provider="aws",
            storage_backend="s3",
            storage_class="standard",
            region="us-east-1",
            currency="USD",
            billing_period_start=datetime(2026, 5, 1, tzinfo=timezone.utc),
            billing_period_end=datetime(2026, 6, 1, tzinfo=timezone.utc),
            invoice_line_kind="storage_gib_month" if index < 2 else "request_operations",
            usage_unit="gib_month",
            usage_quantity=10.0 + index,
            billed_cost=1.0 + index,
            line_status="recorded",
            source="provider-invoice-export",
            invoice_line_json={},
        )
        for index in range(3)
    ]
    db = _db_with_storage_billing_rows(invoice_line_rows=rows)

    result = artifact_storage_invoice_line_summary_profile(db, limit=2, provider="AWS")

    assert result["profile"] == "artifact-storage-invoice-line-summary-profile-v1"
    assert result["invoice_line_summary_count"] == 2
    assert result["invoice_line_summary_truncated"] is True
    assert result["billed_cost_total"] == 3.0
    assert result["invoice_line_kind_counts"] == {"storage_gib_month": 2}
    assert result["raw_invoice_line_identifiers_returned"] is False
    assert "compact_invoice_line_summary_ledger" in result["limitations"]


def test_artifact_storage_invoice_line_summary_paths_skip_removed_ledger_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        record = record_artifact_storage_invoice_line_summary(
            db,
            provider="AWS",
            storage_backend="s3",
            storage_class="standard",
            region="us-east-1",
            billing_period_start="2026-05-01T00:00:00Z",
            billing_period_end="2026-06-01T00:00:00Z",
            invoice_line_kind="storage_gib_month",
            usage_unit="gib_month",
            usage_quantity=12.5,
            billed_cost=0.29,
            invoice_source_identifier="invoice-raw-2026-05",
            invoice_line_identifier="line-secret-001",
            source="provider-invoice-export",
        )

        assert record["record_status"] == "not_persisted_removed_ledger"
        assert record["ledger_table"] is None
        assert record["removed_table"] == "artifact_storage_invoice_line_summaries"
        assert record["removed_ledger_table_query"] is False
        assert record["invoice_line_summary"]["provider"] == "aws"
        assert record["execution_policy"]["invoice_line_summary_ledger_write"] is False
        assert record["execution_policy"]["removed_ledger_table_query"] is False
        dumped = json.dumps(record, sort_keys=True)
        assert "invoice-raw-2026-05" not in dumped
        assert "line-secret-001" not in dumped

        profile = artifact_storage_invoice_line_summary_profile(db, limit=10, provider="AWS")

        assert profile["ledger_status"] == "skipped_removed_ledger"
        assert profile["ledger_table"] is None
        assert profile["removed_table"] == "artifact_storage_invoice_line_summaries"
        assert profile["removed_ledger_table_query"] is False
        assert profile["invoice_line_summary_count"] == 0
        assert profile["execution_policy"]["invoice_line_summary_ledger_query"] is False
        assert profile["execution_policy"]["removed_ledger_table_query"] is False
        assert "artifact_storage_invoice_line_summary_table_removed" in profile["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_record_artifact_storage_cost_allocation_writes_hashed_scope_allocation() -> None:
    reconciliation = SimpleNamespace(
        reconciliation_key="artifact-storage-billing-reconciliation:abc123",
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        region="us-east-1",
        currency="USD",
        billing_period_start=datetime(2026, 5, 1, tzinfo=timezone.utc),
        billing_period_end=datetime(2026, 6, 1, tzinfo=timezone.utc),
        provider_billed_cost=100.0,
        ledger_estimated_cost=90.0,
        cost_delta=10.0,
        cost_delta_ratio=0.1,
        price_version_count=1,
        missing_price_count=0,
        observed_storage_bytes_total=1000,
        observed_request_operation_count=10,
        observed_inventory_scan_object_count=5,
        observed_fixity_read_bytes_total=20,
        reconciliation_status="delta_observed",
        source="provider-summary",
        reconciliation_json={"price_version_counts": {"2026-05": 1}},
    )
    db = _db_with_storage_billing_rows(reconciliation_rows=[reconciliation], allocation_rows=[])

    result = record_artifact_storage_cost_allocation(
        db,
        cost_scope_kind="project",
        cost_scope_identifier="secret-project-a",
        allocation_ratio=0.25,
        provider="aws",
        source="operator-allocation",
    )

    assert result["profile"] == "artifact-storage-cost-allocation-record-v1"
    assert result["record_status"] == "inserted"
    allocation = result["allocation"]
    assert allocation["provider"] == "aws"
    assert allocation["cost_scope_kind"] == "project"
    assert allocation["cost_scope_hash_prefix"]
    assert allocation["allocated_cost"] == 25.0
    assert allocation["source_cost"] == 100.0
    assert allocation["raw_cost_scope_identifier_returned"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "secret-project-a" not in dumped
    db.add.assert_called_once()
    db.commit.assert_called_once_with()


def test_record_artifact_storage_cost_allocation_rejects_ratio_above_one() -> None:
    db = _db_with_storage_billing_rows(allocation_rows=[])

    with pytest.raises(ValueError, match="allocation_ratio must be between 0 and 1"):
        record_artifact_storage_cost_allocation(
            db,
            cost_scope_kind="project",
            cost_scope_identifier="project-a",
            allocation_ratio=1.5,
            billing_period_start="2026-05-01T00:00:00Z",
            billing_period_end="2026-06-01T00:00:00Z",
            source_cost=100.0,
        )


def test_artifact_storage_cost_allocation_profile_returns_bounded_ledger() -> None:
    rows = [
        SimpleNamespace(
            allocation_key=f"allocation:{index}",
            reconciliation_key_hash_prefix="abc123",
            provider="aws",
            storage_backend="s3",
            storage_class="standard",
            region="us-east-1",
            currency="USD",
            billing_period_start=datetime(2026, 5, 1, tzinfo=timezone.utc),
            billing_period_end=datetime(2026, 6, 1, tzinfo=timezone.utc),
            cost_scope_kind="project" if index < 2 else "team",
            cost_scope_hash_prefix=f"scope{index}",
            allocation_basis="operator_supplied_ratio",
            allocation_ratio=0.1,
            allocated_cost=10.0 + index,
            source_cost=100.0,
            allocation_status="allocated",
            source="operator-allocation",
            allocation_json={},
        )
        for index in range(3)
    ]
    db = _db_with_storage_billing_rows(allocation_rows=rows)

    result = artifact_storage_cost_allocation_profile(db, limit=2, provider="AWS")

    assert result["profile"] == "artifact-storage-cost-allocation-profile-v1"
    assert result["allocation_count"] == 2
    assert result["allocation_truncated"] is True
    assert result["allocated_cost_total"] == 21.0
    assert result["cost_scope_kind_counts"] == {"project": 2}
    assert result["raw_cost_scope_identifiers_returned"] is False
    assert "compact_cost_allocation_ledger" in result["limitations"]


def test_record_artifact_storage_cost_allocation_rule_hashes_scope_identifier() -> None:
    db = _db_with_storage_billing_rows(allocation_rule_rows=[])

    result = record_artifact_storage_cost_allocation_rule(
        db,
        cost_scope_kind="project",
        cost_scope_identifier="secret-project-a",
        allocation_ratio=0.25,
        provider="aws",
        source="operator-rule",
    )

    assert result["profile"] == "artifact-storage-cost-allocation-rule-record-v1"
    assert result["record_status"] == "inserted"
    rule = result["allocation_rule"]
    assert rule["provider"] == "aws"
    assert rule["cost_scope_kind"] == "project"
    assert rule["cost_scope_hash_prefix"]
    assert rule["allocation_ratio"] == 0.25
    dumped = json.dumps(result, sort_keys=True)
    assert "secret-project-a" not in dumped
    db.add.assert_called_once()
    db.commit.assert_called_once_with()


def test_artifact_storage_cost_allocation_rule_profile_returns_bounded_rules() -> None:
    rows = [
        SimpleNamespace(
            rule_key=f"rule:{index}",
            provider="aws",
            cost_scope_kind="project" if index < 2 else "team",
            cost_scope_hash_prefix=f"scope{index}",
            allocation_basis="operator_supplied_ratio",
            allocation_ratio=0.1,
            effective_from=None,
            effective_to=None,
            rule_status="active",
            source="operator-rule",
            rule_json={},
        )
        for index in range(3)
    ]
    db = _db_with_storage_billing_rows(allocation_rule_rows=rows)

    result = artifact_storage_cost_allocation_rule_profile(db, limit=2, provider="AWS")

    assert result["profile"] == "artifact-storage-cost-allocation-rule-profile-v1"
    assert result["allocation_rule_count"] == 2
    assert result["allocation_rule_truncated"] is True
    assert result["cost_scope_kind_counts"] == {"project": 2}
    assert result["raw_cost_scope_identifiers_returned"] is False
    assert "compact_allocation_rule_ledger" in result["limitations"]


def test_artifact_storage_cost_allocation_rule_paths_skip_removed_ledger_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        record = record_artifact_storage_cost_allocation_rule(
            db,
            cost_scope_kind="project",
            cost_scope_identifier="secret-project-a",
            allocation_ratio=0.25,
            provider="aws",
            source="operator-rule",
        )

        assert record["record_status"] == "not_persisted_removed_ledger"
        assert record["ledger_table"] is None
        assert record["removed_table"] == "artifact_storage_cost_allocation_rules"
        assert record["removed_ledger_table_query"] is False
        assert record["allocation_rule"]["provider"] == "aws"
        assert record["execution_policy"]["allocation_rule_ledger_write"] is False
        assert record["execution_policy"]["removed_ledger_table_query"] is False
        assert "artifact_storage_cost_allocation_rule_ledger_removed" in record["limitations"]
        assert "secret-project-a" not in json.dumps(record, sort_keys=True)

        profile = artifact_storage_cost_allocation_rule_profile(db, limit=10, provider="AWS")

        assert profile["ledger_status"] == "skipped_removed_ledger"
        assert profile["ledger_table"] is None
        assert profile["removed_table"] == "artifact_storage_cost_allocation_rules"
        assert profile["removed_ledger_table_query"] is False
        assert profile["allocation_rule_count"] == 0
        assert profile["rule_status_counts"] == {"skipped_removed_ledger": 1}
        assert profile["execution_policy"]["allocation_rule_ledger_query"] is False
        assert profile["execution_policy"]["removed_ledger_table_query"] is False
    finally:
        db.close()
        engine.dispose()


def test_apply_artifact_storage_cost_allocation_rules_writes_allocations() -> None:
    reconciliation = SimpleNamespace(
        reconciliation_key="artifact-storage-billing-reconciliation:abc123",
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        region="us-east-1",
        currency="USD",
        billing_period_start=datetime(2026, 5, 1, tzinfo=timezone.utc),
        billing_period_end=datetime(2026, 6, 1, tzinfo=timezone.utc),
        provider_billed_cost=100.0,
        ledger_estimated_cost=90.0,
        cost_delta=10.0,
        cost_delta_ratio=0.1,
        price_version_count=1,
        missing_price_count=0,
        observed_storage_bytes_total=1000,
        observed_request_operation_count=10,
        observed_inventory_scan_object_count=5,
        observed_fixity_read_bytes_total=20,
        reconciliation_status="delta_observed",
        source="provider-summary",
        reconciliation_json={"price_version_counts": {"2026-05": 1}},
    )
    rules = [
        SimpleNamespace(
            rule_key="rule:project-a",
            provider="aws",
            cost_scope_kind="project",
            cost_scope_hash_prefix="scopehasha",
            allocation_basis="operator_supplied_ratio",
            allocation_ratio=0.25,
            effective_from=None,
            effective_to=None,
            rule_status="active",
            source="operator-rule",
            rule_json={},
        ),
        SimpleNamespace(
            rule_key="rule:project-b",
            provider=None,
            cost_scope_kind="project",
            cost_scope_hash_prefix="scopehashb",
            allocation_basis="operator_supplied_ratio",
            allocation_ratio=0.5,
            effective_from=None,
            effective_to=None,
            rule_status="active",
            source="operator-rule",
            rule_json={},
        ),
    ]
    db = _db_with_storage_billing_rows(
        reconciliation_rows=[reconciliation],
        allocation_rule_rows=rules,
        allocation_rows=[],
    )

    result = apply_artifact_storage_cost_allocation_rules(db, provider="aws", limit=10)

    assert result["profile"] == "artifact-storage-cost-allocation-rule-apply-v1"
    assert result["rule_count"] == 2
    assert result["allocation_count"] == 2
    assert result["allocated_cost_total"] == 75.0
    assert result["source_cost"] == 100.0
    assert result["raw_cost_scope_identifiers_returned"] is False
    assert db.add.call_count == 2
    db.commit.assert_called_once_with()


def test_artifact_storage_cost_allocation_paths_skip_removed_ledgers_for_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        record = record_artifact_storage_cost_allocation(
            db,
            cost_scope_kind="project",
            cost_scope_identifier="secret-project-a",
            allocation_ratio=0.25,
            provider="aws",
            billing_period_start="2026-05-01T00:00:00Z",
            billing_period_end="2026-06-01T00:00:00Z",
            source_cost=100.0,
            source="operator-allocation",
        )

        assert record["record_status"] == "not_persisted_removed_ledger"
        assert record["ledger_table"] is None
        assert record["removed_table"] == "artifact_storage_cost_allocations"
        assert record["removed_reconciliation_table"] == "artifact_storage_billing_reconciliations"
        assert record["removed_ledger_table_query"] is False
        assert record["allocation"]["allocated_cost"] == 25.0
        assert record["execution_policy"]["cost_allocation_ledger_write"] is False
        assert record["execution_policy"]["billing_reconciliation_ledger_query"] is False
        assert record["execution_policy"]["removed_ledger_table_query"] is False
        assert "secret-project-a" not in json.dumps(record, sort_keys=True)

        profile = artifact_storage_cost_allocation_profile(db, limit=10, provider="AWS")

        assert profile["ledger_status"] == "skipped_removed_ledger"
        assert profile["ledger_table"] is None
        assert profile["removed_table"] == "artifact_storage_cost_allocations"
        assert profile["removed_ledger_table_query"] is False
        assert profile["allocation_count"] == 0
        assert profile["allocation_status_counts"] == {"skipped_removed_ledger": 1}
        assert profile["execution_policy"]["cost_allocation_ledger_query"] is False
        assert profile["execution_policy"]["removed_ledger_table_query"] is False

        apply_result = apply_artifact_storage_cost_allocation_rules(db, provider="aws", limit=10)

        assert apply_result["apply_status"] == "skipped_removed_ledger"
        assert apply_result["ledger_table"] is None
        assert apply_result["removed_table"] == "artifact_storage_cost_allocation_rules"
        assert apply_result["removed_allocation_table"] == "artifact_storage_cost_allocations"
        assert apply_result["removed_reconciliation_table"] == "artifact_storage_billing_reconciliations"
        assert apply_result["removed_ledger_table_query"] is False
        assert apply_result["allocation_count"] == 0
        assert apply_result["execution_policy"]["cost_allocation_ledger_write"] is False
        assert apply_result["execution_policy"]["removed_ledger_table_query"] is False
    finally:
        db.close()
        engine.dispose()


def test_artifact_storage_reference_profile_marks_top_referenced_keys_truncated() -> None:
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(storage_path="get-artifacts/aa/one.html", is_deleted=False),
            SimpleNamespace(storage_path="get-artifacts/aa/two.html", is_deleted=False),
            SimpleNamespace(storage_path="get-artifacts/aa/three.html", is_deleted=False),
        ],
        post_rows=[],
    )

    result = artifact_storage_reference_profile(db, limit=2)

    assert result["top_referenced_key_limit"] == 2
    assert result["top_referenced_key_count"] == 2
    assert result["top_referenced_key_truncated"] is True
    assert result["top_referenced_keys"] == [
        {
            "storage_key": "get-artifacts/aa/one.html",
            "active_reference_count": 1,
            "get_reference_count": 1,
            "post_reference_count": 0,
            "pending_response_reference_count": 0,
            "active_reference_bytes": 0,
            "referenced_storage_bytes": 0,
            "get_reference_bytes": 0,
            "post_reference_bytes": 0,
            "pending_response_reference_bytes": 0,
            "unknown_size_reference_count": 1,
        },
        {
            "storage_key": "get-artifacts/aa/three.html",
            "active_reference_count": 1,
            "get_reference_count": 1,
            "post_reference_count": 0,
            "pending_response_reference_count": 0,
            "active_reference_bytes": 0,
            "referenced_storage_bytes": 0,
            "get_reference_bytes": 0,
            "post_reference_bytes": 0,
            "pending_response_reference_bytes": 0,
            "unknown_size_reference_count": 1,
        },
    ]


def test_artifact_storage_immutable_write_policy_audit_reports_metadata_only_key_risks() -> None:
    good_hash = "a" * 64
    path_mismatch_hash = "b" * 64
    path_digest = "c" * 64
    duplicate_hash = "d" * 64
    duplicate_key = f"post-artifacts/{duplicate_hash[:2]}/{duplicate_hash}.bin"
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(
                storage_path=f"get-artifacts/{good_hash[:2]}/{good_hash}.html",
                content_hash=good_hash,
                is_deleted=False,
            ),
            SimpleNamespace(
                storage_path=f"get-artifacts/{path_digest[:2]}/{path_digest}.html",
                content_hash=path_mismatch_hash,
                is_deleted=False,
            ),
            SimpleNamespace(
                storage_path="get-artifacts/not-content-addressed.html",
                content_hash=good_hash,
                is_deleted=False,
            ),
        ],
        post_rows=[
            SimpleNamespace(storage_path=duplicate_key, content_hash=duplicate_hash, is_deleted=False),
            SimpleNamespace(storage_path=duplicate_key, content_hash=duplicate_hash, is_deleted=False),
        ],
    )
    storage = FakeStorage(
        [
            f"get-artifacts/{good_hash[:2]}/{good_hash}.html",
            "get-artifacts/zz/not-a-digest.bin",
            duplicate_key,
        ]
    )

    result = artifact_storage_immutable_write_policy_audit(db, storage=storage, limit=1)

    assert storage.deleted == []
    assert result["profile"] == "content-addressed-artifact-immutable-write-policy-audit-v1"
    assert result["storage_backend"] == "FakeStorage"
    assert result["artifact_row_count"] == 5
    assert result["content_addressed_row_count"] == 4
    assert result["malformed_content_addressed_key_count"] == 1
    assert result["malformed_content_addressed_key_examples"] == [
        {
            "artifact_kind": "get",
            "storage_key": "get-artifacts/not-content-addressed.html",
            "reason": "malformed_content_addressed_key",
        }
    ]
    assert result["digest_path_mismatch_count"] == 1
    assert result["digest_path_mismatch_examples"] == [
        {
            "artifact_kind": "get",
            "storage_key": f"get-artifacts/{path_digest[:2]}/{path_digest}.html",
            "content_hash": path_mismatch_hash,
            "path_digest": path_digest,
            "reason": "content_hash_does_not_match_path_digest",
        }
    ]
    assert result["duplicate_storage_path_count"] == 1
    assert result["duplicate_storage_path_examples"] == [
        {
            "storage_key": duplicate_key,
            "artifact_reference_count": 2,
            "artifact_kinds": ["post"],
            "content_hashes": [duplicate_hash],
        }
    ]
    assert result["stored_key_count"] == 3
    assert result["malformed_stored_key_count"] == 1
    assert result["malformed_stored_key_examples"] == [
        {
            "storage_key": "get-artifacts/zz/not-a-digest.bin",
            "reason": "malformed_content_addressed_key",
        }
    ]
    assert result["example_limit"] == 1
    assert result["examples_truncated"] is False
    assert result["immutable_write_policy"] == {
        "content_addressed_keys": "existing_key_must_not_be_overwritten",
        "local_backend": "existing_content_addressed_key_reused_without_rewrite",
        "s3_backend": "conditional_put_if_none_match_required",
    }
    assert result["limitations"] == [
        "metadata_only",
        "payload_bytes_not_read",
        "no_delete_operations",
        "not_object_lock_verification",
        "not_payload_byte_compare",
        "bounded_sample_only",
    ]


def test_artifact_storage_immutable_write_policy_audit_page_uses_paged_storage_and_candidate_rows() -> None:
    good_hash = "a" * 64
    path_mismatch_hash = "b" * 64
    path_digest = "c" * 64
    duplicate_hash = "d" * 64
    mismatch_key = f"get-artifacts/{path_digest[:2]}/{path_digest}.html"
    duplicate_key = f"post-artifacts/{duplicate_hash[:2]}/{duplicate_hash}.bin"
    storage = FakePagedStorage(
        {
            "keys": [
                f"get-artifacts/{good_hash[:2]}/{good_hash}.html",
                "get-artifacts/zz/not-a-digest.bin",
                mismatch_key,
                duplicate_key,
            ],
            "next_cursor": "cursor-2",
            "has_more": True,
        }
    )
    db = _db_with_filterable_storage_rows(
        get_rows=[
            SimpleNamespace(
                storage_path=f"get-artifacts/{good_hash[:2]}/{good_hash}.html",
                content_hash=good_hash,
                is_deleted=False,
            ),
            SimpleNamespace(
                storage_path=mismatch_key,
                content_hash=path_mismatch_hash,
                is_deleted=False,
            ),
            SimpleNamespace(
                storage_path="get-artifacts/aa/not-on-page.html",
                content_hash=good_hash,
                is_deleted=False,
            ),
        ],
        post_rows=[
            SimpleNamespace(storage_path=duplicate_key, content_hash=duplicate_hash, is_deleted=False),
            SimpleNamespace(storage_path=duplicate_key, content_hash=duplicate_hash, is_deleted=False),
        ],
    )

    result = artifact_storage_immutable_write_policy_audit_page(
        db,
        storage=storage,
        prefix="get-artifacts/",
        limit=4,
        cursor="cursor-1",
    )

    assert storage.page_calls == [{"prefix": "get-artifacts/", "limit": 4, "cursor": "cursor-1"}]
    assert storage.list_keys_called is False
    assert storage.deleted == []
    assert result["profile"] == "content-addressed-artifact-immutable-write-policy-audit-page-v1"
    assert result["mode"] == "audit_page"
    assert result["page_cursor"] == "cursor-1"
    assert result["page_limit"] == 4
    assert result["next_cursor"] == "cursor-2"
    assert result["has_more"] is True
    assert result["stored_key_count"] == 4
    assert result["artifact_row_count"] == 4
    assert result["content_addressed_row_count"] == 4
    assert result["digest_path_mismatch_count"] == 1
    assert result["digest_path_mismatch_examples"] == [
        {
            "artifact_kind": "get",
            "storage_key": mismatch_key,
            "content_hash": path_mismatch_hash,
            "path_digest": path_digest,
            "reason": "content_hash_does_not_match_path_digest",
        }
    ]
    assert result["duplicate_storage_path_count"] == 1
    assert result["duplicate_storage_path_examples"] == [
        {
            "storage_key": duplicate_key,
            "artifact_reference_count": 2,
            "artifact_kinds": ["post"],
            "content_hashes": [duplicate_hash],
        }
    ]
    assert result["malformed_stored_key_count"] == 1
    assert result["malformed_stored_key_examples"] == [
        {
            "storage_key": "get-artifacts/zz/not-a-digest.bin",
            "reason": "malformed_content_addressed_key",
        }
    ]
    assert result["limitations"] == [
        "metadata_only",
        "payload_bytes_not_read",
        "no_delete_operations",
        "page_scope_only",
        "not_object_lock_verification",
        "not_payload_byte_compare",
        "bounded_sample_only",
    ]


def test_artifact_storage_inventory_audit_plan_describes_offline_inventory_join() -> None:
    result = artifact_storage_inventory_audit_plan(
        expected_object_count=1_000_000_000,
        average_key_bytes=96,
        inventory_frequency="daily",
        shard_count=1024,
    )

    assert result == {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-audit-plan-v1",
        "inventory_source": {
            "model": "scheduled_object_inventory_manifest",
            "frequency": "daily",
            "preferred_format": "parquet",
            "supported_formats": ["parquet", "orc", "csv"],
            "prefix_scope": "artifact-storage-prefixes",
        },
        "expected_object_count": 1_000_000_000,
        "average_key_bytes": 96,
        "estimated_inventory_row_bytes": 224,
        "estimated_inventory_scan_bytes": 224_000_000_000,
        "shard_count": 1024,
        "estimated_objects_per_shard": 976_563,
        "required_inventory_fields": [
            "bucket",
            "key",
            "size",
            "last_modified_date",
            "etag_or_checksum",
            "storage_class",
        ],
        "offline_audit_join": {
            "left": "inventory_manifest_keys",
            "right": "active_artifact_storage_paths",
            "join_key": "storage_key",
            "outputs": [
                "orphan_candidate_keys",
                "malformed_content_addressed_keys",
                "digest_path_mismatch_candidates",
                "duplicate_storage_path_references",
            ],
        },
        "batch_operation_manifest_policy": {
            "delete_manifest_source": "approved_inventory_join_output",
            "requires_deletion_plan_digest": True,
            "requires_latest_approval": True,
            "direct_delete_from_inventory": False,
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_inventory_reader",
            "not_live_storage_listing",
            "not_cross_page_consistent_snapshot",
            "not_delete_execution",
            "not_payload_byte_compare",
        ],
    }


def test_artifact_storage_backend_capability_profile_uses_storage_contract_without_listing() -> None:
    storage = FakeStorage(["get-artifacts/orphan.html"])
    storage.backend_capability_profile = lambda: {  # type: ignore[attr-defined]
        "profile": "artifact-storage-backend-capability-profile-v1",
        "backend": "fake-object-store",
    }

    result = artifact_storage_backend_capability_profile(storage=storage)

    assert result == {
        "profile": "artifact-storage-backend-capability-profile-v1",
        "backend": "fake-object-store",
        "source": "storage.backend_capability_profile",
    }


def test_artifact_storage_object_lock_readiness_profile_reports_backend_and_application_delete_gates() -> None:
    shared_key = "get-artifacts/aa/shared.html"
    post_key = "post-artifacts/bb/request.bin"
    pending_key = "pending-network-responses/0007/ab/abcdef.gzip"
    deleted_key = "get-artifacts/cc/deleted.html"
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(storage_path=shared_key, is_deleted=False, size_bytes=100),
            SimpleNamespace(storage_path=shared_key, is_deleted=False, size_bytes=100),
            SimpleNamespace(storage_path=deleted_key, is_deleted=True, size_bytes=90),
        ],
        post_rows=[SimpleNamespace(storage_path=post_key, is_deleted=False, size_bytes=50)],
        pending_response_rows=[
            SimpleNamespace(body_storage_path=pending_key, body_compressed_size=30),
        ],
    )
    storage = ObjectLockCapabilityStorage([])

    result = artifact_storage_object_lock_readiness_profile(db, storage=storage, limit=2)

    assert storage.listed_prefix is None
    assert storage.deleted == []
    assert result["profile"] == "s3-object-lock-inspired-artifact-retention-readiness-profile-v1"
    assert result["source"] == "artifact_storage_backend_capability_and_active_references"
    assert result["storage_backend"] == "s3-compatible"
    assert result["backend_retention_capabilities"] == {
        "versioning_supported": True,
        "object_lock_supported": True,
        "lifecycle_policy_supported": True,
    }
    assert result["application_retention_controls"] == {
        "content_addressed_keys": True,
        "immutable_write_policy_audit_profile": "content-addressed-artifact-immutable-write-policy-audit-v1",
        "deletion_plan_profile": "content-addressed-artifact-deletion-plan-v1",
        "deletion_plan_page_profile": "content-addressed-artifact-deletion-plan-page-v1",
        "deletion_approval_profile": "content-addressed-artifact-deletion-approval-v1",
        "deletion_approval_status_profile": "content-addressed-artifact-deletion-approval-status-v1",
        "minimum_age_gate_field": "minimum_age_seconds",
        "blocked_retention_key_field": "blocked_retention_keys",
    }
    assert result["reference_coverage"] == {
        "profile": "content-addressed-artifact-reference-profile-v1",
        "active_reference_count": 4,
        "pending_response_reference_count": 1,
        "active_reference_bytes": 280,
        "distinct_referenced_storage_bytes": 180,
        "unknown_size_reference_count": 0,
        "distinct_storage_key_count": 3,
        "multi_reference_key_count": 1,
        "top_referenced_key_limit": 2,
        "top_referenced_key_count": 2,
        "top_referenced_key_truncated": True,
    }
    assert result["object_lock_contract"] == {
        "reference_model": "s3_object_lock_retention_legal_hold",
        "retention_modes": ["governance", "compliance"],
        "legal_hold": "supported_when_backend_reports_object_lock",
        "backend_object_lock_source": (
            "artifact_storage_backend_capability_profile.retention.object_lock_supported"
        ),
        "application_delete_gate_source": "artifact_storage_deletion_plan_and_approval_status",
        "delete_gate_policy": "object_lock_or_minimum_age_plus_latest_approval_required_before_delete_execution",
        "payload_bytes_read": False,
        "raw_urls_returned": False,
        "artifact_paths_returned": False,
    }
    assert result["readiness"] == {
        "backend_object_lock_supported": True,
        "backend_object_lock_status": "supported",
        "application_delete_gate_available": True,
        "minimum_age_gate_available": True,
        "approval_gate_available": True,
        "inventory_audit_available": True,
        "readiness_status": "backend_object_lock_available",
    }
    assert result["limitations"] == [
        "read_only_profile",
        "metadata_only",
        "payload_bytes_not_read",
        "not_object_lock_configuration",
        "not_object_lock_verification",
        "not_legal_hold_writer",
        "not_retention_policy_enforcement",
        "not_delete_execution",
        "not_storage_inventory_reader",
        "not_payload_fixity_verification",
        "raw_urls_not_returned",
        "artifact_paths_not_returned",
    ]
    serialized = json.dumps(result, sort_keys=True)
    assert shared_key not in serialized
    assert post_key not in serialized
    assert pending_key not in serialized
    assert deleted_key not in serialized


def test_artifact_storage_object_lock_readiness_profile_marks_unknown_backend_capability() -> None:
    db = _db_with_artifact_rows(get_rows=[], post_rows=[])
    storage = FakeStorage([])

    result = artifact_storage_object_lock_readiness_profile(db, storage=storage, limit=0)

    assert result["backend_retention_capabilities"]["object_lock_supported"] == "unknown"
    assert result["readiness"]["backend_object_lock_supported"] is False
    assert result["readiness"]["backend_object_lock_status"] == "unknown"
    assert result["readiness"]["readiness_status"] == "backend_capability_unknown"
    assert result["reference_coverage"]["top_referenced_key_count"] == 0


def test_artifact_storage_object_lock_readiness_profile_rejects_invalid_limit_without_querying() -> None:
    db = MagicMock()

    for invalid_limit in (-1, True):
        try:
            artifact_storage_object_lock_readiness_profile(db, storage=FakeStorage([]), limit=invalid_limit)
        except ValueError as exc:
            assert str(exc) == "limit must be non-negative"
        else:
            raise AssertionError("Expected invalid limit to be rejected")

    db.query.assert_not_called()


def test_artifact_storage_object_lock_verification_profile_checks_bounded_object_metadata_without_paths() -> None:
    covered_key = "get-artifacts/aa/covered.html"
    missing_key = "post-artifacts/bb/missing.bin"
    excluded_key = "post-artifacts/cc/excluded.bin"
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(storage_path=covered_key, is_deleted=False, size_bytes=1024),
            SimpleNamespace(storage_path=covered_key, is_deleted=False, size_bytes=1024),
        ],
        post_rows=[
            SimpleNamespace(storage_path=missing_key, is_deleted=False, size_bytes=2048),
            SimpleNamespace(storage_path=excluded_key, is_deleted=False, size_bytes=4096),
        ],
        pending_response_rows=[],
    )
    storage = ObjectLockCapabilityStorage(
        [],
        metadata_by_key={
            covered_key: {
                "profile": "s3-object-lock-object-metadata-v1",
                "verification_status": "retention_or_legal_hold_present",
                "object_lock_status": "covered",
                "retention_mode": "COMPLIANCE",
                "legal_hold_status": "ON",
                "error_kind": None,
            },
        },
    )

    result = artifact_storage_object_lock_verification_profile(db, storage=storage, prefix=None, limit=2)

    assert storage.listed_prefix is None
    assert storage.deleted == []
    assert storage.metadata_requests == [covered_key, missing_key]
    assert result["profile"] == "s3-object-lock-inspired-artifact-retention-verification-profile-v1"
    assert result["storage_backend"] == "s3-compatible"
    assert result["active_reference_count"] == 4
    assert result["distinct_storage_key_count"] == 3
    assert result["checked_storage_key_count"] == 2
    assert result["checked_storage_key_truncated"] is True
    assert result["object_lock_covered_key_count"] == 1
    assert result["object_lock_missing_key_count"] == 1
    assert result["verification_status_counts"] == {
        "object_lock_metadata_missing": 1,
        "retention_or_legal_hold_present": 1,
    }
    assert result["retention_mode_counts"] == {"compliance": 1, "none": 1}
    assert result["legal_hold_status_counts"] == {"none": 1, "on": 1}
    assert result["execution_policy"]["object_lock_verified"] is True
    assert result["execution_policy"]["payload_bytes_read"] is False
    assert "current_version_only" in result["limitations"]
    assert "artifact_paths_not_returned" in result["limitations"]
    serialized = json.dumps(result, sort_keys=True)
    assert covered_key not in serialized
    assert missing_key not in serialized
    assert excluded_key not in serialized
    assert "storage_key_hash_prefix" in serialized


def test_artifact_storage_object_lock_verification_profile_marks_unsupported_backend() -> None:
    db = _db_with_artifact_rows(
        get_rows=[SimpleNamespace(storage_path="get-artifacts/aa/page.html", is_deleted=False, size_bytes=10)],
        post_rows=[],
    )

    result = artifact_storage_object_lock_verification_profile(db, storage=FakeStorage([]), limit=10)

    assert result["verification_status_counts"] == {"unsupported_backend": 1}
    assert result["object_lock_missing_key_count"] == 1
    assert result["sample_rows"][0]["error_kind"] == "object_lock_metadata_method_missing"


def test_artifact_storage_object_lock_verification_profile_rejects_invalid_limit_without_querying() -> None:
    db = MagicMock()

    for invalid_limit in (-1, True):
        try:
            artifact_storage_object_lock_verification_profile(db, storage=FakeStorage([]), limit=invalid_limit)
        except ValueError as exc:
            assert str(exc) == "limit must be non-negative"
        else:
            raise AssertionError("Expected invalid limit to be rejected")

    db.query.assert_not_called()


def test_artifact_storage_inventory_audit_plan_rejects_invalid_capacity_inputs() -> None:
    try:
        artifact_storage_inventory_audit_plan(expected_object_count=0)
    except ValueError as exc:
        assert str(exc) == "expected_object_count must be positive"
    else:
        raise AssertionError("Expected invalid object count to be rejected")


def test_artifact_storage_wacz_fixity_inventory_plan_sizes_bagit_manifests_without_payload_reads() -> None:
    result = artifact_storage_wacz_fixity_inventory_plan(
        expected_capture_count=1_000_000_000,
        average_archive_part_payload_bytes=4_294_967_296,
        captures_per_archive_part=10_000,
        average_manifest_path_bytes=96,
        shard_count=1024,
    )

    assert result == {
        "profile": "bagit-wacz-inspired-fixity-inventory-plan-v1",
        "source": "application.storage_lifecycle.artifact_storage_wacz_fixity_inventory_plan",
        "package_model": "multi_capture_wacz_archive_plus_bagit_fixity_manifests",
        "expected_capture_count": 1_000_000_000,
        "captures_per_archive_part": 10_000,
        "estimated_archive_part_count": 100_000,
        "average_archive_part_payload_bytes": 4_294_967_296,
        "estimated_archive_payload_bytes": 429_496_729_600_000,
        "estimated_archive_payload_tibibytes": 390.625,
        "average_manifest_path_bytes": 96,
        "manifest_inventory": {
            "payload_manifest": "manifest-sha256.txt",
            "tag_manifest": "tagmanifest-sha256.txt",
            "checksum_algorithm": "sha256",
            "estimated_payload_manifest_rows": 100_003,
            "estimated_tag_manifest_rows": 4,
            "estimated_manifest_row_bytes": 162,
            "estimated_payload_manifest_bytes": 16_200_486,
            "estimated_tag_manifest_bytes": 648,
        },
        "sharding": {
            "shard_count": 1024,
            "partition_key": "archive_part_id_hash_or_capture_window",
            "estimated_archive_parts_per_shard": 98,
            "estimated_payload_manifest_rows_per_shard": 98,
        },
        "component_inventory": {
            "archive_part_pattern": "archive/part-*.warc.gz",
            "fixed_tag_files": [
                "indexes/index.cdxj",
                "pages/pages.jsonl",
                "datapackage.json",
                "datapackage-digest.json",
            ],
            "payload_bytes_read": False,
            "artifact_paths_returned": False,
        },
        "limitations": [
            "capacity_plan_only",
            "metadata_only",
            "payload_bytes_not_read",
            "not_multi_capture_wacz_builder",
            "not_fixity_verification_runtime",
            "not_storage_inventory_reader",
            "not_zip64_validation",
            "artifact_paths_not_returned",
            "raw_urls_not_returned",
        ],
    }


def test_artifact_storage_wacz_fixity_inventory_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_capture_count": 0},
        {"average_archive_part_payload_bytes": 0},
        {"captures_per_archive_part": 0},
        {"average_manifest_path_bytes": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            artifact_storage_wacz_fixity_inventory_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")
