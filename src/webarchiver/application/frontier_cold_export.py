from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
import hashlib
import json

from sqlalchemy.orm import Session

from webarchiver.db.models import FrontierAttempt


def record_frontier_attempt_cold_export_manifest(
    db: Session,
    *,
    cutoff_before: datetime,
    limit: int = 1000,
    partition_key: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    if cutoff_before.tzinfo is None:
        cutoff_before = cutoff_before.replace(tzinfo=UTC)
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    if limit > 10000:
        raise ValueError("limit must be <= 10000")
    record_now = now or datetime.now(UTC)
    if record_now.tzinfo is None:
        record_now = record_now.replace(tzinfo=UTC)
    terminal_statuses = (
        "captured",
        "trial_captured",
        "failed",
        "trial_failed",
        "blocked_trial_quota",
        "expired",
    )
    rows = (
        db.query(FrontierAttempt)
        .filter(
            FrontierAttempt.status.in_(terminal_statuses),
            FrontierAttempt.finished_at.is_not(None),
            FrontierAttempt.finished_at < cutoff_before,
        )
        .order_by(FrontierAttempt.finished_at.asc(), FrontierAttempt.id.asc())
        .limit(limit + 1)
        .all()
    )
    sampled_rows = rows[:limit]
    finished_values = [
        value
        for value in (getattr(row, "finished_at", None) for row in sampled_rows)
        if isinstance(value, datetime)
    ]
    if finished_values:
        normalized_finished_values = [
            value.replace(tzinfo=UTC) if value.tzinfo is None else value for value in finished_values
        ]
        min_finished_at = min(normalized_finished_values)
        max_finished_at = max(normalized_finished_values)
    else:
        min_finished_at = None
        max_finished_at = None
    if partition_key is None:
        partition_source = min_finished_at or cutoff_before
        partition_key = f"finished_day={partition_source.date().isoformat()}"
    attempt_ids = [int(row.id) for row in sampled_rows if getattr(row, "id", None) is not None]
    status_counts = Counter(str(getattr(row, "status", "unknown") or "unknown") for row in sampled_rows)
    crawl_job_counts = Counter(str(getattr(row, "crawl_job_id", "unknown") or "unknown") for row in sampled_rows)
    manifest_entries = []
    for row in sampled_rows:
        finished_at = getattr(row, "finished_at", None)
        if isinstance(finished_at, datetime) and finished_at.tzinfo is None:
            finished_at = finished_at.replace(tzinfo=UTC)
        url_id = getattr(row, "url_id", None)
        manifest_entries.append(
            {
                "attempt_id": getattr(row, "id", None),
                "url_id_hash_prefix": hashlib.sha256(str(url_id or "").encode("utf-8")).hexdigest()[:16],
                "crawl_job_id": getattr(row, "crawl_job_id", None),
                "status": str(getattr(row, "status", "unknown") or "unknown"),
                "finished_at": finished_at.isoformat() if isinstance(finished_at, datetime) else None,
                "claim_marker_id_present": getattr(row, "claim_marker_id", None) is not None,
                "result_commit_evidence_present": isinstance(getattr(row, "result_json", None), dict)
                and isinstance(getattr(row, "result_json", {}).get("frontier_result_commit"), dict),
            }
        )
    manifest = {
        "profile": "frontier-attempt-cold-export-manifest-v1",
        "source": "frontier_attempts",
        "partition_key": partition_key,
        "cutoff_before": cutoff_before.isoformat(),
        "attempt_count": len(sampled_rows),
        "attempt_sample_truncated": len(rows) > limit,
        "min_attempt_id": min(attempt_ids) if attempt_ids else None,
        "max_attempt_id": max(attempt_ids) if attempt_ids else None,
        "min_finished_at": min_finished_at.isoformat() if min_finished_at else None,
        "max_finished_at": max_finished_at.isoformat() if max_finished_at else None,
        "status_counts": dict(sorted(status_counts.items())),
        "crawl_job_counts": dict(sorted(crawl_job_counts.items())),
        "entries": manifest_entries,
        "storage_contract": {
            "target_layout": "cold_columnar_exports",
            "suggested_format": "parquet_or_iceberg",
            "partition_key": "attempt_finished_day_plus_optional_operator_partition",
            "raw_urls_returned": False,
            "payload_bytes_read": False,
        },
    }
    manifest_digest_prefix = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    export_key = f"frontier-attempts-cold-export/{partition_key}/{manifest_digest_prefix}"
    return {
        "profile": "frontier-attempt-cold-export-manifest-record-v1",
        "source": "frontier_attempts",
        "ledger_table": None,
        "removed_table": "frontier_attempt_cold_export_manifests",
        "ledger_status": "not_persisted_removed_ledger",
        "removed_ledger_table_query": False,
        "frontier_attempt_cold_export_manifest_id": None,
        "export_key": export_key,
        "partition_key": partition_key,
        "cutoff_before": cutoff_before.isoformat(),
        "recorded_at": record_now.isoformat(),
        "attempt_count": len(sampled_rows),
        "attempt_sample_truncated": len(rows) > limit,
        "manifest_digest_prefix": manifest_digest_prefix,
        "source_watermark_finished_at": max_finished_at.isoformat() if max_finished_at else None,
        "manifest": manifest,
        "execution_policy": {
            "metadata_only": True,
            "bounded_terminal_attempt_scan": True,
            "removed_ledger_table_query": False,
            "payload_bytes_read": False,
            "raw_urls_returned": False,
            "hot_row_delete": False,
        },
        "limitations": [
            "bounded_frontier_attempt_cold_export_manifest",
            "metadata_only_terminal_attempt_scan",
            "frontier_attempt_cold_export_manifest_ledger_removed",
            "not_persisted_manifest_ledger",
            "not_parquet_writer",
            "not_iceberg_commit",
            "not_hot_row_delete",
            "not_retention_enforcement",
            "not_full_attempt_history_export",
            "raw_urls_not_returned",
            "payload_bytes_not_read",
        ],
    }


def export_frontier_attempt_cold_export_artifact(
    *,
    manifest_id: int | None = None,
    export_key: str | None = None,
) -> dict[str, object]:
    _validate_removed_manifest_lookup(manifest_id=manifest_id, export_key=export_key)
    raise _removed_manifest_ledger_error()


def export_frontier_attempt_full_fidelity_cold_export_artifact(
    *,
    manifest_id: int | None = None,
    export_key: str | None = None,
) -> dict[str, object]:
    _validate_removed_manifest_lookup(manifest_id=manifest_id, export_key=export_key)
    raise _removed_manifest_ledger_error()


def export_pending_frontier_attempt_cold_export_artifacts(
    *,
    limit: int = 10,
    now: datetime | None = None,
) -> dict[str, object]:
    _validate_removed_manifest_limit(limit)
    record_now = _record_now(now)
    payload = removed_manifest_ledger_payload(
        profile="frontier-attempt-cold-export-artifact-batch-write-v1",
        limit_key="requested_limit",
        limit=limit,
        now=record_now,
    )
    payload.update(
        {
            "exported_manifest_count": 0,
            "already_exported_manifest_count": 0,
            "ledger_status_counts": {"skipped_removed_ledger": 1},
            "artifact_profiles": [],
        }
    )
    return payload


def frontier_attempt_cold_export_artifact_fixity_profile(*, limit: int = 100) -> dict[str, object]:
    _validate_removed_manifest_limit(limit)
    payload = removed_manifest_ledger_payload(
        profile="frontier-attempt-cold-export-artifact-fixity-profile-v1",
        limit_key="sample_limit",
        limit=limit,
    )
    payload.update(
        {
            "sampled_artifact_count": 0,
            "sample_truncated": False,
            "verification_status_counts": {"skipped_removed_ledger": 1},
            "verification_error_kind_counts": {},
            "payload_bytes_read_total": 0,
            "artifact_profiles": [],
        }
    )
    return payload


def record_frontier_attempt_cold_export_artifact_fixity(
    *,
    limit: int = 100,
    now: datetime | None = None,
) -> dict[str, object]:
    _validate_removed_manifest_limit(limit)
    record_now = _record_now(now)
    payload = removed_manifest_ledger_payload(
        profile="frontier-attempt-cold-export-artifact-fixity-record-batch-v1",
        limit_key="requested_limit",
        limit=limit,
        now=record_now,
    )
    payload.update(
        {
            "selected_artifact_count": 0,
            "verification_status_counts": {"skipped_removed_ledger": 1},
            "verified_artifact_count": 0,
            "failed_artifact_count": 0,
            "payload_bytes_read_total": 0,
            "artifact_profiles": [],
        }
    )
    return payload


def frontier_attempt_hot_row_delete_candidate_profile(*, limit: int = 100) -> dict[str, object]:
    _validate_removed_manifest_limit(limit)
    payload = removed_manifest_ledger_payload(
        profile="frontier-attempt-hot-row-delete-candidate-profile-v1",
        limit_key="sample_limit",
        limit=limit,
    )
    payload.update(
        {
            "sampled_manifest_count": 0,
            "sample_truncated": False,
            "coverage_status_counts": {"skipped_removed_ledger": 1},
            "expected_attempt_count": 0,
            "existing_hot_attempt_count": 0,
            "delete_candidate_attempt_count": 0,
            "manifest_profiles": [],
        }
    )
    return payload


def record_frontier_attempt_hot_row_delete_candidates(
    *,
    limit: int = 100,
    now: datetime | None = None,
) -> dict[str, object]:
    _validate_removed_manifest_limit(limit)
    record_now = _record_now(now)
    payload = removed_manifest_ledger_payload(
        profile="frontier-attempt-hot-row-delete-candidate-record-batch-v1",
        limit_key="requested_limit",
        limit=limit,
        now=record_now,
    )
    payload.update(
        {
            "selected_manifest_count": 0,
            "selection_truncated": False,
            "coverage_status_counts": {"skipped_removed_ledger": 1},
            "candidate_manifest_count": 0,
            "blocked_manifest_count": 0,
            "delete_candidate_attempt_count": 0,
            "manifest_profiles": [],
        }
    )
    return payload


def execute_frontier_attempt_hot_row_deletes(
    *,
    limit: int = 100,
    now: datetime | None = None,
) -> dict[str, object]:
    _validate_removed_manifest_limit(limit)
    record_now = _record_now(now)
    payload = removed_manifest_ledger_payload(
        profile="frontier-attempt-hot-row-delete-execution-batch-v1",
        limit_key="requested_limit",
        limit=limit,
        now=record_now,
    )
    payload.update(
        {
            "selected_manifest_count": 0,
            "selection_truncated": False,
            "execution_status_counts": {"skipped_removed_ledger": 1},
            "deleted_attempt_count": 0,
            "manifest_profiles": [],
        }
    )
    return payload


def frontier_attempt_cold_restore_verification_profile(*, limit: int = 100) -> dict[str, object]:
    _validate_removed_manifest_limit(limit)
    payload = removed_manifest_ledger_payload(
        profile="frontier-attempt-cold-restore-verification-profile-v1",
        limit_key="requested_limit",
        limit=limit,
    )
    payload.update(
        {
            "sampled_manifest_count": 0,
            "sample_truncated": False,
            "restore_status_counts": {"skipped_removed_ledger": 1},
            "verified_manifest_count": 0,
            "verified_attempt_entry_count": 0,
            "payload_bytes_read_total": 0,
            "restore_profiles": [],
        }
    )
    return payload


def frontier_attempt_full_fidelity_cold_restore_verification_profile(*, limit: int = 100) -> dict[str, object]:
    _validate_removed_manifest_limit(limit)
    required_columns = [
        "id",
        "crawl_job_id",
        "url_id",
        "topic_frontier_state_id",
        "claim_marker_id",
        "status",
        "selected_priority",
        "selected_topic_score",
        "selected_uncertainty_score",
        "selected_frontier_status",
        "decision_reason",
        "host_budget_snapshot_json",
        "result_json",
        "error_kind",
        "error_message",
        "started_at",
        "finished_at",
    ]
    payload = removed_manifest_ledger_payload(
        profile="frontier-attempt-full-fidelity-cold-restore-verification-profile-v1",
        limit_key="requested_limit",
        limit=limit,
    )
    payload.update(
        {
            "sampled_manifest_count": 0,
            "sample_truncated": False,
            "verification_status_counts": {"skipped_removed_ledger": 1},
            "verified_manifest_count": 0,
            "verified_full_row_count": 0,
            "payload_bytes_read_total": 0,
            "required_columns": required_columns,
            "verification_profiles": [],
        }
    )
    return payload


def restore_frontier_attempts_from_full_fidelity_cold_export(
    *,
    limit: int = 100,
    now: datetime | None = None,
) -> dict[str, object]:
    _validate_removed_manifest_limit(limit)
    record_now = _record_now(now)
    payload = removed_manifest_ledger_payload(
        profile="frontier-attempt-full-fidelity-restore-execution-batch-v1",
        limit_key="requested_limit",
        limit=limit,
        now=record_now,
    )
    payload.update(
        {
            "selected_manifest_count": 0,
            "selection_truncated": False,
            "restored_attempt_count": 0,
            "restore_status_counts": {"skipped_removed_ledger": 1},
            "executed_at": record_now.isoformat(),
            "manifest_profiles": [],
        }
    )
    return payload


def frontier_attempt_cold_restore_plan(*, limit: int = 100) -> dict[str, object]:
    _validate_removed_manifest_limit(limit)
    restorable_columns = [
        "id_from_attempt_id",
        "crawl_job_id",
        "status",
        "finished_at",
        "claim_marker_id_presence_only",
        "result_commit_evidence_presence_only",
    ]
    non_restorable_columns = [
        "url_id_raw",
        "topic_frontier_state_id",
        "claim_marker_id_raw",
        "selected_priority",
        "selected_topic_score",
        "selected_uncertainty_score",
        "selected_frontier_status",
        "decision_reason",
        "host_budget_snapshot_json",
        "result_json",
        "error_kind",
        "error_message",
        "started_at",
        "created_at",
        "updated_at",
    ]
    payload = removed_manifest_ledger_payload(
        profile="frontier-attempt-cold-restore-plan-v1",
        limit_key="requested_limit",
        limit=limit,
    )
    payload.update(
        {
            "sampled_manifest_count": 0,
            "sample_truncated": False,
            "restore_readiness_counts": {"skipped_removed_ledger": 1},
            "attempt_entry_count": 0,
            "full_restore_ready": False,
            "restore_model": {
                "current_artifact_format": None,
                "restore_mode": "skipped_removed_manifest_ledger",
                "requires_prior_restore_verification_profile": True,
                "requires_full_fidelity_cold_export": True,
                "restorable_columns": restorable_columns,
                "non_restorable_columns": non_restorable_columns,
            },
            "manifest_profiles": [],
        }
    )
    return payload


def removed_manifest_ledger_payload(
    *,
    profile: str,
    limit_key: str,
    limit: int,
    now: datetime | None = None,
) -> dict[str, object]:
    record_now = _record_now(now)
    return {
        "profile": profile,
        "source": "frontier_attempts",
        "ledger_table": None,
        "removed_table": "frontier_attempt_cold_export_manifests",
        "ledger_status": "skipped_removed_ledger",
        "removed_ledger_table_query": False,
        limit_key: limit,
        "selected_manifest_count": 0,
        "selection_truncated": False,
        "recorded_at": record_now.isoformat(),
        "manifest_profiles": [],
        "execution_policy": {
            "metadata_only": True,
            "removed_ledger_table_query": False,
            "payload_bytes_read": False,
            "raw_storage_keys_returned": False,
            "raw_urls_returned": False,
            "hot_row_write": False,
            "hot_row_delete": False,
        },
        "limitations": [
            "frontier_attempt_cold_export_manifest_ledger_removed",
            "no_persisted_manifest_ledger_rows",
            "not_parquet_writer",
            "not_iceberg_commit",
            "not_hot_row_delete",
            "raw_storage_keys_not_returned",
            "raw_urls_not_returned",
            "payload_bytes_not_read",
        ],
    }


def _validate_removed_manifest_limit(limit: int) -> None:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    if limit > 1000:
        raise ValueError("limit must be <= 1000")


def _validate_removed_manifest_lookup(*, manifest_id: int | None, export_key: str | None) -> None:
    if manifest_id is None and not export_key:
        raise ValueError("manifest_id or export_key is required")
    if manifest_id is not None and (isinstance(manifest_id, bool) or manifest_id < 1):
        raise ValueError("manifest_id must be >= 1")
    if export_key is not None and not str(export_key).strip():
        raise ValueError("export_key must be non-empty")


def _removed_manifest_ledger_error() -> ValueError:
    return ValueError("frontier attempt cold export manifest ledger table has been removed")


def _record_now(now: datetime | None) -> datetime:
    record_now = now or datetime.now(UTC)
    return record_now.replace(tzinfo=UTC) if record_now.tzinfo is None else record_now
