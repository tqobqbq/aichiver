from __future__ import annotations


def single_sql_claim_plan(
    *,
    expected_ready_row_count: int = 50_000_000,
    expected_claims_per_second: int = 100_000,
    visibility_timeout_seconds: int = 300,
    average_claim_row_bytes: int = 256,
    shard_count: int = 4096,
    worker_count: int = 512,
) -> dict[str, object]:
    _validate_positive_int(expected_ready_row_count, name="expected_ready_row_count")
    _validate_positive_int(expected_claims_per_second, name="expected_claims_per_second")
    _validate_positive_int(visibility_timeout_seconds, name="visibility_timeout_seconds")
    _validate_positive_int(average_claim_row_bytes, name="average_claim_row_bytes")
    _validate_positive_int(shard_count, name="shard_count")
    _validate_positive_int(worker_count, name="worker_count")

    rows_per_shard = (expected_ready_row_count + shard_count - 1) // shard_count
    claims_per_second_per_shard = expected_claims_per_second / shard_count
    claims_per_second_per_worker = expected_claims_per_second / worker_count
    in_flight_visibility_rows = expected_claims_per_second * visibility_timeout_seconds
    in_flight_rows_per_shard = (in_flight_visibility_rows + shard_count - 1) // shard_count
    claim_state_bytes = in_flight_visibility_rows * average_claim_row_bytes

    return {
        "profile": "pgmq-inspired-ready-queue-single-sql-claim-plan-v1",
        "source": "frontier_runner.frontier_ready_queue_single_sql_claim_plan",
        "claim_model": "select_for_update_skip_locked_plus_update_returning_visibility_timeout",
        "expected_ready_row_count": expected_ready_row_count,
        "expected_claims_per_second": expected_claims_per_second,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "average_claim_row_bytes": average_claim_row_bytes,
        "estimated_ready_rows_per_shard": rows_per_shard,
        "estimated_claims_per_second_per_shard": round(claims_per_second_per_shard, 3),
        "worker_count": worker_count,
        "estimated_claims_per_second_per_worker": round(claims_per_second_per_worker, 3),
        "estimated_in_flight_visibility_row_count": in_flight_visibility_rows,
        "estimated_in_flight_visibility_rows_per_shard": in_flight_rows_per_shard,
        "estimated_claim_state_bytes": claim_state_bytes,
        "estimated_claim_state_gibibytes": round(claim_state_bytes / (1024**3), 3),
        "single_sql_claim_contract": {
            "reference_model": "pgmq_read_select_for_update_skip_locked_update_vt_returning",
            "candidate_selection": "claim_order_policy_then_select_for_update_skip_locked_limit_1",
            "mutation": "update_ready_row_to_claimed_and_set_visibility_timeout_in_same_statement",
            "returning_shape": [
                "ready_queue_id",
                "url_id",
                "topic_frontier_state_id",
                "apex_domain_id",
                "shard_id",
                "claim_marker_id",
                "frontier_attempt_id",
                "claim_expires_at",
            ],
            "must_preserve_worker_claim_evidence": True,
            "must_preserve_host_budget_gate": True,
            "must_preserve_topic_claim_ordering": True,
        },
        "migration_requirements": [
            "add_or_reuse_claim_expires_at_visibility_column",
            "single_statement_candidate_lock_and_claim_update",
            "stale_projection_rejection_before_attempt_creation",
            "host_budget_capacity_check_before_returning_claim",
            "idempotent_result_commit_key_remains_claim_marker_attempt_url",
            "manual_rollout_after_claim_pressure_profile_is_healthy",
        ],
        "current_runtime_mapping": {
            "current_claim_next": "bounded_scan_plus_locked_candidate_helper",
            "current_locking": "for_update_skip_locked_candidate_rows",
            "current_visibility_reclaim": "manual_reclaim_expired_ready_queue_claims_endpoint",
            "current_commit_boundary": "ready_queue_claim_markers_attempts_and_result_commit_ledger",
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_pgmq_extension_install",
            "not_single_sql_claim_runtime",
            "not_ready_queue_migration",
            "not_visibility_timeout_column_migration",
            "not_background_reclaim_scheduler",
            "not_claim_order_change",
            "not_frontier_claim",
            "not_crawler_execution",
            "not_exactly_once_commit",
            "raw_urls_not_returned",
            "raw_worker_identity_not_returned",
        ],
    }


def _validate_positive_int(value: int, *, name: str) -> None:
    if isinstance(value, bool) or value < 1:
        raise ValueError(f"{name} must be >= 1")
