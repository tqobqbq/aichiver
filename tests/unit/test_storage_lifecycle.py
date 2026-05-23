from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.storage_lifecycle import (
    approve_artifact_storage_deletion_plan,
    artifact_storage_backend_capability_profile,
    artifact_storage_deletion_approval_status,
    artifact_storage_deletion_plan,
    artifact_storage_deletion_plan_page,
    artifact_storage_immutable_write_policy_audit,
    artifact_storage_immutable_write_policy_audit_page,
    artifact_storage_inventory_audit_plan,
    artifact_storage_missing_reference_profile,
    artifact_storage_object_lock_readiness_profile,
    artifact_storage_ocfl_lifecycle_plan,
    artifact_storage_payload_fixity_sample_profile,
    artifact_storage_reference_profile,
    artifact_storage_wacz_fixity_inventory_plan,
    audit_artifact_storage,
    cleanup_orphan_artifacts_for_deletion_plan_page,
    cleanup_orphan_artifacts,
)
from webarchiver.db.models import ArtifactStorageDeletionApproval, GetArtifact, PendingNetworkResponse, PostArtifact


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


class ObjectLockCapabilityStorage(FakeStorage):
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


def _query_with_rows(rows: list[object]):
    query = MagicMock()
    query.all.return_value = rows
    query.filter.return_value.all.return_value = rows
    return query


def _db_with_artifact_rows(
    *,
    get_rows: list[object],
    post_rows: list[object],
    pending_response_rows: list[object] | None = None,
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
        ArtifactStorageDeletionApproval: approved_deletion_plans or [],
    }

    def query_model(model: type):
        return _query_with_rows(rows_by_model[model])

    db = MagicMock()
    db.query.side_effect = query_model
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


def test_artifact_storage_payload_fixity_sample_profile_selects_bounded_metadata_only_rows() -> None:
    selected_digest = "0" * 64
    rolling_digest = "1" * 64
    skipped_digest = "f" * 64
    db = _db_with_artifact_rows(
        get_rows=[
            SimpleNamespace(
                content_hash=selected_digest,
                size_bytes=512,
                content_type_code=1,
                is_deleted=False,
                storage_path="get-artifacts/00/hidden.html",
            ),
            SimpleNamespace(
                content_hash=skipped_digest,
                size_bytes=2048,
                content_type_code=2,
                is_deleted=False,
                storage_path="get-artifacts/ff/hidden.html",
            ),
            SimpleNamespace(
                content_hash="2" * 64,
                size_bytes=4096,
                content_type_code=3,
                is_deleted=True,
                storage_path="get-artifacts/22/deleted.html",
            ),
        ],
        post_rows=[
            SimpleNamespace(
                content_hash=rolling_digest,
                size_bytes=2_000_000,
                content_type_code=None,
                is_deleted=False,
                storage_path="post-artifacts/11/hidden.bin",
            ),
            SimpleNamespace(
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
